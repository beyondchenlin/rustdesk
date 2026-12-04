import 'dart:convert';

import 'bk_remote_account_client.dart';

/// Keeps the exact public challenge text until the native host has checked it.
class BkOfflineRecoveryController {
  BkOfflineRecoveryController(this.request);

  final BkNativeRequest request;
  int _revision = 0;
  String? _challenge;
  Map<String, dynamic>? _preview;

  void cancel() {
    _revision++;
    _challenge = null;
    _preview = null;
  }

  Future<Map<String, dynamic>> inspect(String raw) async {
    cancel();
    final revision = _revision;
    if (raw.isEmpty || utf8.encode(raw).length > 14000) {
      throw const BkRemoteAccountError('Invalid offline recovery challenge');
    }
    final preview = await request({'op': 'inspect_offline_recovery', 'challenge': raw});
    if (revision != _revision) {
      throw const BkRemoteAccountError('The recovery request was canceled');
    }
    if (preview['protocol_version'] != 2 ||
        preview['requires_domain_confirmation'] is! bool ||
        preview['kind'] != 'new_record_after_unverified_restore' ||
        preview['service_domain_id'] is! String ||
        preview['challenge_id'] is! String ||
        preview['owner_user_id'] is! int ||
        preview['expires_at'] is! int) {
      throw const BkRemoteAccountError('Invalid offline recovery challenge');
    }
    _challenge = raw;
    _preview = Map<String, dynamic>.from(preview);
    return Map<String, dynamic>.unmodifiable(preview);
  }

  Future<String> prove({required bool confirmed, bool confirmNewDomain = false}) async {
    final raw = _challenge;
    final preview = _preview;
    final revision = _revision;
    if (!confirmed || raw == null || preview == null ||
        (preview['requires_domain_confirmation'] == true && !confirmNewDomain)) {
      throw const BkRemoteAccountError('Confirm the offline recovery service domain first');
    }
    if (preview['requires_domain_confirmation'] == true) {
      final pinned = await request({'op': 'pin_offline_recovery_domain', 'challenge': raw});
      if (revision != _revision) {
        throw const BkRemoteAccountError('The recovery request was canceled');
      }
      if (pinned['pinned'] != true || pinned['service_domain_id'] != preview['service_domain_id'] ||
          pinned['audience'] != preview['audience'] ||
          pinned['identity_server'] != preview['identity_server'] ||
          pinned['identity_server_key'] != preview['identity_server_key']) {
        throw const BkRemoteAccountError('Offline recovery does not match this device or trusted service');
      }
    }
    final proof = await request({'op': 'sign_offline_recovery', 'challenge': raw});
    if (revision != _revision) {
      throw const BkRemoteAccountError('The recovery request was canceled');
    }
    if (proof['protocol_version'] != 2 ||
        proof['service_domain_id'] != preview['service_domain_id'] ||
        proof['challenge_id'] != preview['challenge_id'] ||
        proof['signature'] is! String || (proof['signature'] as String).isEmpty) {
      throw const BkRemoteAccountError('Invalid offline recovery challenge');
    }
    return jsonEncode({for (final key in ['protocol_version', 'service_domain_id', 'challenge_id', 'signature'])
      key: proof[key]});
  }
}
