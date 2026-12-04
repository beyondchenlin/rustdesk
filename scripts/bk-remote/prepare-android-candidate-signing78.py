#!/usr/bin/env python3
"""Freeze public signing inputs after the complete build-78 Android checks pass."""
import argparse, datetime, hashlib, json, pathlib, re, uuid
ROOT = pathlib.Path('/mnt/d/demo2/bk-remote-toolchains')
SCRIPTS = pathlib.Path(__file__).resolve().parent

def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            h.update(block)
    return h.hexdigest()

def require(value, message):
    if not value:
        raise RuntimeError(message)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('android_run', type=pathlib.Path)
    parser.add_argument('source_evidence', type=pathlib.Path)
    parser.add_argument('--expected-tree', required=True)
    args = parser.parse_args()
    run, evidence = args.android_run.resolve(), args.source_evidence.resolve()
    require(run.parent == ROOT/'logs' and re.fullmatch(r'android-candidate-full78-20261201-\d{8}-\d{6}', run.name), 'Unexpected Android build run')
    require(re.fullmatch(r'[0-9a-f]{64}', args.expected_tree), 'Expected shared source digest required')
    require((run/'exit-code.txt').read_text().strip() == '0', 'Complete Android candidate build must pass')
    require(digest(run/'source-manifest.json') == digest(evidence/'source-manifest.json'), 'Build used another source manifest')
    source = json.loads((evidence/'source-manifest.json').read_text())
    require(source['tree_sha256'] == args.expected_tree, 'Android source differs from the shared approved tree')
    apk = pathlib.Path((run/'package-path.txt').read_text().strip())
    require(apk == run/'BK-Remote-1.5.3-78-arm64-unsigned-candidate.apk', 'Unexpected unsigned candidate')
    package_reports = list(run.glob('inspection-*/result.json'))
    strip_reports = list(run.glob('strip-provenance-*/result.json'))
    require(len(package_reports) == 1 and len(strip_reports) == 1, 'Exactly one complete inspection and provenance run required')
    package, strip = package_reports[0], strip_reports[0]
    report = json.loads(package.read_text())
    require(report['validation_checks_passed'] is True and report['sha256'] == digest(apk), 'Package inspection does not match candidate')
    require(report['frozen_source_version'] == '1.5.3+78' and str(report['version_code']) == '2078', 'Unexpected candidate version')
    require(json.loads(strip.read_text())['passed'] is True, 'Native strip provenance failed')
    native = run/'native/native-validation.json'
    require(json.loads(native.read_text())['passed'] is True, 'Native binary inspection failed')
    config = json.loads((run/'configuration-status.json').read_text())
    require(config['kind']=='full-profile-acceptance-candidate' and config['inherited_BK_REMOTE_environment_cleared'] is True and config['verified_production_configuration'] is True and config['verified_identity_and_relay'] is True and config['account_server'] == 'https://remote.dongfengqi.top' and config['account_feature_available'] is True, 'Native-only candidate configuration is not explicit')
    import runpy
    require(config==runpy.run_path(str(SCRIPTS/'bk-public-full77.py'))['configuration'](run/'public-native-record.json'), 'Native public evidence differs')
    fixed = ['exit-code.txt','native/exit-code.txt','native/native-output.sha256','native/native-validation.json','configuration-status.json','public-native-record.json','source-manifest.json','native-build.log','package-build.log','locks-before.sha256','build-tools.sha256']
    receipts = {name:digest(run/name) for name in fixed}
    receipts[str(package.relative_to(run))] = digest(package)
    receipts[str(strip.relative_to(run))] = digest(strip)
    data = {'schema':'bk-full78-sign-input-v1','android_run':str(run),'source_evidence':str(evidence),
            'source_tree_sha256':args.expected_tree,'source_manifest_sha256':digest(run/'source-manifest.json'),
            'unsigned_apk':str(apk),'unsigned_sha256':digest(apk),'verification_report':str(package),
            'verification_report_sha256':digest(package),'native_source_manifest_sha256':digest(run/'source-manifest.json'),
            'native_verification_sha256':digest(native),'strip_report':str(strip),'receipts':receipts,
            'source_verifier_sha256':digest(SCRIPTS/'prepare-candidate-snapshot-20261129.py'),
            'worker_sha256':digest(SCRIPTS/'sign-android-candidate-existing78.py'),
            'configuration_kind':'full-profile-acceptance-candidate','created_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}
    folder = ROOT/'logs'/('android-signing78-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8])
    folder.mkdir()
    manifest = folder/'release-input.json'
    manifest.write_text(json.dumps(data,indent=2)+'\n')
    print(json.dumps({'manifest':str(manifest),'manifest_sha256':digest(manifest),'source_tree_sha256':args.expected_tree,'secret_read':False}))

if __name__ == '__main__':
    main()
