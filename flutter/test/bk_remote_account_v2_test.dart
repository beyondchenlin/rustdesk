import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:flutter_hbb/common/bk_remote_account_client.dart';
import 'package:flutter_hbb/common/bk_remote_account_v2.dart';

void main() {
  const origin = 'https://accounts.example.test';
  const token = 'test-login-token';
  const domain = 'domain-test';
  const capabilities = {
    'protocol_version': 2, 'service_domain_id': domain,
    'identity_server': 'id.example.test', 'identity_server_key': 'test-public-key',
  };
  Map<String, dynamic> device() => {
    'id': 'stable-device', 'native_id': '111222333', 'name': 'Workstation',
    'enrollment_generation': 3, 'authorization_generation': 5, 'route_version': 9, 'record_version': 11,
    'state': 'active', 'can_manage': true,
    'public_key': 'not-for-display', 'password': 'must-not-cache',
    'info': {'os': 'Windows', 'device_name': 'Workstation', 'password': 'must-not-cache'},
  };
  http.Response reply(Object body, [int status = 200]) => http.Response(jsonEncode(body), status);
  BkRemoteAccountClientV2 create(Future<http.Response> Function(http.Request) handler,
      {BkNativeRequest? native, String Function()? currentToken}) =>
    BkRemoteAccountClientV2(
      origin: origin, token: token, accountContext: capabilities,
      currentToken: currentToken ?? () => token, currentOrigin: () async => origin,
      nativeRequest: native ?? (request) async {
        expect(request['op'], 'accept_service_domain');
        return {'service_domain_id': domain};
      }, client: MockClient(handler));

  test('a controller lists stable devices without receiving identity or native service', () async {
    final paths = <String>[];
    final client = create((request) async {
      paths.add(request.url.path);
      expect(request.headers['X-BK-Protocol-Version'], '2');
      if (request.url.path.endsWith('/capabilities')) return reply(capabilities);
      expect(request.url.queryParameters['service_domain_id'], domain);
      return reply({'protocol_version': 2, 'service_domain_id': domain, 'total': 1, 'data': [device()]});
    });
    final devices = await client.devices();
    expect(devices.single['id'], 'stable-device');
    expect(devices.single['native_id'], '111222333');
    expect(jsonEncode(devices), isNot(contains('must-not-cache')));
    expect(jsonEncode(devices), isNot(contains('not-for-display')));
    expect(paths, ['/api/bk/v2/capabilities', '/api/bk/v2/devices']);
    client.close();
  });

  test('mismatched trusted server and unsupported capability never fall back', () async {
    for (final change in [{'identity_server_key': 'other-key'}, {'protocol_version': 1}]) {
      var calls = 0;
      final client = create((request) async {
        calls++;
        return reply({...capabilities, ...change});
      }, native: (_) async => fail('Untrusted capability must not be pinned'));
      await expectLater(client.devices(), throwsA(isA<BkRemoteAccountError>()));
      expect(calls, 1);
      client.close();
    }
  });

  test('enrollment refuses missing receiving identity before issuing any enrollment token', () async {
    final paths = <String>[];
    final client = create((request) async {
      paths.add(request.url.path);
      return reply(capabilities);
    }, native: (request) async {
      if (request['op'] == 'accept_service_domain') return {'service_domain_id': domain};
      expect(request['op'], 'identity');
      throw const BkRemoteAccountError('The native service identity is unavailable; start the service and try again');
    });
    await expectLater(client.enroll(), throwsA(isA<BkRemoteAccountError>()));
    expect(paths, ['/api/bk/v2/capabilities']);
    client.close();
  });

  test('cross-domain list or repeated stable identity is rejected instead of cached', () async {
    for (final mismatch in [true, false]) {
      final client = create((request) async {
        if (request.url.path.endsWith('/capabilities')) return reply(capabilities);
        return reply({
          'protocol_version': 2, 'service_domain_id': mismatch ? 'other-domain' : domain,
          'total': 2, 'data': [device(), device()],
        });
      });
      await expectLater(client.devices(), throwsA(isA<BkRemoteAccountError>()));
      client.close();
    }
  });

  test('member changes use current enrollment and authorization generations', () async {
    Map<String, dynamic>? submitted;
    final client = create((request) async {
      if (request.url.path.endsWith('/capabilities')) return reply(capabilities);
      if (request.url.path.endsWith('/devices')) {
        return reply({'protocol_version': 2, 'service_domain_id': domain, 'total': 1, 'data': [device()]});
      }
      if (request.url.path.endsWith('/grant-status')) return reply({'authorization_generation': 8});
      expect(request.url.path, '/api/bk/v2/devices/grants');
      submitted = jsonDecode(request.body) as Map<String, dynamic>;
      return reply({});
    });
    await client.grant('stable-device', 12, revoke: true);
    expect(submitted!['expected_generation'], 3);
    expect(submitted!['expected_record_version'], 11);
    expect(submitted!['expected_authorization_generation'], 8);
    expect(submitted!['service_domain_id'], domain);
    expect(submitted!['revoke'], true);
    expect(submitted!['request_id'], matches(RegExp(r'^[a-f0-9]{32}$')));
    client.close();
  });

  test('a login change discards late capabilities before native acceptance', () async {
    var activeToken = token;
    final client = create((request) async {
      activeToken = 'later-login';
      return reply(capabilities);
    }, currentToken: () => activeToken,
       native: (_) async => fail('Late response must not alter current profile'));
    await expectLater(client.devices(), throwsA(isA<BkRemoteAccountError>()));
    client.close();
  });

  test('idempotent enrollment without newly issued credentials preserves the native lease', () async {
    final nativeCalls = <String>[];
    const native = {'audience': origin, 'id': '111222333', 'uuid': 'local-instance', 'pk': 'local-public-key'};
    final client = create((request) async {
      if (request.url.path.endsWith('/capabilities')) return reply(capabilities);
      if (request.url.path.endsWith('/enrollment-tokens')) return reply({'deployment_token': 'test-enrollment-token', 'user_id': 7});
      if (request.url.path.endsWith('/challenges')) return reply({'challenge_id': 'test-challenge', 'signing_payload': 'test-payload'});
      expect(request.url.path, '/api/bk/v2/devices/enroll');
      return reply({'device': {...device(), 'public_key': native['pk'], 'native_uuid': native['uuid']}});
    }, native: (request) async {
      nativeCalls.add(request['op'] as String);
      if (request['op'] == 'accept_service_domain') return {'service_domain_id': domain};
      if (request['op'] == 'identity') return native;
      if (request['op'] == 'sign_enrollment_v2') return {'signature': 'test-proof'};
      fail('An idempotent response must not replace or clear native credentials');
    });
    await client.enroll();
    expect(nativeCalls, ['accept_service_domain', 'identity', 'sign_enrollment_v2']);
    client.close();
  });

  test('active devices can explicitly reauthorize background enrollment using their current generation', () async {
    final nativeCalls = <String>[];
    const native = {'audience': origin, 'id': '111222333', 'uuid': 'local-instance', 'pk': 'local-public-key'};
    final client = create((request) async {
      if (request.url.path.endsWith('/capabilities')) return reply(capabilities);
      if (request.url.path.endsWith('/devices')) return reply({
        'protocol_version': 2, 'service_domain_id': domain, 'total': 1, 'data': [device()]});
      if (request.url.path.endsWith('/enrollment-tokens')) {
        final body = jsonDecode(request.body);
        expect(body['operation'], 'resume');
        expect(body['device_id'], 'stable-device');
        expect(body['expected_generation'], 3);
        expect(body['recovery_approval_id'], '');
        return reply({'deployment_token': 'test-enrollment-token', 'user_id': 7});
      }
      if (request.url.path.endsWith('/challenges')) return reply({'challenge_id': 'test-challenge', 'signing_payload': 'test-payload'});
      return reply({'device': {...device(), 'public_key': native['pk'], 'native_uuid': native['uuid'], 'enrollment_generation': 4},
        'credentials': {'device_id': 'stable-device', 'service_domain_id': domain}});
    }, native: (request) async {
      nativeCalls.add(request['op'] as String);
      if (request['op'] == 'accept_service_domain') return {'service_domain_id': domain};
      if (request['op'] == 'identity') return native;
      if (request['op'] == 'sign_enrollment_v2') {
        expect(request['operation'], 'resume');
        expect(request['expected_generation'], 3);
        return {'signature': 'test-proof'};
      }
      expect(request['op'], 'install_device_session');
      expect((request['device'] as Map)['enrollment_generation'], 4);
      return {'state': 'pending_validation'};
    });
    await client.enroll(recoverDeviceId: 'stable-device');
    expect(nativeCalls.last, 'install_device_session');
    client.close();
  });
}
