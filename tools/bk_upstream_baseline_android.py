#!/usr/bin/env python3
"""Build only the fixed upstream Android comparison; never install or sign it."""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import sys
import time
import uuid
import zipfile

BASE = Path('/mnt/d/demo2/bk-upstream-a0c-20261129-r2')
TOOLS = Path('/mnt/d/demo2/bk-remote-toolchains')
PRODUCT = Path('/mnt/d/demo2/bk-v75-20261129-r4')
SDK = Path('/mnt/d/demo2/bk-remote-android-sdk')
NDK = Path('/home/ai/bk-remote-build/android-ndk-r28c')
P = TOOLS / 'wsl-build-env'
FLUTTER = TOOLS / 'flutter-3.24.5'
PACKAGE_TOOLS = {
    SDK / 'build-tools/35.0.0/aapt2': 'd1096e11aba9c974644369ee3c50d239acac3f3428ffa928e5b9c14dfb7a57de',
    SDK / 'build-tools/35.0.0/zipalign': 'a205d94a45c8522ca1b571dcbe190df145c818f0a29dfb366e4dd78eef4f56a7',
    SDK / 'build-tools/35.0.0/lib/apksigner.jar': '00ef9948f843fe395d2440ae3ef41405b8040a6d5d46493bd1902ac0ee6deae7',
    P / 'lib/jvm/bin/java': 'dc1555c019f39e58fa83b12aac0342358f4c76be547735b78a9de66e6fd5c386',
    NDK / 'toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip': '1da35c6bcee9649adcaadf8a493132c3b7205901149622836d28e42d7fca7267',
}
MANIFEST_SHA = '9b20e4e13094a11e003622da6e9770898d3126854105871763db24a67ad7cd6c'
TREE = '97ea3ebb4001e91d090ae2f4dd23c72b9b5a5fe7dab8d6a0c9242eda0b73004e'
COMMIT = 'a0c0963c483fc8f1aeed4547787d1673adcb583c'
COMMON = '450cc1d7b729cfa8d19b5a7527c9cc2fe54cf5eb'
BRIDGES = {
    'src/bridge_generated.rs': '6019a863cae2bd85e12993de1e926313454a668f935894c4bfa71a4e2c3f4c39',
    'src/bridge_generated.io.rs': 'e481a83c090d10277da4020b3d724deedfddfc2cc44862a259b98ebfcc1813b4',
    'flutter/lib/generated_bridge.dart': 'b68ea66847d48179fd3db828c516619c28d60853147d9ff99d83d9ce19951d8b',
    'flutter/lib/generated_bridge.freezed.dart': '5c41889f95d46ef4b57eba34fc4c29b51e76efaada2abf51e6c0cbbc112ae3d4',
}
INIT = '''// Applies solely to the independent fixed-upstream app module.
def source = System.getenv('UPSTREAM_ANDROID_SOURCE')
if (source == null) { throw new GradleException('Missing independent source') }
def expected = new File(source, 'flutter/android').canonicalFile
gradle.startParameter.offline = true
gradle.beforeProject { project ->
    if (project.rootDir.canonicalFile == expected && project.path == ':app') {
        project.plugins.withId('com.android.application') {
            project.extensions.getByName('androidComponents').finalizeDsl { android ->
                android.ndkVersion = '28.2.13676358'
                android.buildTypes.getByName('release').signingConfig = null
                project.logger.lifecycle('UPSTREAM_UNSIGNED_BASELINE_NDK=28.2.13676358')
            }
        }
    }
}
'''

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def checked_package_tools():
    observed = {}
    for path, expected in PACKAGE_TOOLS.items():
        assert path.is_file(), 'Required package verifier is missing: ' + str(path)
        assert sha(path) == expected, 'Package verification tool changed: ' + str(path)
        observed[str(path)] = expected
    return observed

def write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.pending')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    temporary.replace(path)

def process_identity(pid):
    try:
        # The command field may contain spaces; start-time is the 20th field after it.
        return Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None

def checked_manifest():
    path = BASE / 'source-manifest.json'
    assert sha(path) == MANIFEST_SHA, 'Fixed upstream manifest changed'
    manifest = json.loads(path.read_text())
    assert (manifest['source_commit'], manifest['common_commit'], manifest['version'], manifest['tree_sha256']) == (COMMIT, COMMON, '1.5.3+71', TREE)
    assert len(manifest['files']) == 1149
    names = set()
    for item in manifest['files']:
        name = item['path']
        assert name not in names and not PurePosixPath(name).is_absolute() and '..' not in PurePosixPath(name).parts
        names.add(name)
        path = BASE / 'source' / name
        assert not path.is_symlink() and sha(path) == item['sha256'], name
    for name, digest in BRIDGES.items():
        assert sha(BASE / 'source' / name) == digest, name
    return manifest

def build(run):
    if sys.flags.optimize != 0:
        raise RuntimeError('Assertions must remain enabled')
    state = json.loads((run / 'job.json').read_text())
    expected_driver = state['driver_sha256']
    state.update(state='running', worker_pid=os.getpid(), worker_identity=process_identity(os.getpid()), started_at=now())
    write(run / 'job.json', state)
    exit_code = 1
    try:
        assert sha(__file__) == expected_driver, 'Driver changed after launch'
        shutil.copyfile(__file__, run / 'build-driver.py')
        assert sha(run / 'build-driver.py') == expected_driver
        package_tools = checked_package_tools()
        write(run / 'package-tool-provenance.json', package_tools)
        locks = []
        for name in ('bk-android-native.lock', 'bk-android-package.lock'):
            handle = (TOOLS / name).open('a')
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locks.append(handle)
        manifest = checked_manifest()
        source = run / 'source'
        source.mkdir()
        for item in manifest['files']:
            target = source / item['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BASE / 'source' / item['path'], target)
            assert sha(target) == item['sha256'], item['path']
        shutil.copyfile(BASE / 'source-manifest.json', run / 'source-manifest.json')
        shutil.copyfile(BASE / 'bridge-provenance.json', run / 'bridge-provenance.json')
        assert not (source / 'flutter/android/key.properties').exists()
        assert re.search(r'^version:\s*1\.5\.3\+71\s*$', (source / 'flutter/pubspec.yaml').read_text(), re.M)
        assert 'applicationId "com.carriez.flutter_hbb"' in (source / 'flutter/android/app/build.gradle').read_text()

        verifier_dir = run / 'verification-tools'
        verifier_dir.mkdir()
        product_manifest_path = PRODUCT / 'source-evidence/source-manifest.json'
        assert sha(product_manifest_path) == '0bcb819a17ef510eaaf807ed3d9d92d12fa3a5133e05d0cf60c6d68f7731b314'
        product_files = {x['path']: x['snapshot_sha256'] for x in json.loads(product_manifest_path.read_text())['files']}
        verifier_hashes = {}
        for name in ('verify-android-native.py', 'verify-android-strip-provenance.py'):
            relative = 'scripts/bk-remote/' + name
            original = PRODUCT / 'source' / relative
            assert sha(original) == product_files[relative]
            shutil.copyfile(original, verifier_dir / name)
            verifier_hashes[name] = sha(original)
        write(run / 'verification-tool-provenance.json', verifier_hashes)

        env = os.environ.copy()
        removed = []
        custom_input_names = {'DART_DEFINES', 'CUSTOM_CLIENT_CONFIG', 'FLUTTER_CUSTOM_CONFIG', 'RENDEZVOUS_SERVER', 'RENDEZVOUS_SERVERS', 'RS_PUB_KEY', 'API_SERVER', 'RELAY_SERVER', 'INLINED_CUSTOM_CLIENT'}
        for name in list(env):
            if name in custom_input_names or name.startswith(('BK_REMOTE_', 'RUSTDESK_', 'ORG_GRADLE_PROJECT_', 'CARGO_PROFILE_', 'CARGO_BUILD_', 'CARGO_TARGET_', 'RUSTC', 'RUSTDOC', 'CFLAGS', 'CXXFLAGS', 'CPPFLAGS', 'LDFLAGS', 'ARFLAGS', 'CC_', 'CXX_', 'AR_', 'RANLIB_', 'LD_', 'BINDGEN_EXTRA_CLANG_ARGS')) or name in {'RUSTFLAGS', 'CARGO_ENCODED_RUSTFLAGS', 'CARGO_ENCODED_RUSTDOCFLAGS', 'GRADLE_OPTS', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'CC', 'CXX', 'AR', 'RANLIB', 'LD', 'TARGET_CC', 'TARGET_CXX', 'TARGET_AR', 'TARGET_LD', 'HOST_CC', 'HOST_CXX', 'PKG_CONFIG_PATH', 'PKG_CONFIG_LIBDIR', 'PKG_CONFIG_SYSROOT_DIR', 'OPENSSL_DIR', 'OPENSSL_NO_VENDOR'}:
                env.pop(name)
                removed.append(name)
        write(run / 'environment-sanitization.json', {'removed_variable_count': len(removed), 'values_recorded': False, 'kind': 'fixed-upstream-performance-comparison', 'product_signing_material_used': False})
        llvm = NDK / 'toolchains/llvm/prebuilt/linux-x86_64'
        sysroot = llvm / 'sysroot'
        bindgen = '--target=aarch64-linux-android21 --sysroot=' + str(sysroot) + ' -resource-dir=' + str(llvm / 'lib/clang/19')
        gradle_home = run / 'gradle-home'
        (gradle_home / 'init.d').mkdir(parents=True)
        for name in ('caches', 'wrapper', 'native'):
            cached = TOOLS / 'gradle-home' / name
            if cached.is_dir():
                (gradle_home / name).symlink_to(cached, target_is_directory=True)
        (gradle_home / 'init.d/upstream-baseline.gradle').write_text(INIT, encoding='utf-8')
        (gradle_home / 'gradle.properties').write_text('org.gradle.workers.max=2\norg.gradle.daemon=false\n', encoding='utf-8')
        env.update({
            'RUSTUP_HOME': str(TOOLS / 'rustup-home'), 'CARGO_HOME': str(TOOLS / 'cargo-home'), 'RUSTUP_TOOLCHAIN': '1.98.1',
            'PATH': ':'.join(map(str, [P / 'bin', TOOLS / 'cargo-home/bin', TOOLS / 'vcpkg', FLUTTER / 'bin', SDK / 'platform-tools', SDK / 'cmdline-tools/latest/bin'])) + ':' + env.get('PATH', ''),
            'CARGO_PROFILE_RELEASE_RPATH': 'false', 'CARGO_NET_OFFLINE': 'true', 'CARGO_BUILD_JOBS': '2',
            'CARGO_TARGET_DIR': '/home/ai/bk-remote-build/rust-target', 'ANDROID_NDK_HOME': str(NDK), 'ANDROID_NDK_ROOT': str(NDK),
            'VCPKG_ROOT': str(TOOLS / 'vcpkg'), 'VCPKG_INSTALLED_ROOT': str(TOOLS / 'vcpkg/installed'),
            'LIBCLANG_PATH': str(llvm / 'lib'), 'HOST_CC': str(P / 'bin/gcc'), 'HOST_CXX': str(P / 'bin/g++'), 'PERL': str(P / 'bin/perl'),
            'BINDGEN_EXTRA_CLANG_ARGS': bindgen, 'BINDGEN_EXTRA_CLANG_ARGS_aarch64_linux_android': bindgen,
            'CFLAGS_aarch64_linux_android': '--target=aarch64-linux-android21', 'CXXFLAGS_aarch64_linux_android': '--target=aarch64-linux-android21',
            'CONDA_PREFIX': str(P), 'JAVA_HOME': str(P / 'lib/jvm'), 'ANDROID_HOME': str(SDK), 'ANDROID_SDK_ROOT': str(SDK),
            'ANDROID_USER_HOME': str(TOOLS / 'android-user-home'), 'PUB_CACHE': str(TOOLS / 'pub-cache'),
            'GRADLE_USER_HOME': str(gradle_home), 'UPSTREAM_ANDROID_SOURCE': str(source),
            'CI': 'true', 'FLUTTER_SUPPRESS_ANALYTICS': 'true',
        })

        def command(name, argv, cwd=source, accepted=(0,)):
            argv = list(map(str, argv))
            state.update(stage=name, stage_started_at=now())
            write(run / 'job.json', state)
            receipt = {'command': argv, 'cwd': str(cwd), 'started_at': now()}
            with (run / (name + '.log')).open('wb') as log:
                proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                receipt.update(pid=proc.pid, process_identity=process_identity(proc.pid))
                write(run / (name + '-command.json'), receipt)
                code = proc.wait()
            receipt.update(exit_code=code, finished_at=now())
            write(run / (name + '-command.json'), receipt)
            assert code in accepted, name + ' failed with exit ' + str(code)
            return (run / (name + '.log')).read_text(errors='replace')

        framework = json.loads((FLUTTER / 'bin/cache/flutter.version.json').read_text())
        assert framework['frameworkVersion'] == '3.24.5' and framework['dartSdkVersion'].startswith('3.5.4')
        assert re.search(r'^Pkg.Revision\s*=\s*28\.2\.13676358\s*$', (NDK / 'source.properties').read_text(), re.M)
        assert command('vcpkg-version', ['git', '-C', TOOLS / 'vcpkg', 'rev-parse', 'HEAD']).strip() == '9e593bb18ea69cc5095e012465dcd675a822ed0d'
        assert command('rust-version', ['rustc', '--version']).startswith('rustc 1.98.1 ')
        assert command('cargo-version', ['cargo', '--version']).startswith('cargo 1.98.1 ')
        assert command('cargo-ndk-version', ['cargo', 'ndk', '--version']).strip() == 'cargo-ndk 3.1.2'
        command('java-version', [P / 'lib/jvm/bin/java', '-version'])
        archives = {}
        for name in ('aom', 'avcodec', 'avformat', 'avutil', 'cpu_features', 'jpeg', 'ndk_compat', 'opus', 'turbojpeg', 'vpx', 'yuv'):
            archive = TOOLS / 'vcpkg/installed/arm64-android/lib' / ('lib' + name + '.a')
            output = command('archive-' + name, [llvm / 'bin/llvm-readelf', '-h', archive])
            machines = re.findall(r'Machine:\s*(.+)', output)
            assert machines and all(x.strip() == 'AArch64' for x in machines), name
            archives[name] = sha(archive)
        write(run / 'native-archive-provenance.json', archives)
        locks_before = {name: sha(source / name) for name in ('Cargo.lock', 'flutter/pubspec.lock')}
        write(run / 'locks-before.json', locks_before)
        (source / 'build.rs').touch()
        native_started = time.time()
        native_log = command('native-build', ['bash', 'flutter/ndk_arm64.sh'])
        assert re.search(r'Compiling\s+rustdesk\s+v1\.5\.3', native_log), 'No actual upstream root compilation recorded'
        compiled = Path(env['CARGO_TARGET_DIR']) / 'aarch64-linux-android/release/liblibrustdesk.so'
        assert compiled.stat().st_mtime >= native_started - 2, 'Native output predates this build'
        native = run / 'native'
        native.mkdir()
        shutil.copyfile(compiled, native / 'liblibrustdesk.so')
        shutil.copyfile(sysroot / 'usr/lib/aarch64-linux-android/libc++_shared.so', native / 'libc++_shared.so')
        (native / 'exit-code.txt').write_text('0\n')
        (native / 'native-output.sha256').write_text(''.join(sha(native / name) + '  ' + name + '\n' for name in ('liblibrustdesk.so', 'libc++_shared.so')))
        command('native-inspection', [sys.executable, verifier_dir / 'verify-android-native.py', native])
        jni = source / 'flutter/android/app/src/main/jniLibs/arm64-v8a'
        jni.mkdir(parents=True)
        shutil.copyfile(native / 'liblibrustdesk.so', jni / 'librustdesk.so')
        shutil.copyfile(native / 'libc++_shared.so', jni / 'libc++_shared.so')
        (source / 'flutter/android/local.properties').write_text('sdk.dir=' + str(SDK) + '\nflutter.sdk=' + str(FLUTTER) + '\n')
        command('flutter-pub', [FLUTTER / 'bin/flutter', 'pub', 'get', '--offline', '--enforce-lockfile'], source / 'flutter')
        command('package-build', [FLUTTER / 'bin/flutter', 'build', 'apk', '--release', '--split-per-abi', '--target-platform', 'android-arm64', '--no-pub'], source / 'flutter')
        assert locks_before == {name: sha(source / name) for name in locks_before}, 'Dependency lock drift'
        source_drift = [item['path'] for item in manifest['files'] if sha(source / item['path']) != item['sha256']]
        assert not source_drift, 'Frozen source drift: ' + str(source_drift)
        checked_manifest()
        generated_version = source / 'src/version.rs'
        write(run / 'source-after-build.json', {'fixed_source_files_verified': 1149, 'source_tree_sha256': TREE, 'runtime_drift': source_drift, 'generated_version_sha256': sha(generated_version) if generated_version.exists() else None, 'locks': locks_before})
        built = source / 'flutter/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk'
        artifact = run / 'RustDesk-upstream-1.5.3+71-android-arm64-unsigned-baseline.apk'
        shutil.copyfile(built, artifact)
        build_tools = SDK / 'build-tools/35.0.0'
        badging = command('package-metadata', [build_tools / 'aapt2', 'dump', 'badging', artifact])
        assert re.search(r"package: name='com\.carriez\.flutter_hbb' versionCode='2071' versionName='1\.5\.3'", badging)
        labels = re.findall(r"^application-label(?:-[^:]+)?:'([^']*)'$", badging, re.M)
        assert labels and all(label == 'RustDesk' for label in labels), 'Upstream label mismatch'
        assert "native-code: 'arm64-v8a'" in badging
        command('zip-alignment', [build_tools / 'zipalign', '-c', '-P', '16', '-v', '4', artifact])
        verification = command('unsigned-signature-check', [P / 'lib/jvm/bin/java', '-jar', build_tools / 'lib/apksigner.jar', 'verify', '--verbose', '--print-certs', artifact], accepted=(1,))
        assert 'DOES NOT VERIFY' in verification and ('Missing META-INF/MANIFEST.MF' in verification or 'No signatures' in verification), 'Unexpected signature verifier failure'
        data = artifact.read_bytes()
        end = data.rfind(b'PK\x05\x06')
        assert end >= 0
        central = struct.unpack_from('<I', data, end + 16)[0]
        assert data[central - 16:central] != b'APK Sig Block 42', 'Unexpected signing block'
        with zipfile.ZipFile(artifact) as archive:
            assert not any(re.match(r'META-INF/[^/]+\.(RSA|DSA|EC|SF)$', name, re.I) for name in archive.namelist())
            assert archive.testzip() is None
        command('native-strip-provenance', [sys.executable, verifier_dir / 'verify-android-strip-provenance.py', native, artifact])
        assert checked_package_tools() == package_tools, 'Package tool drift'
        assert sha(__file__) == expected_driver, 'Driver changed during build'
        write(run / 'output.json', {'created_at': now(), 'kind': 'fixed-upstream-performance-comparison', 'source_commit': COMMIT, 'common_commit': COMMON, 'source_tree_sha256': TREE, 'source_manifest_sha256': MANIFEST_SHA, 'source_files': 1149, 'source': str(source), 'artifact': str(artifact), 'sha256': sha(artifact), 'bytes': artifact.stat().st_size, 'brand': 'RustDesk', 'application_id': 'com.carriez.flutter_hbb', 'source_version': '1.5.3+71', 'version_name': '1.5.3', 'version_code': 2071, 'signing_status': 'unsigned_release_comparison', 'installed': False, 'performance_measured': False, 'installable_test_signing_pending': True, 'product_long_term_key_used': False, 'driver_sha256': expected_driver, 'package_tool_sha256': package_tools, 'recovery': 'Preserve evidence and artifact; remove only this standalone run directory. No main repository, fourth candidate, installed app or global dependency configuration was changed.'})
        exit_code = 0
    except Exception as error:
        state['failure'] = type(error).__name__ + ': ' + str(error)
        print(state['failure'], flush=True)
    finally:
        state.update(state='completed' if exit_code == 0 else 'failed', exit_code=exit_code, finished_at=now())
        write(run / 'job.json', state)
        (run / 'exit-code.txt').write_text(str(exit_code) + '\n')
    return exit_code

def main():
    if sys.flags.optimize != 0:
        raise RuntimeError('Assertions must remain enabled')
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('launch', 'worker', 'status'))
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args()
    assert re.fullmatch(r'r[1-9][0-9]*', args.run_id)
    run = BASE / ('android-baseline-' + args.run_id)
    if args.action == 'launch':
        assert not run.exists(), 'Preserve prior attempts; choose a new run id'
        run.mkdir()
        write(run / 'job.json', {'job_id': str(uuid.uuid4()), 'created_at': now(), 'state': 'launching', 'run': str(run), 'driver_sha256': sha(__file__), 'source_commit': COMMIT})
        with (run / 'driver.log').open('ab') as log:
            process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'worker', '--run-id', args.run_id], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        print(json.dumps({'run': str(run), 'worker_pid': process.pid, 'status_command': [sys.executable, str(Path(__file__).resolve()), 'status', '--run-id', args.run_id]}))
        return 0
    if args.action == 'worker':
        return build(run)
    state = json.loads((run / 'job.json').read_text())
    if state['state'] in ('running', 'launching') and (not state.get('worker_pid') or process_identity(state['worker_pid']) != state.get('worker_identity')):
        state['recorded_state'] = state['state']
        state['state'] = 'interrupted_or_unconfirmed'
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
