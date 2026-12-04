import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_hbb/common/bk_offline_recovery.dart';
import 'package:flutter_hbb/common/bk_remote_account_client.dart';

void main() {
  const raw = '{"protocol_version":2,"signing_payload":"original bytes"}';
  Map<String, dynamic> preview({bool missing = false}) => {
    'protocol_version': 2, 'kind': 'new_record_after_unverified_restore',
    'service_domain_id': 'test-domain', 'challenge_id': 'test-challenge',
    'owner_user_id': 7, 'expires_at': 2000000000,
    'audience': 'https://accounts.invalid', 'identity_server': 'identity.invalid',
    'identity_server_key': 'public-key', 'requires_domain_confirmation': missing,
  };
  Map<String, dynamic> proof() => {
    'protocol_version': 2, 'service_domain_id': 'test-domain',
    'challenge_id': 'test-challenge', 'signature': 'public-proof',
  };

  test('the raw challenge is preserved and no proof is made before explicit confirmation', () async {
    final calls = <String>[];
    final controller = BkOfflineRecoveryController((request) async {
      calls.add(request['op'] as String);
      expect(request['challenge'], raw);
      if (request['op'] == 'inspect_offline_recovery') return preview();
      return proof();
    });
    await controller.inspect(raw);
    await expectLater(controller.prove(confirmed: false), throwsA(isA<BkRemoteAccountError>()));
    expect(calls, ['inspect_offline_recovery']);
    expect(jsonDecode(await controller.prove(confirmed: true)), proof());
    expect(calls, ['inspect_offline_recovery', 'sign_offline_recovery']);
  });

  test('a missing domain is pinned only after separate explicit domain confirmation', () async {
    final calls = <String>[];
    final controller = BkOfflineRecoveryController((request) async {
      calls.add(request['op'] as String);
      if (request['op'] == 'inspect_offline_recovery') return preview(missing: true);
      if (request['op'] == 'pin_offline_recovery_domain') return {...preview(), 'pinned': true};
      return proof();
    });
    await controller.inspect(raw);
    await expectLater(controller.prove(confirmed: true), throwsA(isA<BkRemoteAccountError>()));
    expect(calls, ['inspect_offline_recovery']);
    await controller.prove(confirmed: true, confirmNewDomain: true);
    expect(calls, ['inspect_offline_recovery', 'pin_offline_recovery_domain', 'sign_offline_recovery']);
  });

  test('canceling while pinning prevents a late response from creating a proof', () async {
    final pending = Completer<Map<String, dynamic>>();
    final calls = <String>[];
    final controller = BkOfflineRecoveryController((request) async {
      calls.add(request['op'] as String);
      if (request['op'] == 'inspect_offline_recovery') return preview(missing: true);
      return pending.future;
    });
    await controller.inspect(raw);
    final future = controller.prove(confirmed: true, confirmNewDomain: true);
    controller.cancel();
    pending.complete({...preview(), 'pinned': true});
    await expectLater(future, throwsA(isA<BkRemoteAccountError>()));
    expect(calls, ['inspect_offline_recovery', 'pin_offline_recovery_domain']);
  });

  test('a proof for a different challenge is rejected', () async {
    final controller = BkOfflineRecoveryController((request) async =>
      request['op'] == 'inspect_offline_recovery' ? preview()
      : {...proof(), 'challenge_id': 'another-challenge'});
    await controller.inspect(raw);
    await expectLater(controller.prove(confirmed: true), throwsA(isA<BkRemoteAccountError>()));
  });

  test('an invalid raw challenge never reaches a signing operation', () async {
    final calls = <String>[];
    final controller = BkOfflineRecoveryController((request) async {
      calls.add(request['op'] as String);
      throw const BkRemoteAccountError('Invalid offline recovery challenge');
    });
    const duplicate = '{"protocol_version":2,"protocol_version":1}';
    await expectLater(controller.inspect(duplicate), throwsA(isA<BkRemoteAccountError>()));
    await expectLater(controller.prove(confirmed: true), throwsA(isA<BkRemoteAccountError>()));
    expect(calls, ['inspect_offline_recovery']);
  });
}
