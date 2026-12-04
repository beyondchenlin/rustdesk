import '../common.dart';
import '../models/bk_remote_model.dart';
import '../models/platform_model.dart';

/// Protects legacy account-panel callers before they can consume an old result.
class BkAccountResponseGuard {
  BkAccountResponseGuard._(this.token, this.audience, this.generation);
  final String token;
  final String audience;
  final int generation;

  static Future<BkAccountResponseGuard?> capture(Uri url, String? authorization) async {
    if (authorization == null || !authorization.startsWith('Bearer ')) return null;
    final auth = await bkAccountAuth({'op': 'context'});
    if (auth['managed'] != true) return null;
    final token = authorization.substring('Bearer '.length);
    final audience = auth['audience'];
    final generation = auth['generation'];
    if (audience is! String || generation is! int || auth['session_bound'] != true ||
        !url.toString().startsWith('$audience/') || token.isEmpty ||
        token != bind.mainGetLocalOption(key: 'access_token')) {
      throw Exception('The account or server changed');
    }
    return BkAccountResponseGuard._(token, audience, generation);
  }

  Future<void> validate() async {
    final auth = await bkAccountAuth({'op': 'context'});
    if (auth['managed'] != true || auth['session_bound'] != true ||
        auth['audience'] != audience || auth['generation'] != generation ||
        bind.mainGetLocalOption(key: 'access_token') != token) {
      throw Exception('The account or server changed');
    }
  }

  Future<void> beforeReturning(int statusCode) async {
    await validate();
    if (statusCode == 401) {
      await gFFI.userModel.invalidateSession(token, audience, generation: generation);
      // The older panels have unconditional reset handlers. They must never see
      // this response, even if another login commits during conditional cleanup.
      throw Exception('Sign in again to manage team devices');
    }
  }
}
