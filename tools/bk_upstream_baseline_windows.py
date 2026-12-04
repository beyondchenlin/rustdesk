#!/usr/bin/env python3
"""Prepare and build an isolated upstream Windows performance baseline.
No product installation, service changes, code generation or performance sampling.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import zipfile

COMMIT = "a0c0963c483fc8f1aeed4547787d1673adcb583c"
COMMON = "450cc1d7b729cfa8d19b5a7527c9cc2fe54cf5eb"
VERSION = "1.5.3+71"
BRIDGES = {
    "src/bridge_generated.rs": "6019a863cae2bd85e12993de1e926313454a668f935894c4bfa71a4e2c3f4c39",
    "src/bridge_generated.io.rs": "e481a83c090d10277da4020b3d724deedfddfc2cc44862a259b98ebfcc1813b4",
    "flutter/lib/generated_bridge.dart": "b68ea66847d48179fd3db828c516619c28d60853147d9ff99d83d9ce19951d8b",
    "flutter/lib/generated_bridge.freezed.dart": "5c41889f95d46ef4b57eba34fc4c29b51e76efaada2abf51e6c0cbbc112ae3d4",
}
HELPER_SHA = "e119eb527a5825a566576f05e3b846d4131c352dfa231c414ec709e1273fd41e"

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])

def extract(archive, destination):
    with tarfile.open(archive) as tar:
        for member in tar:
            relative = PurePosixPath(member.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError("Unsafe archived path")
            output = destination.joinpath(*relative.parts)
            if member.isdir():
                output.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                output.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, output.open("xb") as target:
                    shutil.copyfileobj(source, target)
            elif member.issym():
                # Match Windows Git's core.symlinks=false representation.
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(member.linkname.encode("utf-8"))
            else:
                raise RuntimeError("Unsupported archived member: " + member.name)

def prepare(args):
    run = args.run.resolve()
    if run.exists():
        raise RuntimeError("A new baseline directory is required")
    run.mkdir(parents=True)
    repository = args.repo.resolve()
    if git(repository, "rev-parse", COMMIT + "^{commit}").decode().strip() != COMMIT:
        raise RuntimeError("Pinned upstream commit is unavailable")
    links = {}
    for item in git(repository, "ls-tree", "-r", "-z", COMMIT).decode().split("\0"):
        if item.startswith("160000 "):
            spec, name = item.split("\t")
            links[name] = spec.split()[2]
    if links != {"libs/hbb_common": COMMON}:
        raise RuntimeError("Unexpected upstream submodule graph")
    source = run / "source"
    source.mkdir()
    archive = run / "upstream-client.tar"
    with archive.open("wb") as stream:
        subprocess.run(["git", "-C", str(repository), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", COMMIT],
                       stdout=stream, check=True)
    extract(archive, source)
    common_archive = run / "upstream-common.tar"
    with common_archive.open("wb") as stream:
        subprocess.run(["git", "-C", str(repository / "libs/hbb_common"),
                        "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                        "archive", "--format=tar", COMMON], stdout=stream, check=True)
    extract(common_archive, source / "libs/hbb_common")
    evidence = json.loads(args.bridge_evidence.read_text(encoding="utf-8"))
    if evidence["head"] != COMMIT or not evidence["bridge_input_equal_to_commit_after_line_ending_normalization"]:
        raise RuntimeError("Original bridge provenance does not match upstream")
    for name, digest in BRIDGES.items():
        if evidence["bridges"][name]["sha256"] != digest:
            raise RuntimeError("Unexpected recorded bridge digest")
        original = args.candidate / "source" / name
        target = source / name
        if target.exists() or sha(original) != digest:
            raise RuntimeError("Bridge is not the recorded supplementary input")
        shutil.copy2(original, target)
    expected_input = git(repository, "show", COMMIT + ":src/flutter_ffi.rs")
    if (source / "src/flutter_ffi.rs").read_bytes() != expected_input:
        raise RuntimeError("Bridge input differs from the exact upstream blob")
    versions = [line.split(":", 1)[1].strip()
                for line in (source / "flutter/pubspec.yaml").read_text().splitlines()
                if line.startswith("version:")]
    if versions != [VERSION]:
        raise RuntimeError("Unexpected upstream version")
    files = [{"path": path.relative_to(source).as_posix(), "sha256": sha(path),
              "bytes": path.stat().st_size,
              "origin": "existing_recorded_generated_bridge" if path.relative_to(source).as_posix() in BRIDGES else "pinned_git_archive"}
             for path in sorted(source.rglob("*")) if path.is_file()]
    tree = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    manifest = {"source_commit": COMMIT, "common_commit": COMMON, "version": VERSION,
                "tree_sha256": tree, "files": files,
                "archives": {"client_sha256": sha(archive), "common_sha256": sha(common_archive)},
                "bridge_evidence_path": str(args.bridge_evidence.resolve()),
                "bridge_evidence_sha256": sha(args.bridge_evidence),
                "scope": "Exact upstream tracked source plus four explicitly recorded existing generated bridge inputs. No BK runtime source imported."}
    write(run / "source-manifest.json", manifest)
    shutil.copy2(args.bridge_evidence, run / "bridge-provenance.json")
    shutil.copytree(source, run / "windows-source")
    for record in files:
        if sha(run / "windows-source" / record["path"]) != record["sha256"]:
            raise RuntimeError("The baseline build copy differs")
    write(run / "preparation.json", {
        "prepared_at": datetime.datetime.now().astimezone().isoformat(),
        "source_manifest_sha256": sha(run / "source-manifest.json"),
        "source_tree_sha256": tree, "file_count": len(files),
        "source": str(source), "build_copy": str(run / "windows-source"),
        "original_repository_untouched": True,
        "cleanup": "After preserving artifacts and evidence, remove only this standalone baseline directory. No Git worktree metadata, branches or installed products were changed.",
        "tool_sha256": sha(__file__), "status": "prepared_not_built_or_measured"})
    print(json.dumps({"prepared": str(run), "tree_sha256": tree, "files": len(files)}), flush=True)

def build(args):
    base = args.run.resolve()
    source = base / "windows-source"
    run = base / "windows-build"
    if run.exists():
        raise RuntimeError("Preserve previous build evidence; use a new prepared baseline")
    run.mkdir()
    helper = args.candidate / "source/tools/bk_v11_windows_candidate.py"
    if sha(helper) != HELPER_SHA:
        raise RuntimeError("Pinned environment helper changed")
    spec = importlib.util.spec_from_file_location("recorded_environment", helper)
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    manifest = json.loads((base / "source-manifest.json").read_text())
    if manifest["source_commit"] != COMMIT or manifest["version"] != VERSION:
        raise RuntimeError("Unexpected baseline manifest")
    expected = tools.entries(manifest)
    tools.verify_source(source, expected)
    root = args.toolchain_root.resolve()
    env, rust, sdk = tools.capture_environment(run, root)
    # Keep the pinned upstream defaults and release profile. No inherited
    # product customization, compiler wrapper or profile override is used.
    explicit = {"DART_DEFINES", "CUSTOM_CLIENT_CONFIG", "FLUTTER_CUSTOM_CONFIG",
                "RENDEZVOUS_SERVER", "RENDEZVOUS_SERVERS", "RS_PUB_KEY", "API_SERVER",
                "RELAY_SERVER", "INLINED_CUSTOM_CLIENT", "RUSTC", "RUSTC_WRAPPER",
                "RUSTC_WORKSPACE_WRAPPER", "RUSTC_BOOTSTRAP", "RUSTFLAGS",
                "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS", "CARGO_BUILD_TARGET"}
    removed = []
    for key in list(env):
        if key in explicit or key.startswith(("BK_REMOTE_", "RUSTDESK_", "CARGO_PROFILE_")) or (
                key.startswith("CARGO_TARGET_") and key.endswith(("_RUSTFLAGS", "_LINKER"))):
            removed.append(key)
            env.pop(key)
    env.update(CARGO_BUILD_JOBS="2", CMAKE_BUILD_PARALLEL_LEVEL="2")
    write(run / "environment-sanitization.json", {"removed_names": sorted(removed),
          "explicit_names": sorted(explicit), "values_recorded": False,
          "release_profile": "Pinned source profile; no command-line optimization override"})
    supplement_file = root / "windows-bundle-supplements.json"
    supplement = json.loads(supplement_file.read_text())
    workflow = (source / ".github/workflows/third-party-RustDeskTempTopMostWindow.yml").read_text()
    if supplement["privacy_commit"] not in workflow:
        raise RuntimeError("Supplementary privacy component differs from the pinned upstream workflow")
    for record in supplement["files"]:
        if sha(tools.checked_relative(Path(supplement["directory"]), record["path"])) != record["sha256"]:
            raise RuntimeError("An upstream supplementary input changed before compilation")
    write(run / "supplement-preflight.json", {"manifest_sha256": sha(supplement_file),
          "privacy_commit": supplement["privacy_commit"], "files_checked": len(supplement["files"])})
    versions = {name: subprocess.check_output([str(rust / (name + ".exe")), "--version"],
                env=env, text=True).strip() for name in ("rustc", "cargo")}
    if not all(versions[name].startswith(name + " 1.98.1 ") for name in versions):
        raise RuntimeError("Pinned native tool version changed")
    framework = json.loads((sdk / "bin/cache/flutter.version.json").read_text())
    if framework.get("frameworkVersion") != "3.24.5" or framework.get("dartSdkVersion") != "3.5.4":
        raise RuntimeError("Pinned framework tool version changed")
    versions["flutter"] = framework
    write(run / "toolchain.json", versions)
    write(run / "source.json", {"commit": COMMIT, "common_commit": COMMON, "version": VERSION,
          "tree_sha256": manifest["tree_sha256"], "source_manifest_sha256": sha(base / "source-manifest.json"),
          "entry_tool_sha256": sha(__file__), "environment_helper_sha256": sha(helper),
          "concurrency": 2, "embedded_custom_configuration": False,
          "scope": "Upstream performance baseline preparation only; not installed or performance measured."})
    locks = {name: sha(source / name) for name in ("Cargo.lock", "flutter/pubspec.lock")}
    target = Path(env["CARGO_TARGET_DIR"])
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(source / "target"), str(target)],
                   check=True, stdout=subprocess.DEVNULL)
    if os.path.normcase(os.path.realpath(source / "target")) != os.path.normcase(os.path.realpath(target)):
        raise RuntimeError("Unexpected baseline target junction")
    try:
        tools.step(run, "native-virtual-display", [rust / "cargo.exe", "build", "--locked", "--release",
                   "-p", "dylib_virtual_display"], source, env)
        tools.step(run, "native", [rust / "cargo.exe", "build", "--locked", "--release", "--lib",
                   "--features", "hwcodec,vram,flutter"], source, env)
        native = {}
        preserved = run / "native"
        preserved.mkdir()
        for name, original in {"librustdesk.dll": target / "release/librustdesk.dll",
                               "dylib_virtual_display.dll": target / "release/deps/dylib_virtual_display.dll"}.items():
            tools.pe_x64(original)
            shutil.copy2(original, preserved / name)
            native[name] = {"path": str(preserved / name), "sha256": sha(preserved / name)}
        write(run / "native-output.json", native)
        flutter = source / "flutter"
        pub = ["cmd.exe", "/d", "/c", sdk / "bin/flutter.bat", "pub", "get", "--offline", "--enforce-lockfile"]
        code = tools.step(run, "flutter-pub", pub, flutter, env, accept_symlink_failure=True)
        plugins = json.loads((flutter / ".flutter-plugins-dependencies").read_text())
        junctions = []
        for platform in ("windows", "linux"):
            if not (flutter / platform / "CMakeLists.txt").is_file():
                continue
            links = flutter / platform / "flutter/ephemeral/.plugin_symlinks"
            links.mkdir(parents=True, exist_ok=True)
            for item in plugins.get("plugins", {}).get(platform, []):
                name = item["name"]; destination = Path(item["path"]); link = links / name
                if Path(name).name != name or name in (".", "..") or not destination.is_dir():
                    raise RuntimeError("Invalid baseline plugin")
                if not link.exists():
                    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(destination)],
                                   check=True, stdout=subprocess.DEVNULL)
                if os.path.normcase(os.path.realpath(link)) != os.path.normcase(os.path.realpath(destination)):
                    raise RuntimeError("Baseline plugin junction mismatch")
                junctions.append({"platform": platform, "name": name, "target": str(destination)})
        write(run / "generated-plugin-junctions.json", junctions)
        if code:
            tools.step(run, "flutter-pub-after-junctions", pub, flutter, env)
        tools.step(run, "flutter", ["cmd.exe", "/d", "/c", sdk / "bin/flutter.bat",
                   "build", "windows", "--release", "--no-pub"], flutter, env)
        bundle = run / "bundle"
        shutil.copytree(flutter / "build/windows/x64/runner/Release", bundle)
        for name, record in native.items():
            output = bundle / name
            if output.exists() and sha(output) != record["sha256"]:
                raise RuntimeError("The baseline bundled a different native library")
            shutil.copy2(record["path"], output)
        supplement_file = root / "windows-bundle-supplements.json"
        supplement = json.loads(supplement_file.read_text())
        workflow = (source / ".github/workflows/third-party-RustDeskTempTopMostWindow.yml").read_text()
        if supplement["privacy_commit"] not in workflow:
            raise RuntimeError("Supplementary privacy component differs from the pinned upstream workflow")
        for record in supplement["files"]:
            original = tools.checked_relative(Path(supplement["directory"]), record["path"])
            output = bundle / record["path"]
            if sha(original) != record["sha256"] or (output.exists() and sha(output) != record["sha256"]):
                raise RuntimeError("Pinned upstream supplement mismatch")
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, output)
        entry = bundle / "rustdesk.exe"
        tools.pe_x64(entry)
        if any(sha(source / name) != digest for name, digest in locks.items()):
            raise RuntimeError("A baseline dependency lock changed")
        changes = tools.verify_source(source, expected, generated=True)
        write(run / "generated-inputs.json", changes)
        inspect = run / "inspect.ps1"
        inspect.write_text("param([string]$Artifact)\n$f=Get-Item -LiteralPath $Artifact; $s=Get-AuthenticodeSignature -LiteralPath $Artifact; [pscustomobject]@{product_name=$f.VersionInfo.ProductName;file_version=$f.VersionInfo.FileVersion;product_version=$f.VersionInfo.ProductVersion;signature_status=[string]$s.Status} | ConvertTo-Json\n")
        inspect_env = dict(env)
        inspect_env["PSMODULEPATH"] = str(Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/Modules")
        metadata = json.loads(subprocess.check_output(["powershell.exe", "-NoProfile", "-File",
                   str(inspect), str(entry)], env=inspect_env, text=True, errors="replace"))
        if metadata["product_name"] != "RustDesk" or metadata["file_version"] != VERSION or metadata["product_version"] != VERSION:
            raise RuntimeError("Baseline executable branding or version differs from upstream")
        write(run / "artifact-metadata.json", metadata)
        bundle_files = [{"path": p.relative_to(bundle).as_posix(), "sha256": sha(p),
                         "bytes": p.stat().st_size} for p in sorted(bundle.rglob("*")) if p.is_file()]
        write(run / "bundle-manifest.json", {"files": bundle_files, "supplements_sha256": sha(supplement_file)})
        package = run / ("RustDesk-upstream-" + VERSION + "-windows-x64-baseline.zip")
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
            for record in bundle_files:
                zipped.write(bundle / record["path"], record["path"])
        write(run / "output.json", {"commit": COMMIT, "version": VERSION,
              "executable": str(entry), "executable_sha256": sha(entry),
              "archive": str(package), "archive_sha256": sha(package), "bytes": package.stat().st_size,
              "source_tree_sha256": manifest["tree_sha256"], "metadata": metadata,
              "status": "Complete upstream Windows release bundle; not installed, launched or measured."})
        (run / "exit-code.txt").write_text("0")
        print("UPSTREAM_BASELINE_BUILD_COMPLETED", flush=True)
    except Exception as error:
        (run / "error.txt").write_text(str(error), encoding="utf-8")
        (run / "exit-code.txt").write_text("1")
        raise

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "build"))
    parser.add_argument("--repo", type=Path, default=Path(r"D:\demo2\rustdesk"))
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, default=Path(r"D:\demo2\bk-v75-20261129-r4"))
    parser.add_argument("--bridge-evidence", type=Path, default=Path(r"D:\demo2\rustdesk\.local\implementation-20261129\baseline-bridge-provenance\original-host-evidence.json"))
    parser.add_argument("--toolchain-root", type=Path, default=Path(r"D:\demo2\bk-remote-toolchains"))
    args = parser.parse_args()
    prepare(args) if args.action == "prepare" else build(args)

if __name__ == "__main__":
    main()
