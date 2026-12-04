#!/usr/bin/env python3
"""Regression guards only: no real keystore, DPAPI, signer, or product settings."""
import importlib.util,json,os,tempfile,unittest,warnings,zipfile
from pathlib import Path
from unittest.mock import patch
SOURCE=Path(__file__).with_name('sign-upstream-test-apk.py')
if not SOURCE.is_file():SOURCE=Path(__file__).with_name('bk_upstream_baseline_test_signing.py')
spec=importlib.util.spec_from_file_location('upstream_test_signer',SOURCE)
signer=importlib.util.module_from_spec(spec);spec.loader.exec_module(signer)
class GuardTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix='bk-upstream-signing-guards-')
  self.root=Path(self.tmp.name)/'upstream';self.root.mkdir()
 def tearDown(self):self.tmp.cleanup()
 def failure(self,code,fn,*args):
  with self.assertRaises(signer.Failure) as caught:fn(*args)
  self.assertEqual(caught.exception.code,code)
 def test_json_duplicate_security_field_rejected(self):
  p=self.root/'receipt.json';p.write_text('{"version_code":2071,"version_code":2075}')
  self.failure('duplicate_json_field',signer.read,p)
 def test_incomplete_build_rejected_before_tools_or_private_state(self):
  build=self.root/'android-baseline-r1';build.mkdir()
  with patch.object(signer,'ROOT',self.root),patch.object(signer,'no_reparse'),patch.object(signer,'child',side_effect=AssertionError('tool_must_not_run')):
   self.failure('upstream_build_not_complete',signer.candidate,build)
 def fixture(self,mutate=None,exit_code=0):
  build=self.root/'android-baseline-r1';build.mkdir()
  row={'kind':'fixed-upstream-performance-comparison','source_commit':signer.COMMIT,'common_commit':signer.COMMON,'source_tree_sha256':signer.TREE,'source_manifest_sha256':signer.MANIFEST,'source_files':1149,'application_id':signer.PACKAGE,'source_version':'1.5.3+71','version_name':'1.5.3','version_code':2071,'brand':'RustDesk','signing_status':'unsigned_release_comparison','installed':False,'performance_measured':False,'installable_test_signing_pending':True,'product_long_term_key_used':False,'driver_sha256':signer.DRIVER}
  if mutate:row.update(mutate)
  (build/'job.json').write_text(json.dumps({'state':'completed','exit_code':exit_code}))
  (build/'exit-code.txt').write_text('0')
  (build/'output.json').write_text(json.dumps(row))
  return build
 def test_product_or_wrong_upstream_identity_rejected(self):
  for field,value in [('application_id','com.bkremote.client'),('version_code',2075),('source_tree_sha256','0'*64),('product_long_term_key_used',True)]:
   with self.subTest(field=field),tempfile.TemporaryDirectory(dir=self.root) as d:
    temp=Path(d)
    with patch.object(self,'root',temp):
     build=self.fixture({field:value})
     with patch.object(signer,'ROOT',temp),patch.object(signer,'no_reparse'),patch.object(signer,'sha',side_effect=AssertionError('artifact_must_not_be_read')),patch.object(signer,'child',side_effect=AssertionError('tool_must_not_run')):
      self.failure('upstream_receipt_identity_mismatch',signer.candidate,build)
 def test_boolean_exit_code_cannot_count_as_success(self):
  build=self.fixture(exit_code=False)
  with patch.object(signer,'ROOT',self.root),patch.object(signer,'no_reparse'),patch.object(signer,'child',side_effect=AssertionError('tool_must_not_run')):
   self.failure('upstream_build_not_complete',signer.candidate,build)
 def test_unsigned_payload_refuses_signatures_duplicates_and_escape(self):
  cases=[('signed',[('META-INF/OLD.RSA',b'public-test')],'input_has_v1_signing_material'),
         ('duplicate',[('assets/A',b'a'),('assets/A',b'b')],'zip_duplicate_member'),
         ('escape',[('../outside',b'public-test')],'zip_path_invalid')]
  for name,rows,error in cases:
   with self.subTest(name=name):
    p=self.root/(name+'.apk')
    with warnings.catch_warnings(record=True),zipfile.ZipFile(p,'w') as z:
     for n,data in rows:z.writestr(n,data)
    self.failure(error,signer.payload,p,True)
 def test_changed_non_signature_payload_is_detectable(self):
  a=self.root/'unsigned.apk';b=self.root/'signed.apk'
  with zipfile.ZipFile(a,'w') as z:z.writestr('classes.dex',b'first')
  with zipfile.ZipFile(b,'w') as z:
   z.writestr('classes.dex',b'changed');z.writestr('META-INF/TEST.SF',b'public-signature-fixture')
  self.assertNotEqual(signer.payload(a,True),signer.payload(b))
  self.assertNotIn('META-INF/TEST.SF',signer.payload(b))
 def test_foreign_private_directory_read_access_is_rejected(self):
  rules=[{'sid':x,'type':'Allow','rights':2032127,'inherited':False,'inheritance':3,'propagation':0} for x in (signer.EXPECTED_SID,'S-1-5-18')]
  a={'protected':True,'owner':signer.EXPECTED_SID,'rules':rules}
  with patch.object(signer,'ps',return_value=a):self.assertEqual(signer.acl(),a)
  a['rules']=rules+[{'sid':'S-1-5-21-999-1004','type':'Allow','rights':1179817,'inherited':False}]
  with patch.object(signer,'ps',return_value=a):self.failure('private_acl_unexpected_principal',signer.acl)
 def test_unsealed_partial_identity_never_rotates_or_runs_keytool(self):
  for present,error in [('identity-public.json','public_identity_without_private_state'),('pending.p12','unrecoverable_unsealed_private_state')]:
   with self.subTest(present=present),tempfile.TemporaryDirectory(dir=self.root) as d:
    private=Path(d);(private/present).write_bytes(b'public-test-fixture')
    with patch.object(signer,'PRIVATE',private),patch.object(signer,'no_reparse'),patch.object(signer,'private_item'),patch.object(signer,'child',side_effect=AssertionError('keytool_must_not_run')),patch.object(signer,'protected_write',side_effect=AssertionError('no_secret_generation')),patch.object(signer.secrets,'token_urlsafe',side_effect=AssertionError('no_secret_generation')):
     self.failure(error,signer.ensure_identity)
 def test_plan_output_rejects_parent_escape_before_candidate(self):
  outside=self.root.parent/'outside';outside.mkdir()
  target=self.root/'..'/'outside'/'plan.json'
  args=['sign-upstream-test-apk.py','plan','--build-dir',str(self.root/'android-baseline-r1'),'--out',str(target)]
  with patch.object(signer,'ROOT',self.root),patch.object(signer.sys,'argv',args),patch.object(signer,'make_plan',side_effect=AssertionError('escaped_plan_must_not_reach_candidate')):
   self.failure('plan_output_path_invalid',signer.main)
 def test_directory_acl_must_propagate_to_new_secret_files(self):
  rules=[{'sid':x,'type':'Allow','rights':2032127,'inherited':False,'inheritance':0,'propagation':0} for x in (signer.EXPECTED_SID,'S-1-5-18')]
  a={'protected':True,'owner':signer.EXPECTED_SID,'rules':rules}
  with patch.object(signer,'ps',return_value=a):self.failure('private_acl_not_propagated',signer.acl,self.root)
 def test_existing_child_cannot_add_foreign_read_permission(self):
  p=self.root/'identity.dpapi';p.write_bytes(b'public-test')
  rules=[{'sid':x,'type':'Allow','rights':2032127,'inherited':True,'inheritance':0,'propagation':0} for x in (signer.EXPECTED_SID,'S-1-5-18')]
  a={'protected':False,'owner':signer.EXPECTED_SID,'rules':rules}
  with patch.object(signer,'PRIVATE',self.root),patch.object(signer,'ps',return_value=a):
   self.assertEqual(signer.private_item(p),a)
  a['rules']=rules+[{'sid':'S-1-5-21-999-1004','type':'Allow','rights':1179817,'inherited':False,'inheritance':0,'propagation':0}]
  with patch.object(signer,'PRIVATE',self.root),patch.object(signer,'ps',return_value=a):
   self.failure('private_acl_unexpected_principal',signer.private_item,p)
 def test_atomic_new_output_never_overwrites_concurrent_file(self):
  target=self.root/'plan.json';real_fsync=os.fsync
  def inject(fd):
   real_fsync(fd);target.write_bytes(b'concurrent-authorized-writer')
  with patch.object(signer.os,'fsync',side_effect=inject):
   with self.assertRaises(FileExistsError):signer.atomic(target,b'late-writer')
  self.assertEqual(target.read_bytes(),b'concurrent-authorized-writer')
  self.assertEqual([p.name for p in self.root.iterdir()],['plan.json'])
 def test_interrupted_private_work_requires_exact_owned_contents(self):
  for mode in ('owned','missing-marker','foreign-file'):
   with self.subTest(mode=mode),tempfile.TemporaryDirectory(dir=self.root) as d:
    private=Path(d);work=private/('sign-'+'1'*32);work.mkdir()
    (work/'identity.p12').write_bytes(b'public-placeholder-not-a-key')
    if mode!='missing-marker':(work/'owned-operation').write_text('upstream-test-signing-v1')
    if mode=='foreign-file':(work/'unrelated.txt').write_text('must-remain')
    with patch.object(signer,'PRIVATE',private),patch.object(signer,'private_item'),patch.object(signer,'child',side_effect=AssertionError('tool_must_not_run')):
     if mode=='owned':
      self.assertEqual(signer.recover_interrupted_work(),1);self.assertFalse(work.exists())
     else:
      self.failure('private_cleanup_identity_unknown',signer.recover_interrupted_work);self.assertTrue(work.exists())
 def test_certificate_metadata_accepts_actual_windows_crlf_without_relaxing_algorithm(self):
  cert=b'\x30'+b'public-certificate-fixture'*20
  values=['Owner: '+signer.DN.replace(',',', '),'Issuer: '+signer.DN.replace(',',', '),'Signature algorithm name: SHA256withRSA','Subject Public Key Algorithm: 3072-bit RSA key']
  for ending in ('\n','\r\n'):
   with self.subTest(ending=repr(ending)):
    result=type('PublicOutput',(),{'stdout':(ending.join(values)+ending).encode()})()
    with patch.object(signer,'child',return_value=result):
     self.assertEqual(signer.validate_certificate(cert),signer.hashlib.sha256(cert).hexdigest())
    result.stdout=result.stdout.replace(b'SHA256withRSA',b'SHA1withRSA')
    with patch.object(signer,'child',return_value=result):
     self.failure('test_certificate_algorithm_mismatch',signer.validate_certificate,cert)
 def recovery_fixture(self):
  root=self.root;old=root/'android-baseline-r1';old.mkdir();build=root/'android-baseline-r1-verification-v2';build.mkdir()
  archived=build/'original-receipts';archived.mkdir();(old/'source').mkdir()
  def put(p,value):
   p.write_text(json.dumps(value));return signer.sha(p)
  def change(name,value):
   item=patch.object(signer,name,value);item.start();self.addCleanup(item.stop)
  change('ROOT',root);change('wsl_path',lambda p:'/fixture/'+Path(p).relative_to(root).as_posix())
  for name,constant,data in [('build-upstream-android-baseline.py','DRIVER',b'public original driver'),('build-upstream-android-baseline-v2.py','REBUILD_DRIVER',b'public corrected driver'),('finalize-upstream-android-baseline.py','POSTBUILD_VERIFIER',b'public verifier')]:
   (root/name).write_bytes(data);change(constant,signer.sha(root/name))
  (root/'source-manifest.json').write_bytes(b'public source manifest');change('MANIFEST',signer.sha(root/'source-manifest.json'))
  apk=old/'RustDesk-upstream-1.5.3+71-android-arm64-unsigned-baseline.apk'
  with zipfile.ZipFile(apk,'w') as z:z.writestr('classes.dex',b'public unsigned fixture')
  change('ORIGINAL_APK',signer.sha(apk));(build/apk.name).write_bytes(apk.read_bytes())
  original_job={'job_id':signer.ORIGINAL_JOB_ID,'state':'failed','exit_code':1,'driver_sha256':signer.DRIVER}
  put(old/'job.json',original_job);(old/'driver.log').write_text('public build failure');(old/'exit-code.txt').write_text('1\n');put(old/'source-after-build.json',{})
  stages={}
  for name in ('native-build','native-inspection','flutter-pub','package-build'):
   p=old/(name+'-command.json');digest=put(p,{'exit_code':0})
   stages[name]={'path':signer.wsl_path(p),'sha256':digest,'exit_code':0}
  records={name:signer.sha(old/name) for name in signer.ORIGINAL_RECORDS};change('ORIGINAL_RECORDS',records)
  for name in records:(archived/name).write_bytes((old/name).read_bytes())
  for source,target in [('build-upstream-android-baseline.py',archived/'actual-build-driver.py'),('build-upstream-android-baseline-v2.py',build/'reproducible-build-driver.py'),('finalize-upstream-android-baseline.py',build/'verification-driver.py')]:
   target.write_bytes((root/source).read_bytes())
  original_files={p.name:signer.sha(p) for p in old.iterdir() if p.is_file()}
  evidence=put(build/'original-evidence-before.json',original_files);(build/'original-evidence-after.json').write_bytes((build/'original-evidence-before.json').read_bytes())
  put(build/'source-verification.json',{'source_files':1149,'source_tree_sha256':signer.TREE,'runtime_drift':[],'canonical_and_build_sources_unchanged':True})
  put(build/'package-tool-provenance.json',{'public_tool':'fixture'});put(build/'package-content.json',{'fixture':True})
  strip=build/'strip-provenance-unit1';strip.mkdir();strip_digest=put(strip/'result.json',{'passed':True})
  job={'job_id':'11111111-1111-1111-1111-111111111111','state':'completed','exit_code':0,'purpose':'postbuild-verification-only','verification_driver_sha256':signer.POSTBUILD_VERIFIER,'run':signer.wsl_path(build),'original_build_run':signer.wsl_path(old)}
  put(build/'job.json',job);(build/'exit-code.txt').write_text('0\n')
  output={'kind':'fixed-upstream-performance-comparison','source_commit':signer.COMMIT,'common_commit':signer.COMMON,'source_tree_sha256':signer.TREE,'source_manifest_sha256':signer.MANIFEST,'source_files':1149,'application_id':signer.PACKAGE,'source_version':'1.5.3+71','version_name':'1.5.3','version_code':2071,'brand':'RustDesk','signing_status':'unsigned_release_comparison','installed':False,'performance_measured':False,'installable_test_signing_pending':True,'product_long_term_key_used':False,'validation_method':'independent_postbuild_verification','actual_build_driver_sha256':signer.DRIVER,'reproducible_build_driver_sha256':signer.REBUILD_DRIVER,'postbuild_verifier_sha256':signer.POSTBUILD_VERIFIER,'recompiled':False,'original_build_state':'failed','original_build_exit_code':1,'original_build_job_id':signer.ORIGINAL_JOB_ID,'original_build_run':signer.wsl_path(old),'verification_run':signer.wsl_path(build),'verification_job_id':job['job_id'],'source':signer.wsl_path(old/'source'),'sha256':signer.ORIGINAL_APK,'original_failed_records':records,'original_evidence_manifest_sha256':evidence,'successful_build_stage_receipts':stages,'native_strip_receipt':signer.wsl_path(strip/'result.json'),'native_strip_receipt_sha256':strip_digest,'package_tool_sha256':{'public_tool':'fixture'},'artifact':signer.wsl_path(build/apk.name),'bytes':apk.stat().st_size}
  put(build/'output.json',output)
  change('metadata',lambda p:{'application_id':signer.PACKAGE,'version_code':2071,'version_name':'1.5.3','brand':'RustDesk','abi':'arm64-v8a'})
  change('public_tool',lambda *args:None)
  def verify_only(cmd,*args,**kwargs):
   self.assertIn('verify',cmd);self.assertNotIn('-genkeypair',cmd);self.assertNotIn('sign',cmd)
   return type('PublicVerifierOutput',(),{'stdout':b'DOES NOT VERIFY\nNo signatures','stderr':b''})()
  change('child',verify_only)
  return old,build,job,output
 def test_recovery_retains_failed_build_and_reports_verification_not_recompile(self):
  old,build,job,output=self.recovery_fixture()
  result=signer.candidate(build);origin=result['build_provenance']
  self.assertEqual(origin['original_build_state'],'failed');self.assertEqual(origin['original_build_exit_code'],1)
  self.assertFalse(origin['recompiled']);self.assertEqual(origin['validation_method'],'independent_postbuild_verification')
  self.assertEqual(json.loads((old/'job.json').read_text())['exit_code'],1);self.assertFalse((old/'output.json').exists())
 def test_failed_new_verification_never_reaches_unsigned_verifier(self):
  old,build,job,output=self.recovery_fixture()
  job.update(state='failed',exit_code=1);(build/'job.json').write_text(json.dumps(job));(build/'exit-code.txt').write_text('1\n')
  with patch.object(signer,'build_provenance',side_effect=AssertionError('failure_must_stop_before_provenance')),patch.object(signer,'child',side_effect=AssertionError('verifier_must_not_run')):
   self.failure('upstream_build_not_complete',signer.candidate,build)
 def test_recovery_rejects_rewriting_original_failure_to_success(self):
  old,build,job,output=self.recovery_fixture()
  original=json.loads((old/'job.json').read_text());original.update(state='completed',exit_code=0);(old/'job.json').write_text(json.dumps(original))
  with patch.object(signer,'child',side_effect=AssertionError('verifier_must_not_run')):
   self.failure('source_evidence_digest_mismatch',signer.candidate,build)
 def test_recovery_rejects_recompile_claim_or_missing_successful_stage(self):
  old,build,job,output=self.recovery_fixture()
  output['recompiled']=True;(build/'output.json').write_text(json.dumps(output))
  self.failure('postbuild_provenance_mismatch',signer.candidate,build)
  output['recompiled']=False;del output['successful_build_stage_receipts']['package-build'];(build/'output.json').write_text(json.dumps(output))
  self.failure('successful_stage_evidence_incomplete',signer.candidate,build)
 def test_case_distinct_optimized_resources_keep_separate_original_payloads(self):
  p=self.root/'case-distinct.apk';values={'res/GC.xml':b'upper-resource','res/Gc.xml':b'mixed-resource','res/gc.xml':b'lower-resource'}
  with zipfile.ZipFile(p,'w') as z:
   for name,data in values.items():z.writestr(name,data)
  rows=signer.payload(p,True)
  self.assertEqual(set(rows),set(values))
  for name,data in values.items():self.assertEqual(rows[name],{'bytes':len(data),'sha256':signer.hashlib.sha256(data).hexdigest()})
  self.assertEqual(len({r['sha256'] for r in rows.values()}),3)
if __name__=='__main__':unittest.main(verbosity=2)
