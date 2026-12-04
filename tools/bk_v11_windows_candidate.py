#!/usr/bin/env python3
"""Build an unsigned Windows acceptance candidate from a recorded source copy.

This script does not install software, alter services, sign, commit, or publish.
The source manifest must include the existing local changes and generated bridge
inputs required by the pinned project. Run against a dedicated build copy.
"""
from pathlib import Path
import argparse
import base64
import datetime
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from urllib.parse import urlsplit

VERSION = "1.5.3+75"
GENERATED = {
    "src/version.rs", "libs/portable/data.bin", "libs/portable/app_metadata.toml",
    "flutter/windows/flutter/generated_plugin_registrant.cc",
    "flutter/windows/flutter/generated_plugin_registrant.h",
    "flutter/windows/flutter/generated_plugins.cmake",
}

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

def checked_relative(root, name):
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise RuntimeError("Unsafe manifest path")
    path = root / relative
    if not path.is_file():
        raise RuntimeError("Missing source input: " + name)
    return path

def entries(manifest):
    records = manifest.get("copied_files", manifest.get("files"))
    if not isinstance(records, list) or not records:
        raise RuntimeError("A nonempty source file manifest is required")
    found = {}
    for record in records:
        name = record["path"].replace("\\", "/")
        digest = record.get("sha256", record.get("snapshot_sha256", ""))
        if name in found or len(digest) != 64:
            raise RuntimeError("Ambiguous source manifest")
        found[name] = digest
    return found

def verify_source(source, expected, generated=False):
    differences = []
    for name, digest in expected.items():
        path = checked_relative(source, name)
        actual = sha(path)
        if actual != digest:
            if not generated or name not in GENERATED:
                raise RuntimeError("Source drift: " + name)
            differences.append({"path": name, "original_sha256": digest, "generated_sha256": actual})
    return differences

def capture_environment(run, root):
    capture = run / "capture-vs-env.cmd"
    capture.write_text('@echo off\ncall "C:\\Program Files\\Microsoft Visual Studio\\2022\\Community\\Common7\\Tools\\VsDevCmd.bat" -no_logo -arch=x64 -host_arch=x64 >nul\nif errorlevel 1 exit /b 1\nset\n')
    result = subprocess.run(["cmd.exe", "/d", "/c", str(capture)], check=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    env = {key.upper(): value for key, value in os.environ.items()}
    for line in result.stdout.splitlines():
        if "=" in line and not line.startswith("="):
            key, value = line.split("=", 1)
            env[key.upper()] = value
    for key in list(env):
        if key.startswith("BK_REMOTE_") or key in (
                "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CC", "CXX", "AR", "RANLIB",
                "PKG_CONFIG_PATH", "PKG_CONFIG_LIBDIR", "PKG_CONFIG_SYSROOT_DIR",
                "ANDROID_NDK_HOME", "ANDROID_NDK_ROOT"):
            env.pop(key, None)
    rust = root / "rustup-windows/toolchains/1.98.1-x86_64-pc-windows-msvc/bin"
    sdk = root / "flutter-windows-3.24.5"
    env.update(
        RUSTUP_HOME=str(root / "rustup-windows"), CARGO_HOME=str(root / "cargo-windows"),
        RUSTUP_TOOLCHAIN="1.98.1", CARGO_BUILD_JOBS="4",
        CARGO_TARGET_DIR=str(root / "rust-target-windows"),
        VCPKG_ROOT=str(root / "vcpkg-windows-view"),
        VCPKG_INSTALLED_ROOT=str(root / "vcpkg-windows-installed"),
        VCPKG_DEFAULT_TRIPLET="x64-windows-static", VCPKG_DEFAULT_HOST_TRIPLET="x64-windows-static",
        LIBCLANG_PATH=str(root / "libclang-windows/clang/native"),
        PUB_CACHE=str(root / "pub-cache-windows"), PUB_HOSTED_URL="https://pub.dev",
        FLUTTER_STORAGE_BASE_URL="https://storage.flutter-io.cn",
        FLUTTER_SUPPRESS_ANALYTICS="true", CI="true", GIT_TERMINAL_PROMPT="0",
        CMAKE_BUILD_PARALLEL_LEVEL="4")
    env["PATH"] = str(rust) + os.pathsep + str(sdk / "bin") + os.pathsep + env["PATH"]
    for header in (root / "vcpkg-downloads/tools/clang").rglob("stddef.h"):
        resource = header.parent.parent
        if resource.parent.name == "clang" and resource.name.startswith("15."):
            env["BINDGEN_EXTRA_CLANG_ARGS"] = '-resource-dir="' + str(resource) + '"'
            break
    return env, rust, sdk

def apply_public_configuration(path, env):
    if path is None:
        return {"status": "development_acceptance_requires_server_configuration", "embedded": False}
    data = json.loads(path.read_text(encoding="utf-8"))
    if set(data) != {"verified", "identity_server", "identity_server_key", "account_server", "evidence"} or data["verified"] is not True or not data["evidence"]:
        raise RuntimeError("Explicit verified public configuration with evidence is required")
    origin = urlsplit(data["account_server"])
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.query or origin.fragment:
        raise RuntimeError("A verified HTTPS account origin is required for an embedded configuration")
    for host in (origin.hostname, data["identity_server"].split(":")[0]):
        if not host or host in ("localhost", "127.0.0.1", "::1") or host.endswith((".test", ".invalid", ".example")):
            raise RuntimeError("Example and loopback endpoints are not distributable configuration")
    if len(base64.b64decode(data["identity_server_key"], validate=True)) != 32:
        raise RuntimeError("Invalid public identity-server key")
    env.update(BK_REMOTE_ID_SERVER=data["identity_server"],
               BK_REMOTE_SERVER_KEY=data["identity_server_key"],
               BK_REMOTE_API_SERVER=data["account_server"].rstrip("/"))
    return {"status": "verified_public_configuration", "embedded": True,
            "file_sha256": sha(path), "configuration": data}

def step(run, name, args, cwd, env, accept_symlink_failure=False):
    write_json(run / (name + "-command.json"), {"command": [str(item) for item in args], "cwd": str(cwd)})
    print("START " + name, flush=True)
    with (run / (name + ".log")).open("w", encoding="utf-8") as log:
        process = subprocess.Popen([str(item) for item in args], cwd=cwd, env=env,
                                   stdout=log, stderr=subprocess.STDOUT)
        (run / (name + ".pid")).write_text(str(process.pid))
        code = process.wait()
    (run / (name + ".exit-code")).write_text(str(code))
    if code and not (accept_symlink_failure and "symlink support" in (run / (name + ".log")).read_text(errors="replace")):
        raise RuntimeError(name + " failed; inspect its recorded log")
    print("FINISH " + name + " " + str(code), flush=True)
    return code

def pe_x64(path):
    data = path.read_bytes()
    offset = struct.unpack_from("<I", data, 0x3c)[0]
    if data[:2] != b"MZ" or data[offset:offset + 4] != b"PE\0\0" or struct.unpack_from("<H", data, offset + 4)[0] != 0x8664:
        raise RuntimeError("Artifact is not an x64 Windows executable: " + str(path))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--toolchain-root", type=Path, default=Path(r"D:\demo2\bk-remote-toolchains"))
    parser.add_argument("--public-config", type=Path)
    args = parser.parse_args()
    source, run, root = args.source.resolve(), args.run.resolve(), args.toolchain_root.resolve()
    if run.exists():
        raise RuntimeError("A new output directory is required; previous evidence is preserved")
    run.mkdir(parents=True)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        expected = entries(manifest)
        verify_source(source, expected)
        flutter = source / "flutter"
        versions = [line.split(":", 1)[1].strip() for line in (flutter / "pubspec.yaml").read_text().splitlines() if line.startswith("version:")]
        if versions != [VERSION]:
            raise RuntimeError("Unexpected product version")
        locks = {name: sha(source / name) for name in ("Cargo.lock", "flutter/pubspec.lock", "libs/portable/Cargo.lock")}
        env, rust, sdk = capture_environment(run, root)
        public = apply_public_configuration(args.public_config, env)
        write_json(run / "source.json", {"source": str(source), "manifest": str(args.manifest.resolve()),
                   "manifest_sha256": sha(args.manifest), "source_tree_sha256": manifest.get("tree_sha256"), "version": VERSION,
                   "started_at": datetime.datetime.now().astimezone().isoformat(), "public_configuration": public,
                   "dependency_locks": locks})
        toolchain = {name: subprocess.check_output([str(rust / (name + ".exe")), "--version"], env=env, text=True).strip() for name in ("rustc", "cargo")}
        if not all(toolchain[name].startswith(name + " 1.98.1 ") for name in ("rustc", "cargo")):
            raise RuntimeError("The pinned Rust toolchain version does not match")
        flutter_version = json.loads((sdk / "bin/cache/flutter.version.json").read_text(encoding="utf-8"))
        if flutter_version.get("frameworkVersion") != "3.24.5" or flutter_version.get("dartSdkVersion") != "3.5.4":
            raise RuntimeError("The pinned Flutter or Dart SDK version does not match")
        toolchain["flutter"] = flutter_version
        write_json(run / "toolchain.json", toolchain)
        target = Path(env["CARGO_TARGET_DIR"])
        if not (source / "target").exists():
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(source / "target"), str(target)], check=True, stdout=subprocess.DEVNULL)
        if os.path.normcase(os.path.realpath(source / "target")) != os.path.normcase(os.path.realpath(target)):
            raise RuntimeError("Unexpected native target junction")
        step(run, "native-virtual-display", [rust / "cargo.exe", "build", "--locked", "--release", "-p", "dylib_virtual_display"], source, env)
        step(run, "native", [rust / "cargo.exe", "build", "--locked", "--release", "--lib", "--features", "hwcodec,vram,flutter"], source, env)
        native_dir = run / "native"; native_dir.mkdir()
        native = {}
        for name, original in {"librustdesk.dll": target / "release/librustdesk.dll",
                               "dylib_virtual_display.dll": target / "release/deps/dylib_virtual_display.dll"}.items():
            pe_x64(original)
            preserved = native_dir / name
            shutil.copy2(original, preserved)
            native[name] = {"path": str(preserved), "sha256": sha(preserved), "bytes": preserved.stat().st_size}
        write_json(run / "native-output.json", native)
        pub = ["cmd.exe", "/d", "/c", sdk / "bin/flutter.bat", "pub", "get", "--offline", "--enforce-lockfile"]
        code = step(run, "flutter-pub", pub, flutter, env, accept_symlink_failure=True)
        plugins = json.loads((flutter / ".flutter-plugins-dependencies").read_text())
        # Flutter 3.24.5 creates both enabled desktop platforms' links even for
        # `build windows`. Prepare only generated directories in this copy.
        junctions = []
        for platform in ("windows", "linux"):
            if not (flutter / platform / "CMakeLists.txt").is_file():
                continue
            links = flutter / platform / "flutter/ephemeral/.plugin_symlinks"
            links.mkdir(parents=True, exist_ok=True)
            for item in plugins.get("plugins", {}).get(platform, []):
                name = item["name"]; destination = Path(item["path"]); link = links / name
                if Path(name).name != name or name in (".", "..") or not destination.is_dir():
                    raise RuntimeError("Invalid or missing locked desktop plugin")
                if not link.exists():
                    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(destination)], check=True, stdout=subprocess.DEVNULL)
                if os.path.normcase(os.path.realpath(link)) != os.path.normcase(os.path.realpath(destination)):
                    raise RuntimeError("Desktop plugin junction mismatch")
                junctions.append({"platform": platform, "name": name, "target": str(destination)})
        write_json(run / "generated-plugin-junctions.json", junctions)
        if code:
            step(run, "flutter-pub-after-junctions", pub, flutter, env)
        step(run, "flutter", ["cmd.exe", "/d", "/c", sdk / "bin/flutter.bat", "build", "windows", "--release", "--no-pub"], flutter, env)
        package = run / "windows-package"; bundle = package / "bundle"; package.mkdir()
        shutil.copytree(flutter / "build/windows/x64/runner/Release", bundle)
        for name, item in native.items():
            output = bundle / name
            if output.exists() and sha(output) != item["sha256"]:
                raise RuntimeError("Flutter bundled a different native library")
            shutil.copy2(item["path"], output)
        supplement_path = root / "windows-bundle-supplements.json"
        supplement = json.loads(supplement_path.read_text())
        for item in supplement["files"]:
            original = checked_relative(Path(supplement["directory"]), item["path"])
            output = bundle / item["path"]
            if sha(original) != item["sha256"] or (output.exists() and sha(output) != item["sha256"]):
                raise RuntimeError("Supplement mismatch: " + item["path"])
            output.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(original, output)
        entry = bundle / "BK Remote.exe"; (bundle / "rustdesk.exe").rename(entry); pe_x64(entry)
        write_json(package / "bundle-manifest.json", {"source_manifest_sha256": sha(args.manifest),
                   "supplement_manifest_sha256": sha(supplement_path),
                   "files": [{"path": str(path.relative_to(bundle)), "bytes": path.stat().st_size, "sha256": sha(path)}
                             for path in sorted(bundle.rglob("*")) if path.is_file()]})
        step(run, "portable", [sys.executable, source / "libs/portable/generate.py", "-f", bundle,
                               "-o", source / "libs/portable", "-e", entry], source / "libs/portable", env)
        built = target / "release/rustdesk-portable-packer.exe"; pe_x64(built)
        candidate = package / ("BK-Remote-" + VERSION + "-windows-x64-unsigned-install.exe")
        shutil.copy2(built, candidate)
        for name, digest in locks.items():
            if sha(source / name) != digest:
                raise RuntimeError("Dependency lock changed: " + name)
        changes = verify_source(source, expected, generated=True)
        write_json(run / "generated-inputs.json", changes)
        inspect = run / "inspect-artifact.ps1"
        inspect.write_text("param([string]$Candidate,[string]$Payload)\n$items=@($Candidate,$Payload) | ForEach-Object { $f=Get-Item -LiteralPath $_; $s=Get-AuthenticodeSignature -LiteralPath $_; [pscustomobject]@{path=$f.FullName;signature_status=[string]$s.Status;signer_subject=if($s.SignerCertificate){$s.SignerCertificate.Subject}else{$null};product_name=$f.VersionInfo.ProductName;file_description=$f.VersionInfo.FileDescription;file_version=$f.VersionInfo.FileVersion;product_version=$f.VersionInfo.ProductVersion} }; $items | ConvertTo-Json -Depth 4\n")
        inspection_env = dict(env)
        inspection_env["PSMODULEPATH"] = str(Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/Modules")
        metadata = subprocess.check_output(["powershell.exe", "-NoProfile", "-File", str(inspect), str(candidate), str(entry)], env=inspection_env, text=True, encoding="utf-8", errors="replace")
        actual = json.loads(metadata); write_json(run / "artifact-metadata.json", actual)
        if not isinstance(actual, list) or len(actual) != 2:
            raise RuntimeError("Both installer and payload metadata are required")
        for item in actual:
            if item.get("product_name") != "BK Remote" or item.get("file_description") != "BK Remote":
                raise RuntimeError("The built installer or payload has incorrect product branding")
            if item.get("file_version") != VERSION or item.get("product_version") != VERSION:
                raise RuntimeError("The built installer or payload has an incorrect product version")
            if item.get("signature_status") != "NotSigned" or item.get("signer_subject") is not None:
                raise RuntimeError("Actual signing status differs from the unsigned candidate contract")
        result = {"path": str(candidate), "sha256": sha(candidate), "bytes": candidate.stat().st_size,
                  "version": VERSION, "source_manifest_sha256": sha(args.manifest),
                  "source_tree_sha256": manifest.get("tree_sha256"), "public_configuration": public,
                  "actual_signature_metadata": actual,
                  "status": "Unsigned development acceptance candidate. Installation, upgrade, four-way physical sessions, long standby, production configuration and formal signing require their own recorded results."}
        write_json(run / "output.json", result)
        (run / "exit-code.txt").write_text("0")
        print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as error:
        (run / "error.txt").write_text(str(error), encoding="utf-8")
        (run / "exit-code.txt").write_text("1")
        raise

if __name__ == "__main__":
    main()
