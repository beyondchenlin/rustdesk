import 'bk_remote_device_time.dart';

bool bkDeviceHeartbeatFresh(Map<String, dynamic> device, {
  required bool cached, required DateTime? observedAt, DateTime? now,
}) {
  final current=now ?? DateTime.now();
  final heartbeat=parseBkRemoteAccountTime(device['last_account_heartbeat']);
  if (cached || observedAt==null || heartbeat==null ||
      device['account_heartbeat_state']!='fresh') return false;
  final observationAge=current.difference(observedAt);
  final heartbeatAge=current.difference(heartbeat);
  return !observationAge.isNegative && !heartbeatAge.isNegative &&
      observationAge<const Duration(seconds:180) && heartbeatAge<const Duration(seconds:180);
}

String bkDevicePermission(Map<String, dynamic> device, String field, {
  required bool cached, required DateTime? observedAt, DateTime? now,
}) {
  if (!const ['screen_permission','input_permission','file_permission'].contains(field) ||
      !bkDeviceHeartbeatFresh(device,cached:cached,observedAt:observedAt,now:now)) return 'unknown';
  final value=device[field];
  return value=='granted' || value=='denied' ? value as String : 'unknown';
}
