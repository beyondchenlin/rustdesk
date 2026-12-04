import 'package:flutter_hbb/common/bk_account_desktop_session_guard.dart';
import 'package:flutter_hbb/common/bk_remote_account_client.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('fresh peer can open without activating a native session', () async {
    final queried = <int>[];
    await ensureBkDesktopPeerAvailable(
      peerId: '123',
      windows: [1, 2],
      readRemoteList: (window) async {
        queried.add(window);
        return window == 1 ? '1234,456' : '';
      },
    );
    expect(queried, [1, 2]);
  });

  test('existing peer is rejected in any window, with a clear reason', () async {
    await expectLater(
      ensureBkDesktopPeerAvailable(
        peerId: '123',
        windows: [1, 2],
        readRemoteList: (window) async => window == 1 ? '456' : '789, 123',
      ),
      throwsA(isA<BkRemoteAccountError>().having(
          (error) => error.message, 'message', bkExistingSessionMessage)),
    );
  });

  test('unknown window state fails closed', () async {
    for (final value in [null, 123, false]) {
      await expectLater(
        ensureBkDesktopPeerAvailable(
          peerId: '123', windows: [1], readRemoteList: (_) async => value,
        ),
        throwsA(isA<BkRemoteAccountError>()),
      );
    }
    await expectLater(
      ensureBkDesktopPeerAvailable(
        peerId: '123', windows: [1],
        readRemoteList: (_) async => throw StateError('closed window'),
      ),
      throwsA(isA<BkRemoteAccountError>()),
    );
  });
}
