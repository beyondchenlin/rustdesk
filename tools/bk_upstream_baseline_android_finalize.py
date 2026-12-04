#!/usr/bin/env python3
"""Verify r1's already compiled upstream APK; preserve its failed build receipt."""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
import zipfile

BASE = Path('/mnt/d/demo2/bk-upstream-a0c-20261129-r2')
OLD = BASE / 'android-baseline-r1'
ORIGINAL_DRIVER = BASE / 'build-upstream-android-baseline.py'
ORIGINAL_SHA = '017cf285a2fa73e3bbceb3604e2baa401d32e61e95bbfc59769a3599bd31440f'
REBUILD_DRIVER = BASE / 'build-upstream-android-baseline-v2.py'
REBUILD_SHA = '764bf20b1d6369853b9ea6e626d1d35800b902c24fabb1c977bfc7994106999e'
ARTIFACT_NAME = 'RustDesk-upstream-1.5.3+71-android-arm64-unsigned-baseline.apk'
ARTIFACT_SHA = '06e928489534b4ec4e03f4b060ebee295e29800ddd927fd7455785471578fea2'
PINNED_RECORDS = {
    'job.json': '2b39be8cb82aaae7faf7620026c362aeb0337887c8d498f69eade2ee65a11708',
    'driver.log': '1e0dd41898cc74df3ee05d2c6c69a847a47095439faf38116dfc760802c1aad1',
    'exit-code.txt': '4355a46b19d348dc2f57c046f8ef63d4538ebb936000f3c9ee954a27460dd865',
    'native-build-command.json': '85083c650b0fa758559ee3e95ea007a34216e0cc64c88fc9849c63f1fdef8078',
    'package-build-command.json': 'ffe6c3192c285d51dd0cb2f2bdad38bfc904b265e3de91a4ca37a1956b825c51',
    'source-after-build.json': 'ee6465f3d562b3b4559a44828051573c149de67ae289fac7abaf452084f25ba9',
}
PACKAGE_HELPER_SHA = '810768166ade9a9de901c412469c43309a7c6ec5518788f404a444eb56a85595'

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def read(path):
    return json.loads(Path(path).read_text())

def write(path, value):
    path = Path(path)
    pending = path.with_name(path.name + '.pending')
    pending.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    pending.replace(path)

def identity(pid):
    try:
        return Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None

def load_module(path, expected, name):
    assert sha(path) == expected, 'Reviewed helper changed: ' + str(path)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert sha(path) == expected
    return module

def original_evidence():
    # Never traverse generated build trees, Gradle cache links or user configuration.
    paths = [p for p in OLD.iterdir() if p.is_file()]
    for subdir in ('native', 'verification-tools'):
        paths.extend(p for p in (OLD / subdir).iterdir() if p.is_file())
    return {str(p.relative_to(OLD)): sha(p) for p in sorted(paths)}

def worker(run):
    if sys.flags.optimize != 0:
        raise RuntimeError('Assertions must remain enabled')
    state = read(run / 'job.json')
    expected = state['verification_driver_sha256']
    state.update(state='running', worker_pid=os.getpid(), worker_identity=identity(os.getpid()), started_at=now())
    write(run / 'job.json', state)
    code = 1
    try:
        assert sha(__file__) == expected
        shutil.copyfile(__file__, run / 'verification-driver.py')
        old = load_module(ORIGINAL_DRIVER, ORIGINAL_SHA, 'original_upstream_build')
        rebuild = load_module(REBUILD_DRIVER, REBUILD_SHA, 'corrected_upstream_build')
        assert sha(OLD / 'build-driver.py') == ORIGINAL_SHA
        for name, digest in PINNED_RECORDS.items():
            assert sha(OLD / name) == digest, 'Original failed evidence changed: ' + name
        original_job = read(OLD / 'job.json')
        assert original_job['job_id'] == '219d636f-a6c2-480c-a416-d3d3d04d292f'
        assert original_job['state'] == 'failed' and original_job['exit_code'] == 1
        assert original_job['stage'] == 'package-metadata' and original_job['driver_sha256'] == ORIGINAL_SHA
        assert original_job['failure'] == "FileNotFoundError: [Errno 2] No such file or directory: '/mnt/d/demo2/bk-remote-android-sdk/build-tools/36.0.0/aapt2'"
        assert (OLD / 'exit-code.txt').read_text().strip() == '1' and not (OLD / 'output.json').exists()
        assert identity(original_job['worker_pid']) != original_job['worker_identity'], 'Original worker still running'
        receipts = {name: read(OLD / (name + '-command.json')) for name in ('native-build', 'native-inspection', 'flutter-pub', 'package-build')}
        assert all(x.get('exit_code') == 0 for x in receipts.values())
        assert receipts['native-build']['command'] == ['bash', 'flutter/ndk_arm64.sh']
        assert receipts['package-build']['command'] == [str(old.FLUTTER / 'bin/flutter'), 'build', 'apk', '--release', '--split-per-abi', '--target-platform', 'android-arm64', '--no-pub']
        assert receipts['native-build']['cwd'] == str(OLD / 'source')
        assert receipts['package-build']['cwd'] == str(OLD / 'source/flutter')
        assert re.search(r'Compiling\s+rustdesk\s+v1\.5\.3', (OLD / 'native-build.log').read_text())
        assert 'Built build/app/outputs/flutter-apk/app-arm64-v8a-release.apk' in (OLD / 'package-build.log').read_text()
        before = original_evidence()
        write(run / 'original-evidence-before.json', before)
        archived = run / 'original-receipts'
        archived.mkdir()
        for name in PINNED_RECORDS:
            shutil.copyfile(OLD / name, archived / name)
        shutil.copyfile(ORIGINAL_DRIVER, archived / 'actual-build-driver.py')
        shutil.copyfile(REBUILD_DRIVER, run / 'reproducible-build-driver.py')
        manifest = old.checked_manifest()
        assert sha(OLD / 'source-manifest.json') == old.MANIFEST_SHA
        source = OLD / 'source'
        locks = read(OLD / 'locks-before.json')
        after_build = read(OLD / 'source-after-build.json')
        assert after_build['fixed_source_files_verified'] == 1149 and after_build['source_tree_sha256'] == old.TREE
        assert after_build['runtime_drift'] == [] and after_build['locks'] == locks
        def sources_unchanged():
            old.checked_manifest()
            for item in manifest['files']:
                path = source / item['path']
                assert path.resolve() == path.absolute() and path.stat().st_size == item['bytes'] and sha(path) == item['sha256'], item['path']
            assert locks == {name: sha(source / name) for name in ('Cargo.lock', 'flutter/pubspec.lock')}
            assert sha(source / 'src/version.rs') == after_build['generated_version_sha256']
        sources_unchanged()
        original_apk = OLD / ARTIFACT_NAME
        built_apk = source / 'flutter/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk'
        assert sha(original_apk) == ARTIFACT_SHA == sha(built_apk)
        artifact = run / ARTIFACT_NAME
        shutil.copyfile(original_apk, artifact)
        assert sha(artifact) == ARTIFACT_SHA
        native = run / 'native'
        native.mkdir()
        native_report = read(OLD / 'native/native-validation.json')
        assert native_report['passed'] is True and native_report['errors'] == [] and native_report['status'] == 'completed'
        native_hashes = {x['file']: x['sha256'] for x in native_report['files']}
        assert set(native_hashes) == {'liblibrustdesk.so', 'libc++_shared.so'}
        for name, digest in native_hashes.items():
            assert sha(OLD / 'native' / name) == digest
            shutil.copyfile(OLD / 'native' / name, native / name)
        assert (OLD / 'native/exit-code.txt').read_text().strip() == '0'
        shutil.copyfile(OLD / 'native/exit-code.txt', native / 'exit-code.txt')
        shutil.copyfile(OLD / 'native/native-output.sha256', native / 'native-output.sha256')
        helpers = run / 'verification-tools'
        helpers.mkdir()
        pm = old.PRODUCT / 'source-evidence/source-manifest.json'
        assert sha(pm) == '0bcb819a17ef510eaaf807ed3d9d92d12fa3a5133e05d0cf60c6d68f7731b314'
        fixed_helpers = {x['path']: x['snapshot_sha256'] for x in read(pm)['files']}
        helper_hashes = {}
        for name in ('verify-android-native.py', 'verify-android-strip-provenance.py', 'verify-android-package.py'):
            path = old.PRODUCT / 'source/scripts/bk-remote' / name
            digest = fixed_helpers['scripts/bk-remote/' + name]
            assert sha(path) == digest
            if name != 'verify-android-package.py':
                assert sha(OLD / 'verification-tools' / name) == digest
            shutil.copyfile(path, helpers / name)
            helper_hashes[name] = digest
        package_helper = load_module(helpers / 'verify-android-package.py', PACKAGE_HELPER_SHA, 'package_layout_checks')
        package_tools = rebuild.checked_package_tools()
        write(run / 'package-tool-provenance.json', package_tools)
        env = os.environ.copy()
        removed = 0
        for name in ('JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'LD_PRELOAD', 'LD_LIBRARY_PATH', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONOPTIMIZE'):
            if name in env:
                del env[name]
                removed += 1
        write(run / 'verification-environment.json', {'removed_override_count': removed, 'values_recorded': False})
        def command(name, argv, accepted=(0,)):
            state.update(stage=name, stage_started_at=now())
            write(run / 'job.json', state)
            receipt = {'command': list(map(str, argv)), 'cwd': str(run), 'started_at': now()}
            proc = subprocess.run(receipt['command'], cwd=run, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)
            (run / (name + '.log')).write_text(proc.stdout)
            receipt.update(exit_code=proc.returncode, finished_at=now())
            write(run / (name + '-command.json'), receipt)
            assert proc.returncode in accepted, name + ' failed'
            return proc.stdout
        command('native-inspection', [sys.executable, helpers / 'verify-android-native.py', native])
        bt = old.SDK / 'build-tools/35.0.0'
        badging = command('package-metadata', [bt / 'aapt2', 'dump', 'badging', artifact])
        assert re.search(r"package: name='com\.carriez\.flutter_hbb' versionCode='2071' versionName='1\.5\.3'", badging)
        labels = re.findall(r"^application-label(?:-[^:]+)?:'([^']*)'$", badging, re.M)
        assert labels and all(x == 'RustDesk' for x in labels)
        assert "native-code: 'arm64-v8a'" in badging and 'application-debuggable' not in badging
        assert "minSdkVersion:'22'" in badging and "targetSdkVersion:'36'" in badging, 'Unexpected aapt2 SDK metadata'
        assert "launchable-activity: name='com.carriez.flutter_hbb.MainActivity'" in badging
        command('zip-alignment', [bt / 'zipalign', '-c', '-P', '16', '-v', '4', artifact])
        unsigned = command('unsigned-signature-check', [old.P / 'lib/jvm/bin/java', '-jar', bt / 'lib/apksigner.jar', 'verify', '--verbose', '--print-certs', artifact], accepted=(1,))
        assert 'DOES NOT VERIFY' in unsigned and ('Missing META-INF/MANIFEST.MF' in unsigned or 'No signatures' in unsigned)
        with zipfile.ZipFile(artifact) as archive:
            names = archive.namelist()
            assert len(names) == len(set(names)) and archive.testzip() is None
            layout = package_helper.unsigned_layout(archive, artifact.read_bytes())
            assert not layout['v1_signature_files'] and not layout['apk_signing_block_footer'] and layout['unexplained_pre_directory_bytes'] == 0
            libraries = {n: package_helper.elf_info(archive.read(n)) for n in names if n.startswith('lib/') and n.endswith('.so')}
            assert {'lib/arm64-v8a/' + n for n in ('librustdesk.so', 'libc++_shared.so', 'libflutter.so', 'libapp.so')} <= set(libraries)
            assert all(n.startswith('lib/arm64-v8a/') for n in libraries)
            icon = 'assets/flutter_assets/assets/icon.svg'
            assert hashlib.sha256(archive.read(icon)).hexdigest() == sha(source / 'flutter/assets/icon.svg')
            payload = {n: hashlib.sha256(archive.read(n)).hexdigest() for n in names if not n.endswith('/')}
        write(run / 'package-content.json', {'unsigned_layout': layout, 'native_libraries': libraries, 'all_payload_entries': payload, 'label_count': len(labels), 'brand_icon_sha256': sha(source / 'flutter/assets/icon.svg')})
        command('native-strip-provenance', [sys.executable, helpers / 'verify-android-strip-provenance.py', native, artifact])
        strips = list(run.glob('strip-provenance-*/result.json'))
        assert len(strips) == 1 and read(strips[0])['passed'] is True
        sources_unchanged()
        assert sha(built_apk) == ARTIFACT_SHA == sha(artifact)
        assert before == original_evidence(), 'Original failed run was modified'
        assert rebuild.checked_package_tools() == package_tools
        assert sha(__file__) == expected == sha(run / 'verification-driver.py')
        assert sha(ORIGINAL_DRIVER) == ORIGINAL_SHA and sha(REBUILD_DRIVER) == REBUILD_SHA
        assert all(sha(helpers / name) == digest for name, digest in helper_hashes.items())
        write(run / 'original-evidence-after.json', before)
        write(run / 'source-verification.json', {'source_files': 1149, 'source_tree_sha256': old.TREE, 'runtime_drift': [], 'locks': locks, 'canonical_and_build_sources_unchanged': True})
        output = {'created_at': now(), 'kind': 'fixed-upstream-performance-comparison', 'validation_method': 'independent_postbuild_verification', 'source_commit': old.COMMIT, 'common_commit': old.COMMON, 'source_tree_sha256': old.TREE, 'source_manifest_sha256': old.MANIFEST_SHA, 'source_files': 1149, 'source': str(source), 'artifact': str(artifact), 'sha256': ARTIFACT_SHA, 'bytes': artifact.stat().st_size, 'brand': 'RustDesk', 'application_id': 'com.carriez.flutter_hbb', 'source_version': '1.5.3+71', 'version_name': '1.5.3', 'version_code': 2071, 'signing_status': 'unsigned_release_comparison', 'installed': False, 'performance_measured': False, 'installable_test_signing_pending': True, 'product_long_term_key_used': False, 'recompiled': False, 'actual_build_driver_sha256': ORIGINAL_SHA, 'reproducible_build_driver_sha256': REBUILD_SHA, 'postbuild_verifier_sha256': expected, 'verification_job_id': state['job_id'], 'verification_run': str(run), 'original_build_run': str(OLD), 'original_build_job_id': original_job['job_id'], 'original_build_state': 'failed', 'original_build_exit_code': 1, 'original_failed_records': PINNED_RECORDS, 'successful_build_stage_receipts': {name: {'path': str(OLD / (name + '-command.json')), 'sha256': sha(OLD / (name + '-command.json')), 'exit_code': 0} for name in receipts}, 'original_evidence_manifest_sha256': sha(run / 'original-evidence-before.json'), 'package_tool_sha256': package_tools, 'verification_helper_sha256': helper_hashes, 'native_strip_receipt': str(strips[0]), 'native_strip_receipt_sha256': sha(strips[0]), 'recovery_scope': 'Only copied artifacts and new verification records; original failed r1 and all source files are unchanged.'}
        write(run / 'output.json', output)
        code = 0
    except Exception as error:
        state['failure'] = type(error).__name__ + ': ' + str(error)
        print(state['failure'], flush=True)
    finally:
        state.update(state='completed' if code == 0 else 'failed', exit_code=code, finished_at=now())
        write(run / 'job.json', state)
        (run / 'exit-code.txt').write_text(str(code) + '\n')
    return code

def main():
    if sys.flags.optimize != 0:
        raise RuntimeError('Assertions must remain enabled')
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('launch', 'worker', 'status'))
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args()
    assert re.fullmatch(r'v[1-9][0-9]*', args.run_id)
    run = BASE / ('android-baseline-r1-verification-' + args.run_id)
    if args.action == 'launch':
        run.mkdir()
        write(run / 'job.json', {'job_id': str(uuid.uuid4()), 'created_at': now(), 'state': 'launching', 'run': str(run), 'verification_driver_sha256': sha(__file__), 'purpose': 'postbuild-verification-only', 'original_build_run': str(OLD)})
        with (run / 'verifier.log').open('wb') as log:
            process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'worker', '--run-id', args.run_id], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        print(json.dumps({'run': str(run), 'worker_pid': process.pid, 'recompiled': False}))
        return 0
    if args.action == 'worker':
        return worker(run)
    state = read(run / 'job.json')
    if state['state'] in ('launching', 'running') and (not state.get('worker_pid') or identity(state['worker_pid']) != state.get('worker_identity')):
        state['recorded_state'] = state['state']
        state['state'] = 'interrupted_or_unconfirmed'
    print(json.dumps(state, indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
