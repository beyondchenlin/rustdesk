#!/usr/bin/env python3
"""Sign only the reviewed build-79 APK with the existing BK Remote Android identity.
No key generation, ACL changes, credential files, dependency changes, or private-key export.
--preflight never consumes stdin. --sign-existing requires review and parent approval.
"""
import argparse, datetime, hashlib, json, os, pathlib, re, stat, subprocess, sys, zipfile

ROOT = pathlib.Path("/mnt/d/demo2/bk-remote-toolchains")
SCRIPTS = pathlib.Path(__file__).resolve().parent
JDK = ROOT / "wsl-build-env/lib/jvm"
TOOLS = pathlib.Path("/mnt/d/demo2/bk-remote-android-sdk/build-tools/35.0.0")
JAVA, KEYTOOL, JAR = JDK/"bin/java", JDK/"bin/keytool", TOOLS/"lib/apksigner.jar"
VAULT = pathlib.Path("/home/ai/bk-remote-signing")
KEY = VAULT/"bk-remote-android-release-v1.p12"
BACKUP = pathlib.Path("/mnt/d/demo2/bk-remote-signing/recovery/bk-remote-android-release-v1.p12")
KEY_SHA = "aa52466053de468d05cb5b80c0c16cb40feb5f2f7dfdcacb6e239b8b652084a4"
CERT_SHA = "b2d06798be164a0bec891e423d5cc6a6e964ddb8f29246bc9fbafb38043c6835"
ALIAS = "bk-remote-android-release"
PREVIOUS = ROOT/"android-release-signed-native78-20261201-135159-51e4d8e2/BK-Remote-1.5.3+78-android-arm64-release-signed.apk"
PREVIOUS_SHA = "f29d9bb85b52ec7d17a84b15e199998780b419d346ee08675224ad5234cf294f"
TOOL_HASHES = {
    str(JAVA):"dc1555c019f39e58fa83b12aac0342358f4c76be547735b78a9de66e6fd5c386",
    str(KEYTOOL):"f323fe507e00ef5c6d6c1d66f1e214e7190f4cbcb3f308b8d7feb8141ae429bf",
    str(JAR):"00ef9948f843fe395d2440ae3ef41405b8040a6d5d46493bd1902ac0ee6deae7",
    str(TOOLS/"zipalign"):"a205d94a45c8522ca1b571dcbe190df145c818f0a29dfb366e4dd78eef4f56a7",
    str(TOOLS/"aapt"):"393c4c87f675f9555c50921fb53be1f3893cacd29f2270c4863e2e3f99583c39"}
SIGNER = [str(JAVA), "-Xmx1024M", "-jar", str(JAR)]

def require(value, message):
    if not value:
        raise RuntimeError(message)

def digest(path):
    h = hashlib.sha256()
    with pathlib.Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
    return h.hexdigest()

def no_redirect(path):
    path = pathlib.Path(path)
    require(path.is_absolute(), "Signing path is not absolute")
    for item in (path, *path.parents):
        if item.exists() or item.is_symlink():
            require(not item.is_symlink() and item.resolve() == item, "Signing path is redirected")

def command(args, log=None, secret=None, input_bytes=None, expected=0):
    env = os.environ.copy()
    env.update(LANG="C.UTF-8", LC_ALL="C.UTF-8", JAVA_HOME=str(JDK))
    for name in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH"):
        env.pop(name, None)
    if secret is not None and pathlib.Path(str(args[0])) == KEYTOOL:
        env["BK_REMOTE_RELEASE_PASSWORD"] = secret
    result = subprocess.run([str(x) for x in args], input=input_bytes, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=env, timeout=180)
    output = result.stdout.decode("utf-8", "replace")
    if secret:
        output = output.replace(secret, "[REDACTED]")
    if log is not None:
        with pathlib.Path(log).open("x", encoding="utf-8") as stream:
            stream.write(output)
    require(result.returncode == expected, "A signing tool failed; inspect its sanitized log")
    return output

def package_metadata(apk, expected_code, run=None, label="package"):
    badging = command([TOOLS/"aapt", "dump", "badging", apk],
                      run/(label+"-badging.txt") if run else None)
    expected = "package: name='com.bkremote.client' versionCode='%d' versionName='1.5.3'" % expected_code
    require(expected in badging, "Unexpected application identity or version")
    require("sdkVersion:'22'" in badging and "targetSdkVersion:'36'" in badging, "Unexpected SDK range")
    require("application-label:'BK Remote'" in badging and "application-debuggable" not in badging,
            "Unexpected brand or debug setting")
    require("native-code: 'arm64-v8a'" in badging, "Unexpected ABI")
    command([TOOLS/"zipalign", "-c", "-P", "16", "-v", "4", apk],
            run/(label+"-alignment.txt") if run else None)
    return badging

def signature(apk, run=None, label="signature"):
    verified = command(SIGNER+["verify", "--verbose", "--print-certs", "--min-sdk-version", "22", str(apk)],
                       run/(label+".txt") if run else None)
    for scheme in ("v1", "v2", "v3"):
        require(re.search(r"Verified using "+scheme+r" scheme[^:\n]*:\s*true", verified) is not None,
                "A required signature scheme is absent")
    require("Number of signers: 1" in verified, "Unexpected signer count")
    cert = re.search(r"Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]{64})", verified)
    require(cert is not None and cert[1].lower() == CERT_SHA, "Existing Android signing identity differs")
    return verified

def payload(apk):
    with zipfile.ZipFile(apk) as archive:
        require(len(archive.namelist()) == len(set(archive.namelist())), "Duplicate APK entry")
        return {i.filename:hashlib.sha256(archive.read(i)).hexdigest()
                for i in archive.infolist() if not i.is_dir()}

def inputs(manifest, manifest_sha):
    require(os.name == "posix" and os.getuid() == 1000 and pathlib.Path.home() == pathlib.Path("/home/ai"),
            "Unexpected Linux execution identity")
    require(manifest.name == "release-input.json" and manifest.parent.parent == ROOT/"logs"
            and re.fullmatch(r"android-signing79-\d{8}-\d{6}-[0-9a-f]{8}", manifest.parent.name), "Unexpected reviewed signing input location")
    no_redirect(manifest)
    require(digest(manifest) == manifest_sha, "Signing input manifest differs")
    data = json.loads(manifest.read_text())
    require(data["schema"] == "bk-full79-sign-input-v1", "Unexpected input manifest")
    require(digest(pathlib.Path(__file__)) == data["worker_sha256"], "Reviewed signing worker differs")
    run = pathlib.Path(data["android_run"])
    require(run.parent == ROOT/"logs" and re.fullmatch(r"android-candidate-full79-20261204-\d{8}-\d{6}", run.name), "Unexpected complete build run")
    no_redirect(run)
    require((run/"exit-code.txt").read_text().strip() == "0", "Complete candidate build is not successful")
    for name, expected in data["receipts"].items():
        require(not pathlib.Path(name).is_absolute() and ".." not in pathlib.Path(name).parts, "Invalid receipt path")
        path = run/name
        no_redirect(path)
        require(digest(path) == expected, "A required build receipt changed")
    apk = pathlib.Path(data["unsigned_apk"])
    require(apk == run/"BK-Remote-1.5.3-79-arm64-unsigned-candidate.apk", "Unexpected unsigned candidate")
    no_redirect(apk)
    require(digest(apk) == data["unsigned_sha256"], "Unsigned APK changed")
    evidence = pathlib.Path(data["verification_report"])
    require(evidence.parent.parent == run and evidence.parent.name.startswith("inspection-") and evidence.name == "result.json", "Unexpected package report")
    no_redirect(evidence)
    require(digest(evidence) == data["verification_report_sha256"], "Package report changed")
    report = json.loads(evidence.read_text())
    require(report["validation_checks_passed"] is True and report["apk"] == str(apk)
            and report["sha256"] == data["unsigned_sha256"] and report["frozen_source_version"] == "1.5.3+79"
            and str(report["version_code"]) == "2079" and report["package"] == "com.bkremote.client", "Candidate package verification is incomplete")
    config = json.loads((run/"configuration-status.json").read_text())
    require(config["kind"] == "full-profile-acceptance-candidate" and config["verified_production_configuration"] is True
            and config["inherited_BK_REMOTE_environment_cleared"] is True and config["verified_identity_and_relay"] is True
            and config["account_server"] == "https://remote.dongfengqi.top" and config["account_feature_available"] is True, "Native-only configuration is incomplete")
    import runpy
    require(config == runpy.run_path(str(SCRIPTS/"bk-public-full77.py"))["configuration"](run/"public-native-record.json"), "Native public evidence differs")
    with zipfile.ZipFile(apk) as native_apk:
        raw=native_apk.read("lib/arm64-v8a/librustdesk.so")
        require(config["identity_server"].encode() in raw and config["identity_server_key"].encode() in raw and config["account_server"].encode() in raw, "Native public defaults missing in signed input")
    source_evidence = pathlib.Path(data["source_evidence"])
    no_redirect(source_evidence)
    require(digest(source_evidence/"source-manifest.json") == digest(run/"source-manifest.json") == data["source_manifest_sha256"], "Shared source manifest changed")
    source_manifest = json.loads((source_evidence/"source-manifest.json").read_text())
    require(source_manifest["tree_sha256"] == data["source_tree_sha256"], "Shared source tree differs")
    verifier = SCRIPTS/"prepare-candidate-snapshot-20261129.py"
    require(digest(verifier) == data["source_verifier_sha256"], "Reviewed source verifier changed")
    command([sys.executable, verifier, "verify", "--evidence", source_evidence, "--built"])
    native = run/"native"
    require((native/"exit-code.txt").read_text().strip() == "0" and digest(native/"native-validation.json") == data["native_verification_sha256"], "Native build or receipt differs")
    native_report = json.loads((native/"native-validation.json").read_text())
    require(native_report["passed"] is True and len(native_report["files"]) == 2, "Native inspection is incomplete")
    for item in native_report["files"]:
        require(item["file"] in ("liblibrustdesk.so", "libc++_shared.so") and digest(native/item["file"]) == item["sha256"], "Archived native library differs")
    strip_path = pathlib.Path(data["strip_report"])
    require(strip_path.parent.parent == run and strip_path.parent.name.startswith("strip-provenance-") and strip_path.name == "result.json", "Unexpected native provenance report")
    no_redirect(strip_path)
    require(str(strip_path.relative_to(run)) in data["receipts"], "Native provenance was not frozen")
    strip = json.loads(strip_path.read_text())
    require(strip["passed"] is True and strip["apk"] == str(apk) and strip["apk_sha256"] == data["unsigned_sha256"] and len(strip["items"]) == 2, "Native package provenance is incomplete")
    with zipfile.ZipFile(apk) as archive:
        for item in strip["items"]:
            require(item["source"] in ("liblibrustdesk.so", "libc++_shared.so") and item["packaged"] in ("librustdesk.so", "libc++_shared.so"), "Unexpected native provenance item")
            require(item["exact_bytes_match"] is True and item["source_unchanged"] is True
                    and digest(native/item["source"]) == item["source_sha256"]
                    and hashlib.sha256(archive.read("lib/arm64-v8a/"+item["packaged"])).hexdigest() == item["packaged_sha256"], "Native provenance no longer matches candidate")
    for path, expected in TOOL_HASHES.items():
        no_redirect(path)
        require(digest(path) == expected, "A verified signing tool changed")
    for path in (VAULT, KEY, BACKUP):
        no_redirect(path)
    require(VAULT.is_dir() and KEY.is_file() and BACKUP.is_file(), "Existing identity files are required")
    require(stat.S_IMODE(VAULT.stat().st_mode) == 0o700 and VAULT.stat().st_uid == os.getuid(), "Existing private directory protection differs")
    require(stat.S_IMODE(KEY.stat().st_mode) == 0o600 and KEY.stat().st_uid == os.getuid(), "Existing private key protection differs")
    require(digest(KEY) == KEY_SHA and digest(BACKUP) == KEY_SHA, "Existing encrypted identity differs")
    no_redirect(PREVIOUS)
    require(digest(PREVIOUS) == PREVIOUS_SHA, "Previous signed package differs")
    package_metadata(PREVIOUS, 2078)
    signature(PREVIOUS)
    package_metadata(apk, 2079)
    unsigned = command(SIGNER+["verify", "--verbose", "--print-certs", "--min-sdk-version", "22", str(apk)], expected=1)
    require("DOES NOT VERIFY" in unsigned and "Missing META-INF/MANIFEST.MF" in unsigned, "Input must be an unsigned release package")
    entries = payload(apk)
    require("META-INF/MANIFEST.MF" not in entries and not any(re.fullmatch(r"META-INF/[^/]+\.(SF|RSA|DSA|EC)", n, re.I) for n in entries), "Input already has a signature")
    return data, apk, entries

def sign(manifest, manifest_sha, run, secret):
    data, apk, entries = inputs(manifest, manifest_sha)
    require(re.fullmatch(r"/mnt/d/demo2/bk-remote-toolchains/android-release-signed-native79-\d{8}-\d{6}-[0-9a-f]{8}", str(run)) is not None,
            "Unexpected new signing output path")
    no_redirect(run)
    require(run.is_dir() and not any(run.iterdir()), "Output directory must be new and empty")
    before = package_metadata(apk, 2079, run, "unsigned")
    cert = run/"bk-remote-android-release-certificate.der"
    command([KEYTOOL, "-J-Duser.language=en", "-J-Duser.country=US", "-exportcert", "-keystore", BACKUP,
             "-storetype", "PKCS12", "-alias", ALIAS, "-storepass:env", "BK_REMOTE_RELEASE_PASSWORD", "-file", cert],
            run/"public-certificate-export.txt", secret=secret)
    require(digest(cert) == CERT_SHA, "Recovered signer certificate differs")
    out = run/"BK-Remote-1.5.3+79-android-arm64-release-signed.apk"
    require(not out.exists(), "Signed output already exists")
    args = SIGNER+["sign", "--ks", str(BACKUP), "--ks-type", "PKCS12", "--ks-key-alias", ALIAS,
                  "--ks-pass", "stdin", "--key-pass", "stdin", "--min-sdk-version", "22",
                  "--v1-signing-enabled", "true", "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
                  "--v4-signing-enabled", "false", "--v1-signer-name", "BKREMOTE", "--debuggable-apk-permitted", "false",
                  "--alignment-preserved", "true", "--out", str(out), str(apk)]
    command(args, run/"signing.txt", secret=secret, input_bytes=(secret+"\n"+secret+"\n").encode("ascii"))
    signature(out, run)
    require(package_metadata(out, 2079, run, "signed") == before, "Signing changed package metadata")
    after = payload(out)
    added = {"META-INF/MANIFEST.MF", "META-INF/BKREMOTE.SF", "META-INF/BKREMOTE.RSA"}
    require(set(after)-set(entries) == added and set(entries) <= set(after)
            and all(after[n] == v for n,v in entries.items()), "Signing changed a non-signature payload")
    require(digest(apk) == data["unsigned_sha256"] and digest(KEY) == KEY_SHA and digest(BACKUP) == KEY_SHA,
            "A source or existing identity changed")
    require(digest(manifest) == manifest_sha and digest(pathlib.Path(data["verification_report"])) == data["verification_report_sha256"],
            "Signing inputs changed during signing")
    report = {
        "schema":"bk-full79-same-key-signing-v1", "passed":True, "package":"com.bkremote.client",
        "version_name":"1.5.3", "version_code":2079, "build_number":79,
        "apk":str(out), "apk_sha256":digest(out), "apk_size":out.stat().st_size,
        "unsigned_apk":str(apk), "unsigned_sha256":data["unsigned_sha256"],
        "certificate_sha256":CERT_SHA, "encrypted_container_sha256":KEY_SHA,
        "same_signer_as_previous_apk":True, "previous_version_code":2078,
        "identity_files_unchanged":True, "source_unchanged":True,
        "non_signature_payload_count":len(entries), "signature_files_added":sorted(added),
        "verified_schemes":["v1","v2","v3"], "alignment_16k_verified":True,
        "signature_upgrade_compatibility_verified":True, "actual_upgrade_installation_verified":False,
        "real_remote_connection_verified":False, "formal_product_acceptance":False,
        "input_manifest_sha256":manifest_sha,
        "native_source_manifest_sha256":data["native_source_manifest_sha256"],
        "native_verification_sha256":data["native_verification_sha256"],
        "new_native_source_verified":True, "old_main_library_reused":False,
        "source_tree_sha256":data["source_tree_sha256"], "configuration_kind":"full-profile-acceptance-candidate",
        "verified_production_configuration":True, "verified_identity_and_relay":True, "account_feature_available":True,"client_account_verified":False,
        "checked_at":datetime.datetime.now(datetime.timezone.utc).isoformat()}
    with (run/"signing-result.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2); stream.write("\n")
    with (run/"apk.sha256").open("x") as stream:
        stream.write(report["apk_sha256"]+"  "+out.name+"\n")
    print(json.dumps({"passed":True,"report":str(run/"signing-result.json"),"apk":str(out),"sha256":report["apk_sha256"]}))

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", required=True, type=pathlib.Path)
    p.add_argument("--manifest-sha256", required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--sign-existing", type=pathlib.Path)
    args = p.parse_args()
    require(re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256) is not None, "Invalid manifest digest")
    if args.preflight:
        data, apk, entries = inputs(args.manifest, args.manifest_sha256)
        print(json.dumps({"passed":True,"secret_read":False,"key_created":False,"identity_reused":True,
                          "unsigned_apk":str(apk),"unsigned_sha256":data["unsigned_sha256"],
                          "certificate_sha256":CERT_SHA,"payload_files":len(entries)}))
        return
    raw = sys.stdin.buffer.readline(131)
    require(raw.endswith(b"\n") and 21 <= len(raw) <= 129, "Invalid controlled secret transport")
    secret = raw[:-1].decode("ascii")
    require(all(33 <= ord(c) <= 126 for c in secret), "Invalid controlled secret transport")
    sign(args.manifest, args.manifest_sha256, args.sign_existing, secret)

if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"passed":False,"error_type":type(error).__name__,
                          "message":str(error) if isinstance(error, RuntimeError) else "Signing stopped; preserve all existing identity files and inspect sanitized logs."}))
        raise SystemExit(1)
