#!/usr/bin/env python3
"""Snapshot authorized repository sources, preserving their exact provenance.

Only tracked files and narrowly allowed non-secret source/document additions
enter the copy. Ignored local configuration, keystores and build output never do.
"""
import argparse
import datetime
import hashlib
import json
import pathlib
import subprocess

TEXT = {'.rs', '.dart', '.kt', '.sh', '.ps1', '.py', '.json', '.md', '.xml', '.gradle',
        '.toml', '.lock', '.rc', '.cmake', '.txt', '.h', '.hpp', '.cpp', '.c', '.yaml',
        '.yml', '.svg', '.bat', '.patch', '.diff', '.properties', '.in'}
EXTRA_PREFIXES = ('src/', 'flutter/lib/', 'flutter/test/', 'flutter/android/app/src/',
                  'flutter/android/tests/', 'flutter/android/app/proguard', 'flutter/windows/',
                  'assets/brand/', 'docs/prd/', 'docs/tech/', 'docs/implementation/',
                  'scripts/bk-remote/', 'tools/')
SECRET_NAMES = {'key.properties', 'local.properties', 'id_ed25519', 'id_ed25519.pub',
                '.env', 'credentials.json', 'google-services.json'}
SECRET_SUFFIXES = {'.keystore', '.jks', '.pfx', '.p12', '.pem', '.sqlite3', '.db'}
PUBLIC_TEST_FIXTURES = {'libs/hbb_common/tests/data/websocket-cert.pem',
                        'libs/hbb_common/tests/data/websocket-key.pem'}


def git(root, *args):
    return subprocess.check_output(['git', '-c', 'core.filemode=false', '-c',
                                   'core.autocrlf=false', '-C', str(root), *args])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_source(path):
    if path.is_symlink():
        raise ValueError('Unexpected source symlink: ' + str(path))
    return path.read_bytes()


def normalized(path, data):
    # Keep original source bytes. Only executable shell inputs need LF when the
    # same frozen tree is consumed by the Android Linux build; both hashes record it.
    return data.replace(b'\r\n', b'\n') if path.suffix.lower() == '.sh' and b'\0' not in data else data


def snapshot(repo, target, evidence):
    if target.exists() or evidence.exists():
        raise ValueError('A snapshot or evidence directory already exists')
    target.mkdir(parents=True)
    evidence.mkdir(parents=True)
    manifest = {'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                'source_root': str(repo), 'snapshot_root': str(target), 'repositories': {},
                'files': [], 'excluded_untracked': [], 'deleted_tracked': []}

    def capture(root, prefix=''):
        manifest['repositories'][prefix or '.'] = {
            'head': git(root, 'rev-parse', 'HEAD').decode().strip(),
            'branch': git(root, 'branch', '--show-current').decode().strip()}
        tracked = git(root, 'ls-files', '--stage', '-z').decode().split('\0')
        entries = {}
        modules = []
        for entry in filter(None, tracked):
            spec, name = entry.split('\t', 1)
            mode, _, stage = spec.split()
            if stage != '0':
                raise ValueError('Unresolved index stage: ' + prefix + name)
            if mode == '160000':
                modules.append(name)
            else:
                entries[name] = (mode, True)
        for name in filter(None, git(root, 'ls-files', '--others', '--exclude-standard', '-z').decode().split('\0')):
            if (prefix + name).startswith(EXTRA_PREFIXES) and pathlib.Path(name).suffix.lower() in TEXT | {'.png', '.ico'}:
                entries[name] = ('100644', False)
            else:
                manifest['excluded_untracked'].append(prefix + name)
        # Existing packaging deliberately ignores these public brand assets.
        # Include only these exact reviewed paths, never an ignored directory.
        if not prefix:
            for name in ('flutter/assets/icon.png', 'assets/brand/BK-Remote-Official-Logo.png',
                         'src/bridge_generated.rs', 'src/bridge_generated.io.rs',
                         'flutter/lib/generated_bridge.dart', 'flutter/lib/generated_bridge.freezed.dart'):
                if name not in entries and (root / name).is_file():
                    entries[name] = ('100644', False)
        for name, (mode, tracked) in sorted(entries.items()):
            relative = prefix + name
            path = root / name
            if pathlib.PurePosixPath(name).is_absolute() or '..' in pathlib.PurePosixPath(name).parts:
                raise ValueError('Invalid source path')
            if path.name.lower() in SECRET_NAMES or path.suffix.lower() in SECRET_SUFFIXES:
                # These are fixed upstream public test fixtures, never runtime
                # signing material. Any local replacement fails the copy.
                if not tracked or relative not in PUBLIC_TEST_FIXTURES or path.read_bytes().replace(b'\r\n', b'\n') != git(root, 'show', 'HEAD:' + name).replace(b'\r\n', b'\n'):
                    raise ValueError('Sensitive material is outside snapshot scope: ' + relative)
            if not path.exists():
                if tracked:
                    manifest['deleted_tracked'].append(relative)
                    continue
                raise ValueError('Source disappeared: ' + relative)
            data = read_source(path)
            output = normalized(path, data)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(output)
            if mode == '100755':
                destination.chmod(0o755)
            manifest['files'].append({'path': relative, 'tracked': tracked,
                                      'source_sha256': digest(data), 'snapshot_sha256': digest(output),
                                      'size': len(output), 'mode': mode})
        for name in modules:
            capture(root / name, prefix + name + '/')

    capture(repo)
    # Capture all files once more before publishing the receipt. Concurrent edits
    # invalidate the attempted copy instead of silently mixing source versions.
    for item in manifest['files']:
        if digest(read_source(repo / item['path'])) != item['source_sha256']:
            raise ValueError('Source changed during snapshot: ' + item['path'])
    manifest['files'].sort(key=lambda item: item['path'])
    manifest['tree_sha256'] = digest(json.dumps([(v['path'], v['snapshot_sha256']) for v in manifest['files']],
                                               separators=(',', ':'), ensure_ascii=False).encode())
    (evidence / 'source-manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    (evidence / 'snapshot-path.txt').write_text(str(target) + '\n', encoding='utf-8')
    print(json.dumps({'source_tree_sha256': manifest['tree_sha256'], 'files': len(manifest['files']),
                      'repositories': manifest['repositories'], 'snapshot': str(target)}, ensure_ascii=False))


def verify(evidence, built=False):
    manifest = json.loads((evidence / 'source-manifest.json').read_text(encoding='utf-8'))
    target = pathlib.Path(manifest['snapshot_root'])
    generated = []
    for item in manifest['files']:
        value = digest(read_source(target / item['path']))
        if value != item['snapshot_sha256']:
            if built and item['path'] == 'src/version.rs':
                generated.append({'path': item['path'], 'before_sha256': item['snapshot_sha256'], 'after_sha256': value})
            else:
                raise ValueError('Frozen source changed: ' + item['path'])
    report = {'verified_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'source_tree_sha256': manifest['tree_sha256'], 'generated_version_metadata': generated,
              'all_other_source_files_unchanged': True}
    if built and not any(item['path'] == 'src/version.rs' for item in manifest['files']) and (target / 'src/version.rs').is_file():
        generated.append({'path': 'src/version.rs', 'before_sha256': None,
                          'after_sha256': digest((target / 'src/version.rs').read_bytes())})
    (evidence / ('source-after-build.json' if built else 'source-before-build.json')).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='action', required=True)
    make = commands.add_parser('snapshot')
    make.add_argument('--repo', type=pathlib.Path, required=True)
    make.add_argument('--target', type=pathlib.Path, required=True)
    make.add_argument('--evidence', type=pathlib.Path, required=True)
    check = commands.add_parser('verify')
    check.add_argument('--evidence', type=pathlib.Path, required=True)
    check.add_argument('--built', action='store_true')
    args = parser.parse_args()
    if args.action == 'snapshot':
        snapshot(args.repo.resolve(), args.target.resolve(), args.evidence.resolve())
    else:
        verify(args.evidence.resolve(), args.built)


if __name__ == '__main__':
    main()
