#!/usr/bin/env python3
"""Windows-only, pinned upstream test signing. Plan first; never installs an APK."""
import argparse,base64,contextlib,ctypes,datetime,hashlib,json,os,re,secrets,shutil,struct,subprocess,sys,uuid,zipfile
from pathlib import Path
ROOT=Path(r'D:\demo2\bk-upstream-a0c-20261129-r2')
TOOLS=ROOT/'android-signing-tools'
JAVA=TOOLS/'runtime/jdk-17.0.21.1+2-jre/bin/java.exe'
KEYTOOL=JAVA.with_name('keytool.exe')
SIGNER=Path(r'D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\lib\apksigner.jar')
AAPT='/mnt/d/demo2/bk-remote-android-sdk/build-tools/35.0.0/aapt2'
ALIGN='/mnt/d/demo2/bk-remote-android-sdk/build-tools/35.0.0/zipalign'
COMMIT='a0c0963c483fc8f1aeed4547787d1673adcb583c'
COMMON='450cc1d7b729cfa8d19b5a7527c9cc2fe54cf5eb'
TREE='97ea3ebb4001e91d090ae2f4dd23c72b9b5a5fe7dab8d6a0c9242eda0b73004e'
MANIFEST='9b20e4e13094a11e003622da6e9770898d3126854105871763db24a67ad7cd6c'
DRIVER='017cf285a2fa73e3bbceb3604e2baa401d32e61e95bbfc59769a3599bd31440f'
REBUILD_DRIVER='764bf20b1d6369853b9ea6e626d1d35800b902c24fabb1c977bfc7994106999e'
POSTBUILD_VERIFIER='9c4e5a3c90ddabfdf14a9c8ce5b533fe88bbefe61ac93cf10b5d6b576911bfb6'
ORIGINAL_APK='06e928489534b4ec4e03f4b060ebee295e29800ddd927fd7455785471578fea2'
ORIGINAL_JOB_ID='219d636f-a6c2-480c-a416-d3d3d04d292f'
ORIGINAL_RECORDS={
'job.json':'2b39be8cb82aaae7faf7620026c362aeb0337887c8d498f69eade2ee65a11708',
'driver.log':'1e0dd41898cc74df3ee05d2c6c69a847a47095439faf38116dfc760802c1aad1',
'exit-code.txt':'4355a46b19d348dc2f57c046f8ef63d4538ebb936000f3c9ee954a27460dd865',
'native-build-command.json':'85083c650b0fa758559ee3e95ea007a34216e0cc64c88fc9849c63f1fdef8078',
'package-build-command.json':'ffe6c3192c285d51dd0cb2f2bdad38bfc904b265e3de91a4ca37a1956b825c51',
'source-after-build.json':'ee6465f3d562b3b4559a44828051573c149de67ae289fac7abaf452084f25ba9'}
PACKAGE='com.carriez.flutter_hbb'
ALIAS='upstream-a0c-test-only'
DN='CN=BK Upstream Baseline Test Only,OU=Isolated Performance Test,O=Local Test'
PRODUCT_CERT='b2d06798be164a0bec891e423d5cc6a6e964ddb8f29246bc9fbafb38043c6835'
EXPECTED_TOOLS={
str(JAVA):'5fb34863f076d9478f4b0e0c0501296323d07dca7f3181c579a95fea1f8408e6',
str(KEYTOOL):'272478f5ba7fd3ac272ece6a6140d5ffa1a564e8f057d0cb8a9d207a9467ec59',
str(SIGNER):'00ef9948f843fe395d2440ae3ef41405b8040a6d5d46493bd1902ac0ee6deae7',
r'D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\aapt2':'d1096e11aba9c974644369ee3c50d239acac3f3428ffa928e5b9c14dfb7a57de',
r'D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\zipalign':'a205d94a45c8522ca1b571dcbe190df145c818f0a29dfb366e4dd78eef4f56a7'}
EXPECTED_SID='S-1-5-21-3812332052-992514017-3441907080-1001'
PRIVATE=Path(r'C:\Users\AI\AppData\Local\BKRemoteUpstreamBaselineTestSigning\a0c-20261129')
ENTROPY=b'BK_UPSTREAM_A0C_TEST_SIGNING_20261129_V1'
class Failure(Exception):
 def __init__(self,code):self.code=code;super().__init__(code)
def need(condition,code):
 if not condition:raise Failure(code)
def sha(p):
 h=hashlib.sha256()
 with Path(p).open('rb') as f:
  for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
 return h.hexdigest()
def pairs(rows):
 out={}
 for k,v in rows:
  need(k not in out,'duplicate_json_field');out[k]=v
 return out
def read(p,limit=1024*1024):
 p=Path(p);need(p.stat().st_size<=limit,'json_size_limit')
 return json.loads(p.read_text(encoding='utf-8'),object_pairs_hook=pairs)
def atomic(p,data,replace=False):
 p=Path(p);need(replace or not p.exists(),'refuse_existing_output')
 temp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
 try:
  with temp.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
  if replace:os.replace(temp,p)
  else:os.rename(temp,p)
 finally:
  if temp.exists():temp.unlink()
def write(p,value,replace=False):atomic(p,(json.dumps(value,sort_keys=True,indent=2)+'\n').encode(),replace)
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def child(cmd,input_bytes=None,accepted=(0,),timeout=60):
 env=os.environ.copy()
 for k in ('JAVA_TOOL_OPTIONS','JDK_JAVA_OPTIONS','_JAVA_OPTIONS','CLASSPATH'):env.pop(k,None)
 try:r=subprocess.run([str(x) for x in cmd],input=input_bytes,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=timeout,check=False)
 except (OSError,subprocess.TimeoutExpired):raise Failure('tool_execution_unavailable') from None
 need(r.returncode in accepted,'tool_operation_failed')
 return r
def ps(script):
 r=child([r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe','-NoProfile','-NonInteractive','-Command',script],timeout=30)
 return json.loads(r.stdout.decode('utf-8-sig'))
def no_reparse(p,stop):
 p=Path(p)
 while True:
  if p.exists():need(not (p.stat(follow_symlinks=False).st_file_attributes&1024),'reparse_path_refused')
  if p==stop:break
  need(p!=p.parent,'path_scope_mismatch');p=p.parent
def tools():
 need(os.name=='nt','windows_current_user_required')
 for name,h in EXPECTED_TOOLS.items():need(Path(name).is_file() and sha(name)==h,'tool_digest_mismatch')
 q=ps("[pscustomobject]@{sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;local=[Environment]::GetFolderPath('LocalApplicationData')}|ConvertTo-Json -Compress")
 need(q['sid']==EXPECTED_SID and Path(q['local'])==PRIVATE.parents[1],'wrong_windows_principal')
 return dict(EXPECTED_TOOLS)
def wsl_path(p):
 p=Path(p);need(p.is_absolute() and p.drive.upper()=='D:','public_artifact_path_scope')
 p.relative_to(ROOT);return '/mnt/d/'+p.as_posix()[3:]
def public_tool(program,*args):
 return child([r'C:\Windows\System32\wsl.exe','-d','Ubuntu','--',program,*args],timeout=60)
def signature_member(name):
 return bool(re.fullmatch(r'META-INF/(?:MANIFEST\.MF|[^/]+\.(?:SF|RSA|DSA|EC))',name,re.I))
def payload(p,unsigned=False):
 raw=Path(p).read_bytes();end=raw.rfind(b'PK\x05\x06',max(0,len(raw)-65557))
 need(end>=0 and end+22<=len(raw),'zip_end_missing')
 comment=struct.unpack_from('<H',raw,end+20)[0]
 need(end+22+comment==len(raw),'zip_end_ambiguous')
 central=struct.unpack_from('<I',raw,end+16)[0]
 need(central!=0xffffffff and 0<central<=end,'zip64_or_invalid_central')
 if unsigned:need(raw[max(0,central-16):central]!=b'APK Sig Block 42','input_has_signing_block')
 rows={};all_names=set()
 with zipfile.ZipFile(p) as z:
  need(z.testzip() is None,'zip_crc_failure')
  for i in z.infolist():
   n=i.filename
   need(n and not n.startswith('/') and '\\' not in n and ':' not in n and '..' not in n.split('/'),'zip_path_invalid')
   need(n not in all_names,'zip_duplicate_member');all_names.add(n)
   need(not i.flag_bits&1,'encrypted_zip_member')
   if i.is_dir():continue
   if signature_member(n):
    need(not unsigned,'input_has_v1_signing_material');continue
   rows[n]={'bytes':i.file_size,'sha256':hashlib.sha256(z.read(i)).hexdigest()}
 return rows
def metadata(apk):
 r=public_tool(AAPT,'dump','badging',wsl_path(apk))
 s=r.stdout.decode('utf-8','replace')
 line=next((x for x in s.splitlines() if x.startswith('package: ')),'')
 d=dict(re.findall(r"(\w+)='([^']*)'",line))
 need(d.get('name')==PACKAGE and d.get('versionCode')=='2071' and d.get('versionName')=='1.5.3','apk_identity_mismatch')
 need("application-label:'RustDesk'" in s,"upstream_brand_mismatch")
 need(re.search(r"^native-code:\s*'arm64-v8a'\s*$",s,re.M) is not None,'apk_architecture_mismatch')
 return {'application_id':PACKAGE,'version_code':2071,'version_name':'1.5.3','brand':'RustDesk','abi':'arm64-v8a'}
def checked_digest(path,digest):
 need(isinstance(digest,str) and re.fullmatch('[0-9a-f]{64}',digest) is not None,'source_evidence_digest_invalid')
 no_reparse(path,ROOT)
 need(Path(path).is_file() and sha(path)==digest,'source_evidence_digest_mismatch')
 return digest
def build_provenance(build,job,o):
 old=ROOT/'android-baseline-r1'
 recovery=re.fullmatch(r'android-baseline-r1-verification-v[1-9][0-9]*',build.name) is not None
 if not recovery:
  need(o.get('driver_sha256')==REBUILD_DRIVER and job.get('driver_sha256')==REBUILD_DRIVER and o.get('source')==wsl_path(build/'source'),'complete_build_provenance_mismatch')
  checked_digest(ROOT/'build-upstream-android-baseline-v2.py',REBUILD_DRIVER);checked_digest(build/'build-driver.py',REBUILD_DRIVER)
  return {'validation_method':'complete_rebuild','actual_build_driver_sha256':REBUILD_DRIVER,'reproducible_build_driver_sha256':REBUILD_DRIVER,'original_failure_rewritten':False}
 fixed={'validation_method':'independent_postbuild_verification','actual_build_driver_sha256':DRIVER,'reproducible_build_driver_sha256':REBUILD_DRIVER,'postbuild_verifier_sha256':POSTBUILD_VERIFIER,'recompiled':False,'original_build_state':'failed','original_build_exit_code':1,'original_build_job_id':ORIGINAL_JOB_ID,'original_build_run':wsl_path(old),'verification_run':wsl_path(build),'source':wsl_path(old/'source'),'sha256':ORIGINAL_APK,'original_failed_records':ORIGINAL_RECORDS}
 for k,v in fixed.items():need(type(o.get(k)) is type(v) and o[k]==v,'postbuild_provenance_mismatch')
 need('driver_sha256' not in o,'ambiguous_recovery_driver')
 need(job.get('purpose')=='postbuild-verification-only' and job.get('verification_driver_sha256')==POSTBUILD_VERIFIER and job.get('run')==wsl_path(build) and job.get('original_build_run')==wsl_path(old) and isinstance(o.get('verification_job_id'),str) and o['verification_job_id']==job.get('job_id'),'postbuild_job_mismatch')
 for p,h in ((ROOT/'build-upstream-android-baseline.py',DRIVER),(ROOT/'build-upstream-android-baseline-v2.py',REBUILD_DRIVER),(ROOT/'finalize-upstream-android-baseline.py',POSTBUILD_VERIFIER),(build/'verification-driver.py',POSTBUILD_VERIFIER),(build/'reproducible-build-driver.py',REBUILD_DRIVER),(build/'original-receipts/actual-build-driver.py',DRIVER)):
  checked_digest(p,h)
 for name,h in ORIGINAL_RECORDS.items():
  checked_digest(old/name,h);checked_digest(build/'original-receipts'/name,h)
 original=read(old/'job.json')
 need(original.get('state')=='failed' and type(original.get('exit_code')) is int and original['exit_code']==1 and original.get('job_id')==ORIGINAL_JOB_ID and original.get('driver_sha256')==DRIVER and (old/'exit-code.txt').read_text().strip()=='1' and not (old/'output.json').exists(),'original_failed_build_not_preserved')
 checked_digest(old/'RustDesk-upstream-1.5.3+71-android-arm64-unsigned-baseline.apk',ORIGINAL_APK)
 evidence_hash=o.get('original_evidence_manifest_sha256')
 checked_digest(build/'original-evidence-before.json',evidence_hash);checked_digest(build/'original-evidence-after.json',evidence_hash)
 original_files=read(build/'original-evidence-before.json')
 need(isinstance(original_files,dict) and all(original_files.get(k)==v for k,v in ORIGINAL_RECORDS.items()),'original_evidence_manifest_incomplete')
 for relative,h in original_files.items():
  path=Path(relative)
  need(isinstance(relative,str) and not path.is_absolute() and not path.drive and '..' not in path.parts and ':' not in relative and '\\' not in relative,'original_evidence_path_invalid')
  checked_digest(old/path,h)
 stages=o.get('successful_build_stage_receipts')
 expected_stages={'native-build','native-inspection','flutter-pub','package-build'}
 need(isinstance(stages,dict) and set(stages)==expected_stages,'successful_stage_evidence_incomplete')
 stage_hashes={}
 for name in sorted(expected_stages):
  row=stages[name];p=old/(name+'-command.json')
  need(isinstance(row,dict) and row.get('path')==wsl_path(p) and type(row.get('exit_code')) is int and row['exit_code']==0,'successful_stage_evidence_mismatch')
  stage_hashes[name]=checked_digest(p,row.get('sha256'))
  receipt=read(p);need(type(receipt.get('exit_code')) is int and receipt['exit_code']==0,'actual_build_stage_failed')
 source=read(build/'source-verification.json')
 need(source.get('source_files')==1149 and source.get('source_tree_sha256')==TREE and source.get('runtime_drift')==[] and source.get('canonical_and_build_sources_unchanged') is True,'postbuild_source_not_verified')
 prefix=wsl_path(build)+'/'
 strip=o.get('native_strip_receipt')
 need(isinstance(strip,str) and strip.startswith(prefix) and re.fullmatch(r'strip-provenance-[0-9A-Za-z_-]+/result\.json',strip[len(prefix):]) is not None,'native_strip_evidence_path_invalid')
 strip_file=build/strip[len(prefix):]
 checked_digest(strip_file,o.get('native_strip_receipt_sha256'));need(read(strip_file).get('passed') is True,'native_strip_evidence_failed')
 need(read(build/'package-tool-provenance.json')==o.get('package_tool_sha256'),'postbuild_tool_evidence_mismatch')
 return {'validation_method':'independent_postbuild_verification','actual_build_driver_sha256':DRIVER,'reproducible_build_driver_sha256':REBUILD_DRIVER,'postbuild_verifier_sha256':POSTBUILD_VERIFIER,'verification_job_id':o['verification_job_id'],'original_build_job_id':ORIGINAL_JOB_ID,'original_build_state':'failed','original_build_exit_code':1,'recompiled':False,'original_failure_rewritten':False,'original_failed_records':dict(ORIGINAL_RECORDS),'original_evidence_manifest_sha256':evidence_hash,'successful_build_stage_receipt_sha256':stage_hashes,'source_verification_sha256':sha(build/'source-verification.json'),'native_strip_receipt_sha256':o['native_strip_receipt_sha256'],'package_tool_provenance_sha256':sha(build/'package-tool-provenance.json'),'package_content_sha256':sha(build/'package-content.json')}
def candidate(build):
 build=Path(build)
 need(build.parent==ROOT and re.fullmatch(r'android-baseline-(?:r[1-9][0-9]*|r1-verification-v[1-9][0-9]*)',build.name) is not None,'build_path_scope')
 no_reparse(build,ROOT)
 need((build/'job.json').is_file() and (build/'output.json').is_file() and (build/'exit-code.txt').is_file(),'upstream_build_not_complete')
 job=read(build/'job.json');o=read(build/'output.json')
 need(job.get('state')=='completed' and type(job.get('exit_code')) is int and job['exit_code']==0 and (build/'exit-code.txt').read_text().strip()=='0','upstream_build_not_complete')
 fixed={'kind':'fixed-upstream-performance-comparison','source_commit':COMMIT,'common_commit':COMMON,'source_tree_sha256':TREE,'source_manifest_sha256':MANIFEST,'source_files':1149,'application_id':PACKAGE,'source_version':'1.5.3+71','version_name':'1.5.3','version_code':2071,'brand':'RustDesk','signing_status':'unsigned_release_comparison','installed':False,'performance_measured':False,'installable_test_signing_pending':True,'product_long_term_key_used':False}
 for k,v in fixed.items():need(type(o.get(k)) is type(v) and o[k]==v,'upstream_receipt_identity_mismatch')
 provenance=build_provenance(build,job,o)
 need(sha(ROOT/'source-manifest.json')==MANIFEST,'source_manifest_changed')
 apk=build/'RustDesk-upstream-1.5.3+71-android-arm64-unsigned-baseline.apk'
 no_reparse(apk,ROOT)
 need(o['artifact']==wsl_path(apk) and type(o['bytes']) is int and 0<o['bytes']<256*1024*1024 and apk.stat().st_size==o['bytes'] and re.fullmatch('[0-9a-f]{64}',o['sha256']) is not None and sha(apk)==o['sha256'],'unsigned_artifact_mismatch')
 rows=payload(apk,True);meta=metadata(apk)
 r=child([JAVA,'-jar',SIGNER,'verify','--verbose','--print-certs',apk],accepted=(1,))
 text=(r.stdout+r.stderr).decode('utf-8','replace')
 need('DOES NOT VERIFY' in text and ('Missing META-INF/MANIFEST.MF' in text or 'No signatures' in text),'unexpected_unsigned_verifier_error')
 public_tool(ALIGN,'-c','-P','16','-v','4',wsl_path(apk))
 return {'build_dir':str(build),'artifact':str(apk),'artifact_sha256':o['sha256'],'artifact_bytes':o['bytes'],'receipt_sha256':sha(build/'output.json'),'job_sha256':sha(build/'job.json'),'source_commit':COMMIT,'source_tree_sha256':TREE,'source_manifest_sha256':MANIFEST,'build_provenance':provenance,'metadata':meta,'payload':rows}
def acl(path=PRIVATE,protected=True):
 path=Path(path);directory=path.is_dir();literal=str(path).replace("'","''")
 api='Directory' if directory else 'File'
 script="$ErrorActionPreference='Stop';$a=[IO."+api+"]::GetAccessControl('"+literal+"');$owner=$a.GetOwner([Security.Principal.SecurityIdentifier]).Value;$r=@($a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])|ForEach-Object{[pscustomobject]@{sid=$_.IdentityReference.Value;type=[string]$_.AccessControlType;rights=[int64]$_.FileSystemRights;inherited=$_.IsInherited;inheritance=[int]$_.InheritanceFlags;propagation=[int]$_.PropagationFlags}});[pscustomobject]@{protected=$a.AreAccessRulesProtected;owner=$owner;rules=$r}|ConvertTo-Json -Depth 5 -Compress"
 a=ps(script)
 need((not protected or a['protected'] is True) and a['owner']==EXPECTED_SID,'private_acl_not_protected')
 need({x['sid'] for x in a['rules']}=={EXPECTED_SID,'S-1-5-18'} and all(x['type']=='Allow' and (not protected or not x['inherited']) and x['rights']&2032127==2032127 for x in a['rules']),'private_acl_unexpected_principal')
 if directory:need(all(x['inheritance']==3 and x['propagation']==0 for x in a['rules']),'private_acl_not_propagated')
 return a
def private_item(path):
 path=Path(path);no_reparse(path,PRIVATE);need(path.exists(),'private_item_missing')
 return acl(path,False)
def remove_owned_work(work):
 need(work.parent==PRIVATE and re.fullmatch(r'sign-[0-9a-f]{32}',work.name) is not None,'private_cleanup_scope_unknown')
 private_item(work);need(work.is_dir(),'private_cleanup_identity_unknown')
 members=list(work.iterdir());names={p.name for p in members}
 need('owned-operation' in names and names<={'owned-operation','identity.p12'},'private_cleanup_identity_unknown')
 for p in members:
  private_item(p);need(p.is_file(),'private_cleanup_identity_unknown')
 marker=work/'owned-operation'
 need(marker.stat().st_size==len(b'upstream-test-signing-v1') and marker.read_bytes()==b'upstream-test-signing-v1','private_cleanup_identity_unknown')
 shutil.rmtree(work)
 need(not work.exists(),'private_cleanup_failed')
def recover_interrupted_work():
 removed=0
 for p in PRIVATE.iterdir():
  if p.name.startswith('sign-'):remove_owned_work(p);removed+=1
 return removed
def private_dir(create=False):
 no_reparse(PRIVATE,Path(r'C:\Users\AI\AppData\Local'))
 if not PRIVATE.exists():
  need(create,'private_identity_not_prepared')
  PRIVATE.mkdir(parents=True,exist_ok=False)
  child([r'C:\Windows\System32\icacls.exe',PRIVATE,'/inheritance:r','/grant:r','*'+EXPECTED_SID+':(OI)(CI)F','*S-1-5-18:(OI)(CI)F'])
 return acl()
class Blob(ctypes.Structure):
 _fields_=[('length',ctypes.c_ulong),('data',ctypes.POINTER(ctypes.c_ubyte))]
def dpapi(data,protect):
 buf=ctypes.create_string_buffer(data);ent=ctypes.create_string_buffer(ENTROPY)
 source=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)));entropy=Blob(len(ENTROPY),ctypes.cast(ent,ctypes.POINTER(ctypes.c_ubyte)));out=Blob()
 crypt=ctypes.WinDLL('crypt32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
 if protect:
  fn=crypt.CryptProtectData;fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_wchar_p,ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ulong,ctypes.POINTER(Blob)]
 else:
  fn=crypt.CryptUnprotectData;fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ulong,ctypes.POINTER(Blob)]
 fn.restype=ctypes.c_int
 need(bool(fn(ctypes.byref(source),None,ctypes.byref(entropy),None,None,1,ctypes.byref(out))),'current_user_protection_failed')
 kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
 try:return ctypes.string_at(out.data,out.length)
 finally:kernel.LocalFree(out.data)
def protected_write(path,value):
 atomic(path,dpapi(json.dumps(value,separators=(',',':')).encode(),True))
def protected_read(path):
 private_item(path)
 need(path.stat().st_size<128*1024,'protected_identity_size')
 return json.loads(dpapi(path.read_bytes(),False).decode(),object_pairs_hook=pairs)
@contextlib.contextmanager
def locked_identity():
 import msvcrt
 private_dir(True)
 no_reparse(PRIVATE/'identity.lock',PRIVATE)
 with (PRIVATE/'identity.lock').open('a+b') as f:
  if f.tell()==0:f.write(b'0');f.flush()
  private_item(PRIVATE/'identity.lock');f.seek(0)
  try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
  except OSError:raise Failure('identity_operation_already_running') from None
  try:yield
  finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
def identity_public():
 p=PRIVATE/'identity-public.json'
 if not p.exists():return None
 private_dir(False);private_item(p);return read(p)
def validate_certificate(cert):
 need(256<len(cert)<16384 and cert.startswith(b'\x30'),'test_certificate_export_invalid')
 fingerprint=hashlib.sha256(cert).hexdigest()
 need(fingerprint!=PRODUCT_CERT,'product_certificate_forbidden')
 r=child([KEYTOOL,'-J-Duser.language=en','-printcert'],cert)
 text=r.stdout.decode('utf-8','replace')
 fields={k:v.strip() for k,v in re.findall(r'^(Owner|Issuer|Signature algorithm name|Subject Public Key Algorithm):\s*(.+)$',text,re.M)}
 normalized=lambda s:re.sub(r',\s*',',',s)
 need(normalized(fields.get('Owner',''))==DN and normalized(fields.get('Issuer',''))==DN,'test_certificate_subject_mismatch')
 need(fields.get('Signature algorithm name')=='SHA256withRSA' and fields.get('Subject Public Key Algorithm')=='3072-bit RSA key','test_certificate_algorithm_mismatch')
 return fingerprint

def ensure_identity():
 for name in ('identity.dpapi','pending.dpapi','pending.p12','identity-public.json'):
  no_reparse(PRIVATE/name,PRIVATE)
  if (PRIVATE/name).exists():private_item(PRIVATE/name)
 final=PRIVATE/'identity.dpapi';pending=PRIVATE/'pending.dpapi';key=PRIVATE/'pending.p12';public=PRIVATE/'identity-public.json'
 if final.exists():
  obj=protected_read(final)
  need(obj.get('kind')=='upstream-test-identity-v1' and obj.get('sid')==EXPECTED_SID and obj.get('alias')==ALIAS,'private_identity_scope_mismatch')
 else:
  need(not public.exists(),'public_identity_without_private_state')
  if pending.exists():p=protected_read(pending);need(p.get('kind')=='upstream-test-pending-v1' and p.get('sid')==EXPECTED_SID,'pending_identity_scope')
  else:
   need(not key.exists(),'unrecoverable_unsealed_private_state')
   p={'kind':'upstream-test-pending-v1','sid':EXPECTED_SID,'password':secrets.token_urlsafe(48)}
   protected_write(pending,p)
  password=p['password'];need(isinstance(password,str) and re.fullmatch('[A-Za-z0-9_-]{64}',password) is not None,'protected_password_invalid')
  if not key.exists():
   child([KEYTOOL,'-J-Duser.language=en','-genkeypair','-alias',ALIAS,'-keyalg','RSA','-keysize','3072','-sigalg','SHA256withRSA','-validity','365','-dname',DN,'-storetype','PKCS12','-keystore',key],(password+'\n'+password+'\n\n').encode())
  private_item(key)
  cert=child([KEYTOOL,'-J-Duser.language=en','-exportcert','-alias',ALIAS,'-storetype','PKCS12','-keystore',key],(password+'\n').encode()).stdout
  validate_certificate(cert)
  obj={'kind':'upstream-test-identity-v1','sid':EXPECTED_SID,'alias':ALIAS,'password':password,'keystore':base64.b64encode(key.read_bytes()).decode(),'certificate_der':base64.b64encode(cert).decode(),'created_at':now()}
  protected_write(final,obj)
  need(protected_read(final)==obj,'sealed_identity_readback_failed')
 cert=base64.b64decode(obj['certificate_der'],validate=True);fingerprint=validate_certificate(cert)
 meta={'schema_version':1,'purpose':'fixed_upstream_performance_test_only','source_commit':COMMIT,'application_id':PACKAGE,'version_code':2071,'alias':ALIAS,'subject':DN,'certificate_sha256':fingerprint,'created_at':obj['created_at'],'official_upgrade_identity':False,'product_long_term_key_used':False}
 if public.exists():need(read(public)==meta,'identity_public_private_mismatch')
 else:write(public,meta)
 for path in (key,pending):
  if path.exists():path.unlink()
 return obj,meta
def make_plan(build):
 tool_hashes=tools();c=candidate(build)
 pub=identity_public() if PRIVATE.exists() else None
 return {'schema_version':1,'kind':'review_required_upstream_test_signing_plan','created_at':now(),'signer_script_sha256':sha(__file__),'tools':tool_hashes,'candidate':c,'current_user_sid':EXPECTED_SID,'private_directory':str(PRIVATE),'existing_test_certificate':pub['certificate_sha256'] if pub else None,'create_independent_test_identity':pub is None,'product_long_term_key_used':False,'install_requested':False,'scope':'Test certificate only; cannot replace an official-signed upstream installation.'}
def execute(plan_path,expected_plan_hash):
 plan_path=Path(plan_path);need(plan_path.is_absolute() and '..' not in plan_path.parts and plan_path.is_relative_to(ROOT),'plan_input_path_invalid');no_reparse(plan_path,ROOT)
 need(re.fullmatch('[0-9a-f]{64}',expected_plan_hash) is not None and sha(plan_path)==expected_plan_hash,'reviewed_plan_digest_mismatch')
 plan=read(plan_path,8*1024*1024);need(plan.get('kind')=='review_required_upstream_test_signing_plan' and plan.get('signer_script_sha256')==sha(__file__),'reviewed_script_changed')
 need(plan['tools']==tools() and plan['current_user_sid']==EXPECTED_SID and plan['private_directory']==str(PRIVATE) and plan['product_long_term_key_used'] is False and plan['install_requested'] is False,'reviewed_plan_scope_mismatch')
 current=candidate(plan['candidate']['build_dir']);need(current==plan['candidate'],'reviewed_unsigned_candidate_changed')
 with locked_identity():
  recovered=recover_interrupted_work()
  existing=identity_public()
  need((existing['certificate_sha256'] if existing else None)==plan['existing_test_certificate'],'identity_changed_since_review')
  identity,public=ensure_identity()
  work=PRIVATE/('sign-'+uuid.uuid4().hex);work.mkdir();private_item(work)
  marker=work/'owned-operation';marker.write_text('upstream-test-signing-v1')
  output=ROOT/('android-test-signed-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]);output.mkdir()
  signed=output/'RustDesk-upstream-1.5.3+71-android-arm64-test-signed.apk'
  try:
   key=work/'identity.p12';atomic(key,base64.b64decode(identity['keystore'],validate=True));private_item(key)
   password=identity['password'];need(re.fullmatch('[A-Za-z0-9_-]{64}',password) is not None,'sealed_password_invalid')
   exported=child([KEYTOOL,'-J-Duser.language=en','-exportcert','-alias',ALIAS,'-storetype','PKCS12','-keystore',key],(password+'\n').encode()).stdout
   need(hashlib.sha256(exported).hexdigest()==public['certificate_sha256'],'keystore_certificate_mismatch')
   child([JAVA,'-jar',SIGNER,'sign','--ks',key,'--ks-key-alias',ALIAS,'--ks-pass','stdin','--key-pass','stdin','--v1-signing-enabled','true','--v2-signing-enabled','true','--v3-signing-enabled','true','--v4-signing-enabled','false','--out',signed,current['artifact']],(password+'\n'+password+'\n').encode(),timeout=120)
   verified=child([JAVA,'-jar',SIGNER,'verify','--verbose','--print-certs',signed],timeout=90)
   text=verified.stdout.decode('utf-8','replace')
   for v in (1,2,3):need(re.search(r'Verified using v'+str(v)+r' scheme[^\n]*:\s*true',text) is not None,'signature_scheme_missing')
   certs=re.findall(r'Signer #\d+ certificate SHA-256 digest:\s*([0-9A-Fa-f:]+)',text)
   need(len(certs)==1 and certs[0].replace(':','').lower()==public['certificate_sha256'],'signed_certificate_mismatch')
   need(payload(signed)==current['payload'],'non_signature_payload_changed')
   need(metadata(signed)==current['metadata'],'signed_apk_metadata_changed')
   public_tool(ALIGN,'-c','-P','16','-v','4',wsl_path(signed))
   need(candidate(current['build_dir'])==current,'unsigned_source_changed_during_signing')
   need(sha(__file__)==plan['signer_script_sha256'] and tools()==plan['tools'],'reviewed_signing_inputs_changed')
   result={'schema_version':1,'completed_at':now(),'kind':'fixed_upstream_independent_test_signed_comparison','source_commit':COMMIT,'source_tree_sha256':TREE,'source_manifest_sha256':MANIFEST,'build_provenance':current['build_provenance'],'unsigned_artifact':current['artifact'],'unsigned_sha256':current['artifact_sha256'],'artifact':str(signed),'sha256':sha(signed),'bytes':signed.stat().st_size,'metadata':current['metadata'],'certificate':public,'signing_schemes':{'v1':True,'v2':True,'v3':True,'v4':False},'non_signature_payload_files':len(current['payload']),'all_non_signature_payloads_unchanged':True,'alignment_16k_verified':True,'reviewed_plan_sha256':expected_plan_hash,'signer_script_sha256':plan['signer_script_sha256'],'installed':False,'performance_measured':False,'product_long_term_key_used':False,'cannot_upgrade_official_signed_app':True}
  finally:
   remove_owned_work(work)
  result['interrupted_private_work_directories_removed']=recovered
  result['private_temporary_material_removed']=not any(p.name.startswith('sign-') for p in PRIVATE.iterdir())
  need(result['private_temporary_material_removed'],'private_cleanup_failed')
  write(output/'non-signature-payloads.json',current['payload'])
  atomic(output/'test-certificate.der',exported)
  write(output/'signature-result.json',result)
  print(json.dumps({'phase':'test_signed_candidate_verified','result':str(output/'signature-result.json'),'sha256':result['sha256'],'certificate_sha256':public['certificate_sha256'],'installed':False}))
def main():
 p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
 a=sub.add_parser('plan');a.add_argument('--build-dir',required=True);a.add_argument('--out',required=True)
 a=sub.add_parser('execute');a.add_argument('--plan',required=True);a.add_argument('--reviewed-plan-sha256',required=True)
 args=p.parse_args()
 if args.action=='plan':
  out=Path(args.out);need(out.is_absolute() and '..' not in out.parts and out.is_relative_to(ROOT) and out!=ROOT and out.parent.is_dir() and not out.exists(),'plan_output_path_invalid')
  no_reparse(out,ROOT)
  v=make_plan(args.build_dir);write(out,v);print(json.dumps({'phase':'review_required','plan':str(out),'sha256':sha(out),'keys_created':False,'apk_signed':False}));return
 execute(args.plan,args.reviewed_plan_sha256)
if __name__=='__main__':
 try:main()
 except Failure as e:print(json.dumps({'phase':'blocked','error_code':e.code,'no_install_performed':True}));sys.exit(2)
 except Exception as e:print(json.dumps({'phase':'failed','error_type':type(e).__name__,'no_install_performed':True}));sys.exit(1)
