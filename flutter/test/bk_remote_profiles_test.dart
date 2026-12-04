import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_hbb/common/bk_remote_profiles.dart';

void main() {
  test('BK account and relay editing preserves native profile and identity',
      () async {
    final before = <String, dynamic>{
      'profile': 'bk',
      'phase': 'stable',
      'ready': true,
      'generation': 7,
      'rendezvous': 'id.example.test:21116',
      'public_key': 'public-fixture',
      'api': '',
      'relay': ''
    };
    final controller = BkProfileController(
        request: (request) async {
          expect(request, {
            'op': 'apply_bk_routes',
            'generation': 7,
            'identity_server': 'id.example.test:21116',
            'key': 'public-fixture',
            'old_api': '',
            'old_relay': '',
            'api_server': 'https://accounts.example.test',
            'relay_server': 'relay.example.test:21117'
          });
          return {
            ...before,
            'api': 'https://accounts.example.test',
            'relay': 'relay.example.test:21117'
          };
        },
        restartAndroid: () async => throw StateError('Unexpected restart'));
    final after = await controller.applyBkRoutes(
        before, 'https://accounts.example.test/', 'relay.example.test:21117');
    expect(after['generation'], 7);
    expect(after['public_key'], before['public_key']);
  });
  test('Unconfirmed or changed route writes are not reported as saved',
      () async {
    final before = <String, dynamic>{
      'profile': 'bk',
      'phase': 'stable',
      'ready': true,
      'generation': 7,
      'rendezvous': 'id.example.test',
      'public_key': 'public-fixture',
      'api': '',
      'relay': ''
    };
    final controller = BkProfileController(
        request: (_) async => {...before, 'generation': 8},
        restartAndroid: () async => throw StateError('Unexpected restart'));
    await expectLater(
        controller.applyBkRoutes(before, 'https://accounts.example.test', ''),
        throwsStateError);
    await expectLater(
        controller.applyBkRoutes({...before, 'profile': 'official'}, '', ''),
        throwsStateError);
  });

  test('Android handoff failure restores the original selection before error',
      () async {
    final operations = <String>[];
    final controller = BkProfileController(
      request: (request) async {
        operations.add(request['op'] as String);
        if (request['op'] == 'switch_profile') {
          expect(request['target'], 'official');
          expect(request['generation'], 7);
          return {'restart': 'android', 'transaction_id': 'fixture-switch-1'};
        }
        expect(request['transaction_id'], 'fixture-switch-1');
        return {'restored': true};
      },
      restartAndroid: () async => false,
    );
    await expectLater(
        controller.switchTo('official', 7),
        throwsA(isA<StateError>().having((e) => e.message, 'restored',
            contains('previous server profile was restored'))));
    expect(operations, ['switch_profile', 'abort_profile_switch']);
  });

  test('Android accepted restart does not revert the selected profile',
      () async {
    final operations = <String>[];
    final controller = BkProfileController(
      request: (request) async {
        operations.add(request['op'] as String);
        return {'restart': 'android', 'transaction_id': 'fixture-switch-1'};
      },
      restartAndroid: () async => true,
    );
    expect(await controller.switchTo('manual', 2), 'android');
    expect(operations, ['switch_profile']);
  });

  test('missing Android transaction cannot begin restart or unbound abort',
      () async {
    var restarted = false;
    final operations = <String>[];
    final controller = BkProfileController(
      request: (request) async {
        operations.add(request['op'] as String);
        return {'restart': 'android'};
      },
      restartAndroid: () async {
        restarted = true;
        return false;
      },
    );
    await expectLater(controller.switchTo('manual', 2), throwsStateError);
    expect(restarted, false);
    expect(operations, ['switch_profile']);
  });

  test('Windows coordinator never invokes Android or claims completion',
      () async {
    var androidCalls = 0;
    final controller = BkProfileController(
      request: (request) async => {'restart': 'automatic'},
      restartAndroid: () async {
        androidCalls++;
        return true;
      },
    );
    expect(await controller.switchTo('bk', 3), 'automatic');
    expect(androidCalls, 0);
  });

  test('failed recovery is reported without claiming restored configuration',
      () async {
    final controller = BkProfileController(
      request: (request) async => request['op'] == 'switch_profile'
          ? {'restart': 'android', 'transaction_id': 'fixture-switch-1'}
          : {'restored': false},
      restartAndroid: () async => throw StateError('handoff denied'),
    );
    await expectLater(
        controller.switchTo('manual', 3),
        throwsA(isA<StateError>().having((e) => e.message, 'recovery',
            contains('reopen the server profile page to recover'))));
  });

  test('invalid profiles and malformed state cannot start a switch', () async {
    var calls = 0;
    final controller = BkProfileController(
      request: (request) async {
        calls++;
        return {'profile': 'unexpected'};
      },
      restartAndroid: () async => true,
    );
    await expectLater(controller.switchTo('../other', 0), throwsArgumentError);
    expect(calls, 0);
    await expectLater(controller.load(), throwsStateError);
  });

  test('recovery preserves the expected generation and explicit intent',
      () async {
    final controller = BkProfileController(
      request: (request) async {
        expect(request['recover'], true);
        expect(request['generation'], 9);
        return {'restart': 'automatic'};
      },
      restartAndroid: () async => true,
    );
    await controller.switchTo('bk', 9, recover: true);
  });
}
