import 'dart:convert';

import '../common.dart';
import '../common/bk_remote_account_client.dart';
import '../common/bk_remote_account_v2.dart';
import '../common/bk_remote_native_http_client.dart';
import 'platform_model.dart';

Future<Map<String, dynamic>> bkRemoteNative(Map<String, dynamic> request) =>
    _bkRemoteBridge('bk-remote-native:', request);

Future<Map<String, dynamic>> _bkRemoteBridge(
    String prefix, Map<String, dynamic> request) async {
  final raw = await bind.mainGetCommon(key: '$prefix${jsonEncode(request)}');
  try {
    final response = jsonDecode(raw);
    if (response is Map<String, dynamic> &&
        response['ok'] == true &&
        response['data'] is Map<String, dynamic>) {
      return response['data'];
    }
    final message = response is Map<String, dynamic> ? response['error'] : null;
    throw BkRemoteAccountError(
        message is String ? message : 'The local device identity is invalid');
  } on BkRemoteAccountError {
    rethrow;
  } catch (_) {
    throw const BkRemoteAccountError('The local device identity is invalid');
  }
}

Future<BkRemoteAccountClientV2> openBkRemoteAccount() async {
  final token = bind.mainGetLocalOption(key: 'access_token');
  final accountContext = await bkRemoteNative({'op': 'account_context'});
  if (token != bind.mainGetLocalOption(key: 'access_token')) {
    throw const BkRemoteAccountError('The account or server changed');
  }
  if (token.isEmpty) {
    throw const BkRemoteAccountError(
        'Sign in again to manage team devices', 401);
  }
  final origin = accountContext['audience'];
  if (origin is! String || origin.isEmpty) {
    throw const BkRemoteAccountError('Configure the account server first');
  }
  return BkRemoteAccountClientV2(
    origin: origin,
    token: token,
    accountContext: accountContext,
    currentToken: () => bind.mainGetLocalOption(key: 'access_token'),
    currentOrigin: () => bind.mainGetApiServer(),
    nativeRequest: bkRemoteNative,
    validateSession: () async {
      final auth = await bkAccountAuth({'op': 'context'});
      if (auth['generation'] != accountContext['session_generation'] ||
          auth['audience'] != origin || auth['session_bound'] != true) {
        throw const BkRemoteAccountError('The account or server changed');
      }
    },
    onEnrollmentVerified: (domain, deviceId) async {
      // Capture the opening session; a late response must not write a later user's display data.
      await bkRemoteNative({'op': 'remember_local_device', 'device_id': deviceId,
        'scope': {'token': token, 'audience': origin, 'service_domain_id': domain,
          'user_id': accountContext['account_user_id'], 'generation': accountContext['session_generation']}});
    },
    client: BkRemoteNativeHttpClient(
      origin: origin,
      token: token,
      invoke: (request) => _bkRemoteBridge('bk-remote-account-http:', request),
    ),
    onUnauthorized: () => gFFI.userModel.invalidateSession(token, origin,
        generation: accountContext['session_generation'] as int?),
  );
}

Future<void> saveBkDeviceCache(BkRemoteAccountClientV2 account,
    List<Map<String, dynamic>> devices, DateTime syncedAt) async {
  final request = {'op': 'store_device_cache',
    'scope': {'token': account.token, 'audience': account.origin,
      'service_domain_id': account.serviceDomain,
      'user_id': account.accountContext['account_user_id'],
      'generation': account.accountContext['session_generation']},
    'cache': {'synced_at': syncedAt.toUtc().toIso8601String(), 'devices': devices}};
  // Large lists stay online-only rather than overflowing the bounded native bridge.
  if (devices.length > 200 || utf8.encode(jsonEncode(request)).length > 14000) return;
  await bkRemoteNative(request);
}

String bkRemoteCacheKey(String origin, String domain, int userId) =>
    'bk-remote-device-cache-v2:${base64UrlEncode(utf8.encode('$origin\u0000$domain\u0000$userId'))}';

Future<Map<String, dynamic>> bkAccountHttp(Map<String, dynamic> request) =>
    _bkRemoteBridge('bk-remote-account-http:', request);

Future<Map<String, dynamic>> bkAccountAuth(Map<String, dynamic> request) =>
    _bkRemoteBridge('bk-account-auth:', request);

Future<Map<String, dynamic>> bkAccountConnection(Map<String, dynamic> request) =>
    _bkRemoteBridge('bk-account-connection:', request);
