import 'package:flutter_hbb/common/bk_remote_device_capabilities.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final now=DateTime.utc(2026,11,29,12);
  final device=<String,dynamic>{
    'last_account_heartbeat':now.subtract(const Duration(seconds:20)).millisecondsSinceEpoch ~/ 1000,
    'account_heartbeat_state':'fresh','screen_permission':'granted',
    'input_permission':'denied','file_permission':'unknown'};
  test('fresh native reports preserve each independent system capability',(){
    expect(bkDevicePermission(device,'screen_permission',cached:false,observedAt:now,now:now),'granted');
    expect(bkDevicePermission(device,'input_permission',cached:false,observedAt:now,now:now),'denied');
    expect(bkDevicePermission(device,'file_permission',cached:false,observedAt:now,now:now),'unknown');
  });
  test('cached or old observations never claim current system permission',(){
    expect(bkDevicePermission(device,'screen_permission',cached:true,observedAt:now,now:now),'unknown');
    expect(bkDevicePermission(device,'screen_permission',cached:false,
      observedAt:now.subtract(const Duration(seconds:180)),now:now),'unknown');
    expect(bkDevicePermission(device,'screen_permission',cached:false,
      observedAt:now.add(const Duration(seconds:1)),now:now),'unknown');
  });
  test('unknown expired malformed and future heartbeats remain unknown',(){
    for(final change in <Map<String,dynamic>>[
      {'account_heartbeat_state':'expired'},{'account_heartbeat_state':'unknown'},
      {'last_account_heartbeat':now.add(const Duration(seconds:1)).millisecondsSinceEpoch ~/ 1000},
      {'last_account_heartbeat':now.subtract(const Duration(seconds:180)).millisecondsSinceEpoch ~/ 1000},
      {'last_account_heartbeat':'not a time'},{'screen_permission':'not_applicable'}]){
      expect(bkDevicePermission({...device,...change},'screen_permission',cached:false,observedAt:now,now:now),'unknown');
    }
  });
  test('a fresh revoked target permission is shown as denied instead of native online',(){
    expect(bkDevicePermission({...device,'screen_permission':'denied'},
      'screen_permission',cached:false,observedAt:now,now:now),'denied');
  });
}
