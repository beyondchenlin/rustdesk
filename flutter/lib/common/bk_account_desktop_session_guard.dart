import 'bk_remote_account_client.dart';

const bkExistingSessionMessage =
    'Close the existing remote session before connecting again';

/// Read-only preflight: an account ticket must never focus a native/manual
/// session and report that focus operation as a fresh authorized connection.
Future<void> ensureBkDesktopPeerAvailable({
  required String peerId,
  required Iterable<int> windows,
  required Future<Object?> Function(int) readRemoteList,
}) async {
  for (final window in windows) {
    final Object? result;
    try {
      result = await readRemoteList(window);
    } catch (_) {
      throw const BkRemoteAccountError('Account connection must be verified again');
    }
    if (result is! String) {
      throw const BkRemoteAccountError('Account connection must be verified again');
    }
    if (result.split(',').map((id) => id.trim()).contains(peerId)) {
      throw const BkRemoteAccountError(bkExistingSessionMessage);
    }
  }
}
