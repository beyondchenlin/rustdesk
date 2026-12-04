import 'bk_remote_account_client.dart';

/// Account cards never fall back to a native ID from a stale or foreign list.
String? bkAccountDeviceBlocker({
  required bool signedIn,
  required bool busy,
  required bool connecting,
  required bool cached,
  required bool sessionMatches,
  required bool active,
  required String deviceId,
  required String localDeviceId,
}) {
  if (!signedIn) return 'Sign in again to manage team devices';
  if (connecting)
    return 'An account connection to this device is already in progress';
  if (busy) return 'Connection in progress. Please wait.';
  if (cached)
    return 'Cached devices. Refresh succeeds before team connections are enabled.';
  if (!sessionMatches) return 'The account or server changed';
  if (deviceId.isEmpty) return 'Device registration or permission is required';
  if (deviceId == localDeviceId) return 'This device';
  if (!active) return 'Account access is paused or requires verification';
  return null;
}

/// The native status registry does not exist until prepare succeeds. Keep
/// status polling outside this flow, after dispatch, and recheck cancellation
/// at every asynchronous boundary. Only the exact native ticket may launch.
Future<bool> runBkAccountConnection({
  required String requestId,
  required Future<void> Function() negotiate,
  required Future<Map<String, dynamic>> Function() prepare,
  required Future<void> Function() verifySession,
  required Future<void> Function(String, String) launch,
  required bool Function() isCurrent,
}) async {
  if (!isCurrent()) return false;
  await negotiate();
  if (!isCurrent()) return false;
  final prepared = await prepare();
  if (!isCurrent()) return false;
  final nativeId = prepared['native_id'];
  final method = prepared['login_method'];
  if (nativeId is! String ||
      nativeId.trim().isEmpty ||
      method != 'bk-account-v1:$requestId' ||
      prepared['request_id'] != requestId) {
    throw const BkRemoteAccountError('Invalid account server response');
  }
  await verifySession();
  if (!isCurrent()) return false;
  await launch(nativeId, method as String);
  return true;
}
