import 'dart:async';
import 'dart:convert';

import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/hbbs/hbbs.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/models/user_model.dart';
import 'package:flutter_hbb/utils/http_service.dart' as http;
import 'package:flutter_test/flutter_test.dart';

class _Session extends Fake implements FFI {}
class _Binding extends Fake implements RustdeskImpl {
  static const origin = 'https://accounts.example.test';
  String token = '';
  Map<String, dynamic>? savedUser;
  Completer<void>? loginGate;
  final loginStarted = Completer<void>();
  Future<void> Function()? duringCommit;
  int commits = 0;
  int generation = 7;
  void Function()? beforeConditionalClear;
  final clearGenerations = <int?>[];
  int logoutAttempts = 0;
  bool bound = true;

  String envelope(Map<String, dynamic> data) => jsonEncode({'ok': true, 'data': data});
  @override
  String mainGetLocalOption({required String key, dynamic hint}) => key == 'access_token' ? token : '';
  @override
  Future<String> mainGetApiServer({dynamic hint}) async => origin;
  @override
  String mainGetLoginDeviceInfo({dynamic hint}) => '{}';
  @override
  Future<String> mainGetMyId({dynamic hint}) async => throw StateError('Receiving identity is unavailable');
  @override
  Future<String> mainGetUuid({dynamic hint}) async => throw StateError('Receiving identity is unavailable');
  @override
  Future<String> mainGetCommon({required String key, dynamic hint}) async {
    if (key.startsWith('bk-remote-native:')) {
      final request = jsonDecode(key.substring('bk-remote-native:'.length));
      expect(request['op'], 'clear_session');
      clearGenerations.add(request['generation'] as int?);
      beforeConditionalClear?.call();
      final matches = token == request['token'] && generation == request['generation'];
      if (matches) token = '';
      return envelope({'cleared': matches});
    }
    expect(key, startsWith('bk-account-auth:'));
    final request = jsonDecode(key.substring('bk-account-auth:'.length));
    switch (request['op']) {
      case 'context':
        return envelope({'managed': true, 'generation': generation, 'audience': origin, 'session_bound': bound});
      case 'login':
        if (!loginStarted.isCompleted) loginStarted.complete();
        if (loginGate != null) await loginGate!.future;
        return envelope({'status_code': 200, 'generation': 7, 'audience': origin, 'body': {
          'type': 'access_token', 'access_token': 'new-login',
          'user': {'id': 12, 'name': 'operator', 'is_admin': true, 'status': 1},
        }});
      case 'cancel_login':
        return envelope({'canceled': true});
      case 'commit_login':
        commits++;
        token = request['token'];
        savedUser = Map<String, dynamic>.from(request['user']);
        final committedGeneration = ++generation;
        await duringCommit?.call();
        return envelope({'current': true, 'generation': committedGeneration});
      case 'begin_logout':
        logoutAttempts++;
        final matches = token == request['token'] &&
            (request['generation'] == null || request['generation'] == generation);
        if (matches) token = '';
        return envelope({'local_cleared': matches, 'server_revocation_confirmed': false});
    }
    throw StateError('Unexpected account operation');
  }
}

void main() {
  late _Binding binding;
  late _Session session;
  late UserModel model;
  setUp(() {
    isTest = true;
    binding = _Binding();
    platformFFI.setBindingForTesting(binding);
    session = _Session();
    model = UserModel(WeakReference(session));
  });
  tearDown(() => isTest = false);

  test('controller login does not read receiving identity and persists only after explicit commit', () async {
    final response = await model.login(LoginRequest(username: 'operator', password: 'test-password'));
    expect(binding.token, isEmpty);
    expect(model.isLogin, false);
    await model.storeLoginResponse(response);
    expect(binding.token, 'new-login');
    expect(binding.savedUser!['id'], 12);
    expect(binding.savedUser!['is_admin'], true);
    expect(model.isAdmin.value, true);
  });

  test('canceling while login is in flight prevents a late response from restoring login', () async {
    binding.loginGate = Completer<void>();
    final future = model.login(LoginRequest(username: 'operator', password: 'test-password'));
    final assertion = expectLater(future, throwsA(isA<RequestException>()));
    await binding.loginStarted.future;
    model.cancelPendingLogin();
    binding.loginGate!.complete();
    await assertion;
    expect(binding.token, isEmpty);
    expect(binding.commits, 0);
    expect(model.isLogin, false);
  });

  test('canceling during commit clears that exact committed session', () async {
    final response = await model.login(LoginRequest(username: 'operator', password: 'test-password'));
    binding.duringCommit = () async => model.cancelPendingLogin();
    await expectLater(model.storeLoginResponse(response), throwsA(isA<RequestException>()));
    expect(binding.logoutAttempts, 1);
    expect(binding.token, isEmpty);
    expect(model.isLogin, false);
  });

  test('late canceled commit cleanup cannot remove a newer login', () async {
    final response = await model.login(LoginRequest(username: 'operator', password: 'test-password'));
    binding.duringCommit = () async {
      model.cancelPendingLogin();
      binding.token = 'later-session';
      model.userName.value = 'later-user';
    };
    await expectLater(model.storeLoginResponse(response), throwsA(isA<RequestException>()));
    expect(binding.token, 'later-session');
    expect(model.userName.value, 'later-user');
  });

  test('conditional cleanup rejects a login committed after validation with the same token', () async {
    binding.token = 'same-token';
    model.userName.value = 'newer-user';
    binding.beforeConditionalClear = () => binding.generation++;
    await model.invalidateSession('same-token', _Binding.origin, generation: 7);
    expect(binding.clearGenerations, [7]);
    expect(binding.generation, 8);
    expect(binding.token, 'same-token');
    expect(model.userName.value, 'newer-user');
  });

  test('cancel cleanup cannot remove a newer generation reusing the committed token', () async {
    final response = await model.login(LoginRequest(username: 'operator', password: 'test-password'));
    binding.duringCommit = () async {
      model.cancelPendingLogin();
      binding.generation++;
      model.userName.value = 'later-user';
    };
    await expectLater(model.storeLoginResponse(response), throwsA(isA<RequestException>()));
    expect(binding.logoutAttempts, 1);
    expect(binding.token, 'new-login');
    expect(model.userName.value, 'later-user');
  });

  test('legacy account requests reject a changed origin or an unbound old token before transmission', () async {
    binding.token = 'new-login';
    await expectLater(http.get(Uri.parse('https://other.example.test/api/ab'),
        headers: {'Authorization': 'Bearer new-login'}), throwsA(isA<Exception>()));
    binding.bound = false;
    await expectLater(http.get(Uri.parse('${_Binding.origin}/api/ab'),
        headers: {'Authorization': 'Bearer new-login'}), throwsA(isA<Exception>()));
  });
}
