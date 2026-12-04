import 'dart:math';

import 'package:http/http.dart' as http;

import 'bk_remote_account_client.dart';

String bkRemoteRequestId() => List<int>.generate(16, (_) => Random.secure().nextInt(256))
    .map((value) => value.toRadixString(16).padLeft(2, '0')).join();

class BkRemoteAccountClientV2 extends BkRemoteAccountClient {
  BkRemoteAccountClientV2({
    required String origin,
    required String token,
    required this.accountContext,
    required String Function() currentToken,
    required Future<String> Function() currentOrigin,
    required BkNativeRequest nativeRequest,
    this.onEnrollmentVerified,
    Future<void> Function()? onUnauthorized,
    Future<void> Function()? validateSession,
    http.Client? client,
  }) : super(
          origin: origin, token: token, identity: <String, dynamic>{},
          currentToken: currentToken, currentOrigin: currentOrigin,
          nativeRequest: nativeRequest, onUnauthorized: onUnauthorized, validateSession: validateSession, client: client);

  final Map<String, dynamic> accountContext;
  final Future<void> Function(String domain, String deviceId)? onEnrollmentVerified;
  String _domain = '';
  String get serviceDomain => _domain;

  Future<void> negotiate() async {
    if (_domain.isNotEmpty) return;
    final result = await request('/api/bk/v2/capabilities');
    final domain = result['service_domain_id'];
    if (result['protocol_version'] != 2 ||
        domain is! String || domain.isEmpty || domain.length > 128 ||
        !RegExp(r'^[A-Za-z0-9_-]+$').hasMatch(domain) ||
        result['identity_server'] != accountContext['identity_server'] ||
        result['identity_server_key'] != accountContext['identity_server_key']) {
      throw const BkRemoteAccountError('The trusted service domain does not match this profile');
    }
    await checkSession();
    final accepted = await nativeRequest({
      'op': 'accept_service_domain',
      'audience': origin,
      'service_domain_id': domain,
      'identity_server': result['identity_server'],
      'identity_server_key': result['identity_server_key'],
    });
    await checkSession();
    if (accepted['service_domain_id'] != domain) {
      throw const BkRemoteAccountError('The trusted service domain does not match this profile');
    }
    _domain = domain;
  }

  Map<String, dynamic> _scope() => {
    'protocol_version': 2, 'service_domain_id': _domain,
  };

  @override
  Future<List<Map<String, dynamic>>> devices() async {
    await negotiate();
    const pageSize = 200;
    final found = <String, Map<String, dynamic>>{};
    int? expectedTotal;
    for (var page = 1;; page++) {
      final result = await request('/api/bk/v2/devices?page=$page&pageSize=$pageSize&service_domain_id=${Uri.encodeQueryComponent(_domain)}');
      final data = result['data'];
      final total = result['total'];
      if (result['protocol_version'] != 2 || result['service_domain_id'] != _domain ||
          total is! int || total < 0 || total > 100000 ||
          data is! List || data.length > pageSize ||
          (expectedTotal != null && expectedTotal != total)) {
        throw const BkRemoteAccountError('Invalid account server response');
      }
      expectedTotal = total;
      for (final raw in data) {
        if (raw is! Map<String, dynamic>) {
          throw const BkRemoteAccountError('Invalid account server response');
        }
        final id = raw['id'];
        if (id is! String || id.isEmpty || found.containsKey(id) ||
            raw['native_id'] is! String ||
            raw['enrollment_generation'] is! int ||
            (raw['enrollment_generation'] as int) < 1 ||
            raw['route_version'] is! int || raw['record_version'] is! int ||
            (raw['record_version'] as int) < 1) {
          throw const BkRemoteAccountError('Invalid account server response');
        }
        final info = raw['info'] is Map ? raw['info'] as Map : const {};
        found[id] = {
          'id': id, 'service_domain_id': _domain, 'native_id': raw['native_id'],
          'info': {for (final key in ['device_name', 'os', 'username'])
            if (info[key] is String) key: info[key]},
          for (final key in ['name', 'user_name', 'note', 'device_group_name',
              'state', 'last_account_heartbeat', 'owner_user_id',
              'enrollment_generation', 'authorization_generation', 'route_version', 'record_version'])
            if (raw[key] is String || raw[key] is num) key: raw[key],
          'can_manage': raw['can_manage'] == true,
          'account_heartbeat_state': const ['fresh', 'expired', 'unknown'].contains(raw['account_heartbeat_state'])
              ? raw['account_heartbeat_state'] : 'unknown',
          for (final field in ['screen_permission', 'input_permission', 'file_permission'])
            field: const ['granted', 'denied', 'unknown'].contains(raw[field]) ? raw[field] : 'unknown',
        };
      }
      if (page * pageSize >= total) {
        if (found.length != total) {
          throw const BkRemoteAccountError('Invalid account server response');
        }
        break;
      }
      if (data.length != pageSize) {
        throw const BkRemoteAccountError('Invalid account server response');
      }
    }
    return found.values.toList();
  }

  Future<Map<String, dynamic>> _managedDevice(String id) async {
    final current = await devices();
    for (final device in current) {
      if (device['id'] == id && device['can_manage'] == true) return device;
    }
    throw const BkRemoteAccountError('Device registration or permission is required', 403);
  }

  @override
  Future<void> enroll({String? recoverDeviceId}) => enrollDevice(
      deviceId: recoverDeviceId,
      operation: recoverDeviceId == null ? 'enroll' : 'resume');

  Future<void> enrollDevice({
    String? deviceId,
    String operation = 'enroll',
    String recoveryApprovalId = '',
  }) async {
    await negotiate();
    final current = deviceId == null ? null : await _managedDevice(deviceId);
    final nativeIdentity = await nativeRequest({'op': 'identity'});
    if (nativeIdentity['audience'] != origin ||
        nativeIdentity['id'] is! String || nativeIdentity['uuid'] is! String ||
        nativeIdentity['pk'] is! String) {
      throw const BkRemoteAccountError('The local device identity is invalid');
    }
    identity..clear()..addAll(nativeIdentity);
    final requestId = bkRemoteRequestId();
    final generation = current?['enrollment_generation'] ?? 0;
    final issue = await request('/api/bk/v2/devices/enrollment-tokens', body: {
      ..._scope(), 'id': identity['id'], 'uuid': identity['uuid'], 'pk': identity['pk'],
      'request_id': requestId, 'operation': operation, 'device_id': deviceId ?? '',
      'expected_generation': generation, 'recovery_approval_id': recoveryApprovalId,
    });
    final deploymentToken = issue['deployment_token'];
    final userId = issue['user_id'];
    if (deploymentToken is! String || deploymentToken.isEmpty ||
        userId is! int || userId < 1) {
      throw const BkRemoteAccountError('Invalid account server response');
    }
    final challenge = await request('/api/bk/v2/devices/challenges', body: {
      ..._scope(), 'deployment_token': deploymentToken,
    });
    if (challenge['challenge_id'] is! String || challenge['signing_payload'] is! String) {
      throw const BkRemoteAccountError('Invalid account server response');
    }
    await checkSession();
    final signed = await nativeRequest({
      'op': 'sign_enrollment_v2', 'deployment_token': deploymentToken,
      'service_domain_id': _domain, 'user_id': userId, 'device_id': deviceId ?? '',
      'operation': operation, 'expected_generation': generation,
      'recovery_approval_id': recoveryApprovalId, 'request_id': requestId,
      'challenge_id': challenge['challenge_id'], 'signing_payload': challenge['signing_payload'],
    });
    final signature = signed['signature'];
    if (signature is! String || signature.isEmpty) {
      throw const BkRemoteAccountError('The local device identity is invalid');
    }
    final enrolled = await request('/api/bk/v2/devices/enroll', body: {
      ..._scope(), 'deployment_token': deploymentToken,
      'challenge_id': challenge['challenge_id'], 'signature': signature,
    });
    final device = enrolled['device'];
    final credentials = enrolled['credentials'];
    if (device is! Map<String, dynamic> ||
        (credentials != null && credentials is! Map<String, dynamic>) ||
        device['id'] is! String || (device['id'] as String).isEmpty ||
        device['enrollment_generation'] is! int || (device['enrollment_generation'] as int) < 1 ||
        device['native_id'] != identity['id'] || device['public_key'] != identity['pk'] ||
        device['native_uuid'] != identity['uuid'] || device['state'] != 'active') {
      throw const BkRemoteAccountError('Invalid account server response');
    }
    await checkSession();
    if (credentials != null) {
      await nativeRequest({
        'op': 'install_device_session', 'audience': origin,
        'service_domain_id': _domain, 'device': device, 'credentials': credentials,
      });
      await checkSession();
    }
    // An idempotent enrollment keeps the existing native lease. Never replace it
    // with an empty credential or implicitly issue a new enrollment generation.
    await onEnrollmentVerified?.call(_domain, device['id'] as String);
  }

  Future<Map<String, dynamic>> _writeScope(String id) async {
    final device = await _managedDevice(id);
    return {..._scope(), 'device_id': id,
      'expected_generation': device['enrollment_generation'],
      'expected_record_version': device['record_version'],
      'request_id': bkRemoteRequestId()};
  }

  @override
  Future<void> revoke(String id) async {
    await request('/api/bk/v2/devices/pause', body: await _writeScope(id));
  }

  @override
  Future<void> release(String id) async {
    await request('/api/bk/v2/devices/release', body: await _writeScope(id));
  }

  @override
  Future<void> grant(String id, int userId, {required bool revoke}) async {
    final scope = await _writeScope(id);
    final status = await request('/api/bk/v2/devices/grant-status', body: {
      ..._scope(), 'device_id': id, 'user_id': userId,
    });
    final generation = status['authorization_generation'];
    if (generation is! int || generation < 0) {
      throw const BkRemoteAccountError('Invalid account server response');
    }
    await request('/api/bk/v2/devices/grants', body: {
      ...scope, 'user_id': userId, 'revoke': revoke,
      'expected_authorization_generation': generation,
    });
  }

  Future<void> rename(String id, String name) async {
    await request('/api/bk/v2/devices/rename',
        body: {...await _writeScope(id), 'name': name});
  }

  @override
  Future<void> presence(Map<String, dynamic> information) async {
    throw const BkRemoteAccountError('Background registration is maintained by the native service');
  }
}
