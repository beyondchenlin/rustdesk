import 'dart:async';

import 'package:flutter_hbb/common/bk_account_connection_flow.dart';
import 'package:flutter_hbb/common/bk_remote_account_client.dart';
import 'package:flutter_test/flutter_test.dart';

const request = '0123456789abcdef0123456789abcdef';
const route = <String, dynamic>{
  'native_id': '123456789',
  'login_method': 'bk-account-v1:$request',
  'request_id': request,
};

void main() {
  test('preparation and verification precede the exact account launch',
      () async {
    final events = <String>[];
    final result = await runBkAccountConnection(
      requestId: request,
      negotiate: () async {
        events.add('negotiate');
      },
      prepare: () async {
        events.add('prepare');
        return route;
      },
      verifySession: () async {
        events.add('verify');
      },
      launch: (id, method) async {
        events.add('launch');
        expect(id, '123456789');
        expect(method, 'bk-account-v1:$request');
      },
      isCurrent: () => true,
    );
    expect(result, isTrue);
    expect(events, ['negotiate', 'prepare', 'verify', 'launch']);
  });

  for (final canceledAt in ['before', 'negotiate', 'prepare', 'verify']) {
    test('cancellation at $canceledAt never dispatches', () async {
      var current = canceledAt != 'before';
      var calls = 0;
      final result = await runBkAccountConnection(
        requestId: request,
        negotiate: () async {
          calls++;
          if (canceledAt == 'negotiate') current = false;
        },
        prepare: () async {
          calls++;
          if (canceledAt == 'prepare') current = false;
          return route;
        },
        verifySession: () async {
          calls++;
          if (canceledAt == 'verify') current = false;
        },
        launch: (_, __) async => fail('canceled request launched'),
        isCurrent: () => current,
      );
      expect(result, isFalse);
      expect(calls,
          ['before', 'negotiate', 'prepare', 'verify'].indexOf(canceledAt));
    });
  }

  test('pending negotiation cannot launch prematurely', () async {
    final gate = Completer<void>();
    var current = true;
    var prepareCalls = 0;
    final future = runBkAccountConnection(
      requestId: request,
      negotiate: () => gate.future,
      prepare: () async {
        prepareCalls++;
        return route;
      },
      verifySession: () async {},
      launch: (_, __) async => fail('canceled request launched'),
      isCurrent: () => current,
    );
    expect(prepareCalls, 0);
    current = false;
    gate.complete();
    expect(await future, isFalse);
    expect(prepareCalls, 0);
  });

  for (final invalid in [
    {...route, 'native_id': ''},
    {...route, 'login_method': ''},
    {...route, 'login_method': 'bk-account-v1:wrong'},
    {...route, 'request_id': 'wrong'},
  ]) {
    test('invalid ticket fails closed: $invalid', () async {
      await expectLater(
          runBkAccountConnection(
            requestId: request,
            negotiate: () async {},
            prepare: () async => invalid,
            verifySession: () async => fail('invalid ticket was verified'),
            launch: (_, __) async => fail('invalid ticket launched'),
            isCurrent: () => true,
          ),
          throwsA(isA<BkRemoteAccountError>()));
    });
  }

  test('authorization failure does not fall back to manual access', () async {
    await expectLater(
        runBkAccountConnection(
          requestId: request,
          negotiate: () async {},
          prepare: () async => route,
          verifySession: () async =>
              throw const BkRemoteAccountError('denied', 403),
          launch: (_, __) async => fail('denied request launched'),
          isCurrent: () => true,
        ),
        throwsA(isA<BkRemoteAccountError>()));
  });

  test('every blocked card has a reason, valid card has none', () {
    String? blocker(
            {bool signedIn = true,
            bool busy = false,
            bool connecting = false,
            bool cached = false,
            bool sessionMatches = true,
            bool active = true,
            String deviceId = 'target',
            String localDeviceId = 'local'}) =>
        bkAccountDeviceBlocker(
          signedIn: signedIn,
          busy: busy,
          connecting: connecting,
          cached: cached,
          sessionMatches: sessionMatches,
          active: active,
          deviceId: deviceId,
          localDeviceId: localDeviceId,
        );
    expect(blocker(), isNull);
    for (final reason in [
      blocker(signedIn: false),
      blocker(busy: true),
      blocker(connecting: true),
      blocker(cached: true),
      blocker(sessionMatches: false),
      blocker(active: false),
      blocker(deviceId: ''),
      blocker(deviceId: 'local'),
    ]) {
      expect(reason, isNotEmpty);
    }
  });
}
