#!/usr/bin/env bash
set -Eeuo pipefail
test "$#" = 2 || { echo 'Usage: build-candidate-android-20261201.sh <frozen-source-evidence> <verified-public-native-record>'; exit 2; }
TOOLS=/mnt/d/demo2/bk-remote-toolchains
REPO=/mnt/d/demo2/rustdesk
SOURCE_EVIDENCE="$(realpath "$1")"
SOURCE="$(cat "$SOURCE_EVIDENCE/snapshot-path.txt")"
P="$TOOLS/wsl-build-env"
NDK=/home/ai/bk-remote-build/android-ndk-r28c
SDK=/mnt/d/demo2/bk-remote-android-sdk
FLUTTER="$TOOLS/flutter-3.24.5"
VCPKG_ROOT="$TOOLS/vcpkg"
RUN="$TOOLS/logs/android-candidate-full79-20261204-$(date +%Y%m%d-%H%M%S)"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec 9>"$TOOLS/bk-android-native.lock"
flock -n 9 || { echo 'Another Android native build holds this cache'; exit 1; }
exec 8>"$TOOLS/bk-android-package.lock"
flock -n 8 || { echo 'Another Android package build holds this cache'; exit 1; }
mkdir "$RUN"
printf '%s\n' "$RUN" > "$TOOLS/current-android-candidate-full79-20261204.txt"
exec > >(tee "$RUN/driver.log") 2>&1
trap 'rc=$?; printf "%s\n" "$rc" > "$RUN/exit-code.txt"; date --iso-8601=seconds > "$RUN/finished-at.txt"; echo "ANDROID_CANDIDATE_EXIT=$rc"' EXIT
date --iso-8601=seconds > "$RUN/started-at.txt"
printf 'SOURCE=%s\nSOURCE_EVIDENCE=%s\n' "$SOURCE" "$SOURCE_EVIDENCE"
cp "$SOURCE_EVIDENCE/source-manifest.json" "$RUN/source-manifest.json"
sha256sum "$SCRIPT_DIR/prepare-candidate-snapshot-20261129.py" "$SCRIPT_DIR/verify-android-native.py" "$SCRIPT_DIR/verify-android-package.py" "$SCRIPT_DIR/verify-android-strip-provenance.py" "${BASH_SOURCE[0]}" > "$RUN/build-tools.sha256"
# Native ID/key and the account origin are verified public deployment settings.
# Clear all inherited product values before selecting the three public defaults.
for bk_remote_env_name in ${!BK_REMOTE_@}; do unset "$bk_remote_env_name"; done
cp -- "$2" "$RUN/public-native-record.json"
python3 "$SCRIPT_DIR/bk-public-full77.py" "$RUN/public-native-record.json" "$RUN/configuration-status.json" > "$RUN/native-public-env.txt"
mapfile -t PUBLIC_NATIVE < "$RUN/native-public-env.txt"
test "${#PUBLIC_NATIVE[@]}" = 3
export BK_REMOTE_ID_SERVER="${PUBLIC_NATIVE[0]}" BK_REMOTE_SERVER_KEY="${PUBLIC_NATIVE[1]}"
export BK_REMOTE_API_SERVER="${PUBLIC_NATIVE[2]}"
sha256sum "$RUN/public-native-record.json" "$SCRIPT_DIR/bk-public-full77.py" >> "$RUN/build-tools.sha256"
export RUSTUP_HOME="$TOOLS/rustup-home" CARGO_HOME="$TOOLS/cargo-home" RUSTUP_TOOLCHAIN=1.98.1
export PATH="$P/bin:$CARGO_HOME/bin:$VCPKG_ROOT:$FLUTTER/bin:$PATH"
export CARGO_PROFILE_RELEASE_RPATH=false CARGO_NET_OFFLINE=true CARGO_BUILD_JOBS=3
export CARGO_TARGET_DIR=/home/ai/bk-remote-build/rust-target
export ANDROID_NDK_HOME="$NDK" ANDROID_NDK_ROOT="$NDK"
export VCPKG_ROOT VCPKG_INSTALLED_ROOT="$VCPKG_ROOT/installed"
export LIBCLANG_PATH="$NDK/toolchains/llvm/prebuilt/linux-x86_64/lib"
export HOST_CC="$P/bin/gcc" HOST_CXX="$P/bin/g++" PERL="$P/bin/perl"
llvm="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin"
sysroot="$llvm/../sysroot"
resource_dir="$llvm/../lib/clang/19"
export BINDGEN_EXTRA_CLANG_ARGS="--target=aarch64-linux-android21 --sysroot=$sysroot -resource-dir=$resource_dir"
export BINDGEN_EXTRA_CLANG_ARGS_aarch64_linux_android="$BINDGEN_EXTRA_CLANG_ARGS"
export CFLAGS_aarch64_linux_android='--target=aarch64-linux-android21'
export CXXFLAGS_aarch64_linux_android='--target=aarch64-linux-android21'
unset CC CXX AR RANLIB PKG_CONFIG_PATH PKG_CONFIG_LIBDIR PKG_CONFIG_SYSROOT_DIR OPENSSL_DIR OPENSSL_NO_VENDOR
test "$(git -C "$VCPKG_ROOT" rev-parse HEAD)" = 9e593bb18ea69cc5095e012465dcd675a822ed0d
grep -Eq '^Pkg.Revision[[:space:]]*=[[:space:]]*28.2.13676358$' "$NDK/source.properties"
test "$(cargo ndk --version)" = 'cargo-ndk 3.1.2'
rustc --version
python3 "$SCRIPT_DIR/prepare-candidate-snapshot-20261129.py" verify --evidence "$SOURCE_EVIDENCE"
python3 - "$FLUTTER/bin/cache/flutter.version.json" "$SOURCE/flutter/pubspec.yaml" <<'PY'
import json,pathlib,re,sys
assert json.loads(pathlib.Path(sys.argv[1]).read_text())['frameworkVersion']=='3.24.5'
assert re.search(r'^version:\s*1\.5\.3\+79\s*$',pathlib.Path(sys.argv[2]).read_text(),re.M)
print('FROZEN_ANDROID_VERSION=1.5.3+79')
PY
for lib in aom avcodec avformat avutil cpu_features jpeg ndk_compat opus turbojpeg vpx yuv; do
    file="$VCPKG_INSTALLED_ROOT/arm64-android/lib/lib$lib.a"
    test -s "$file"
    "$llvm/llvm-readelf" -h "$file" | awk '/Machine:/ {n++;if ($0 !~ /AArch64/) bad=1} END{if(!n||bad)exit 1; print "ARCHIVE_MEMBERS="n}'
    sha256sum "$file"
done > "$RUN/verified-archives.txt"
cd "$SOURCE"
sha256sum Cargo.lock flutter/pubspec.lock > "$RUN/locks-before.sha256"
touch build.rs
bash flutter/ndk_arm64.sh > "$RUN/native-build.log" 2>&1
sha256sum -c "$RUN/locks-before.sha256"
mkdir "$RUN/native"
install -m 644 "$CARGO_TARGET_DIR/aarch64-linux-android/release/liblibrustdesk.so" "$RUN/native/liblibrustdesk.so"
install -m 644 "$sysroot/usr/lib/aarch64-linux-android/libc++_shared.so" "$RUN/native/libc++_shared.so"
python3 - "$RUN/native/liblibrustdesk.so" "$RUN/configuration-status.json" <<'PY'
import json,pathlib,sys
b=pathlib.Path(sys.argv[1]).read_bytes()
c=json.loads(pathlib.Path(sys.argv[2]).read_text())
assert c["identity_server"].encode() in b and c["identity_server_key"].encode() in b, "compiled native defaults missing"
assert c["account_server"].encode() in b
print("NATIVE_PUBLIC_DEFAULTS_EMBEDDED")
PY
(cd "$RUN/native" && sha256sum liblibrustdesk.so libc++_shared.so > native-output.sha256)
printf '0\n' > "$RUN/native/exit-code.txt"
python3 "$SCRIPT_DIR/verify-android-native.py" "$RUN/native" > "$RUN/native-inspection.log"
export CONDA_PREFIX="$P" JAVA_HOME="$P" ANDROID_HOME="$SDK" ANDROID_SDK_ROOT="$SDK"
export ANDROID_USER_HOME="$TOOLS/android-user-home" PUB_CACHE="$TOOLS/pub-cache"
export GRADLE_USER_HOME="$TOOLS/gradle-home" CI=true FLUTTER_SUPPRESS_ANALYTICS=true
export BK_ANDROID_PACKAGE_SOURCE="$SOURCE" ORG_GRADLE_PROJECT_bkUnsignedValidation=true
export PATH="$P/bin:$FLUTTER/bin:$CARGO_HOME/bin:$SDK/platform-tools:$SDK/cmdline-tools/latest/bin:$PATH"
test ! -e "$SOURCE/flutter/android/key.properties"
INIT="$GRADLE_USER_HOME/init.d/bk-android-ndk-r28c.gradle"
test -f "$INIT"
cmp "$SCRIPT_DIR/android-package-ndk.init.gradle" "$INIT"
sha256sum "$INIT" >> "$RUN/build-tools.sha256"
JNI="$SOURCE/flutter/android/app/src/main/jniLibs/arm64-v8a"
mkdir -p "$JNI"
install -m 644 "$RUN/native/liblibrustdesk.so" "$JNI/librustdesk.so"
install -m 644 "$RUN/native/libc++_shared.so" "$JNI/libc++_shared.so"
cd "$SOURCE/flutter"
printf 'sdk.dir=%s\nflutter.sdk=%s\n' "$SDK" "$FLUTTER" > android/local.properties
flutter pub get --offline --enforce-lockfile > "$RUN/pub.log" 2>&1
flutter build apk --release --split-per-abi --target-platform android-arm64 --no-pub > "$RUN/package-build.log" 2>&1
cd "$SOURCE"
sha256sum -c "$RUN/locks-before.sha256"
python3 "$SCRIPT_DIR/prepare-candidate-snapshot-20261129.py" verify --evidence "$SOURCE_EVIDENCE" --built
APK="$SOURCE/flutter/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk"
test -s "$APK"
OUT="$RUN/BK-Remote-1.5.3-79-arm64-unsigned-candidate.apk"
install -m 644 "$APK" "$OUT"
sha256sum "$OUT" > "$RUN/package.sha256"
printf '%s\n' "$OUT" > "$RUN/package-path.txt"
python3 "$SCRIPT_DIR/verify-android-package.py" "$OUT" "$SOURCE" --mode unsigned-release > "$RUN/package-inspection.log"
python3 "$SCRIPT_DIR/verify-android-strip-provenance.py" "$RUN/native" "$OUT" > "$RUN/native-strip-provenance.log"
echo 'ANDROID_UNSIGNED_CANDIDATE_BUILD_PASS'
