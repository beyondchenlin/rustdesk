#!/usr/bin/env python3
"""Create one recorded source snapshot and byte-verified independent build copies."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def verify(root, manifest):
    for item in manifest['files']:
        path = root / item['path']
        if not path.is_file() or sha(path) != item['snapshot_sha256']:
            raise RuntimeError('Build copy differs from the source snapshot: ' + item['path'])

def wsl(path):
    raw = str(path.resolve()).replace('\\', '/')
    if len(raw) < 3 or raw[1:3] != ':/':
        raise RuntimeError('A Windows drive path is required for the Android build')
    return '/mnt/' + raw[0].lower() + raw[2:]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--run', type=Path, required=True)
    args = parser.parse_args()
    repo, run = args.repo.resolve(), args.run.resolve()
    if run.exists():
        raise RuntimeError('An unused receipt directory is required')
    run.mkdir(parents=True)
    source = run / 'source'
    evidence = run / 'source-evidence'
    freezer = repo / 'scripts/bk-remote/prepare-candidate-snapshot-20261129.py'
    with (run / 'snapshot.log').open('w', encoding='utf-8') as log:
        subprocess.run([sys.executable, str(freezer), 'snapshot', '--repo', str(repo),
                        '--target', str(source), '--evidence', str(evidence)],
                       check=True, stdout=log, stderr=subprocess.STDOUT)
    manifest_path = evidence / 'source-manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    required = ('src/bridge_generated.rs', 'src/bridge_generated.io.rs',
                'flutter/lib/generated_bridge.dart', 'flutter/lib/generated_bridge.freezed.dart',
                'src/bk_account_connection.rs', 'src/bk_device_session.rs', 'src/bk_offline_recovery.rs')
    paths = {item['path'] for item in manifest['files']}
    if not set(required) <= paths:
        raise RuntimeError('Required existing bridge or product source input is missing')
    verify(source, manifest)
    windows_source, android_source = run / 'windows-source', run / 'android-source'
    for build_copy in (windows_source, android_source):
        shutil.copytree(source, build_copy)
        verify(build_copy, manifest)
    android_evidence = run / 'android-evidence'
    android_evidence.mkdir()
    android_manifest = dict(manifest)
    android_manifest['snapshot_root'] = wsl(android_source)
    android_manifest['canonical_manifest_sha256'] = sha(manifest_path)
    android_manifest['canonical_manifest_path'] = wsl(manifest_path)
    (android_evidence / 'source-manifest.json').write_text(
        json.dumps(android_manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (android_evidence / 'snapshot-path.txt').write_bytes((wsl(android_source) + '\n').encode('utf-8'))
    result = {'source_tree_sha256': manifest['tree_sha256'],
              'source_files': len(manifest['files']),
              'canonical_source': str(source), 'canonical_manifest': str(manifest_path),
              'canonical_manifest_sha256': sha(manifest_path),
              'windows_source': str(windows_source), 'android_source': str(android_source),
              'android_evidence': str(android_evidence), 'android_wsl_evidence': wsl(android_evidence),
              'scope': 'One frozen source tree with two separately verified build copies. No build output, credentials or signing material copied.'}
    (run / 'build-copies.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))

if __name__ == '__main__':
    main()
