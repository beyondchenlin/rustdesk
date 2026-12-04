import 'dart:async';
import 'dart:convert';

import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/utils/http_service.dart' as http;
import 'package:flutter_test/flutter_test.dart';

class _Binding extends Fake implements RustdeskImpl {
  String token = 'old-login';
  int generation = 1;
  final pending = <Completer<String>>[];
  final sent = <Map<String, dynamic>>[];
  static const origin = 'https://accounts.example.test';

  @override
  String mainGetLocalOption({required String key, dynamic hint}) =>
      key == 'access_token' ? token : '';
  @override
  Future<void> mainHttpRequest({required String url, required String method,
      String? body, required String header, dynamic hint}) async =>
      fail('A self-hosted token must never enter the legacy permissive transport');
  @override
  Future<bool> mainGetProxyStatus({dynamic hint}) async =>
      throw StateError('The strict native account transport selects its own proxy');
  @override
  Future<String> mainGetCommon({required String key, dynamic hint}) async {
    if (key.startsWith('bk-account-auth:')) {
      final request = jsonDecode(key.substring('bk-account-auth:'.length));
      expect(request['op'], 'context');
      return jsonEncode({'ok':true,'data':{
        'managed':true,'session_bound':token.isNotEmpty,'generation':generation,'audience':origin}});
    }
    expect(key, startsWith('bk-remote-account-http:'));
    final request = jsonDecode(key.substring('bk-remote-account-http:'.length)) as Map<String,dynamic>;
    sent.add(request);
    final reply=Completer<String>(); pending.add(reply);
    return reply.future;
  }
  void complete(int index, int status, String body) =>
      pending[index].complete(jsonEncode({'ok':true,'data':{'status_code':status,'body':body}}));
}

Future<void> _untilSent(_Binding binding, int count) async {
  for (var i=0; i<50 && binding.sent.length<count; i++) {
    await Future<void>.delayed(Duration.zero);
  }
  expect(binding.sent.length, count);
}

void main() {
  late _Binding binding;
  setUp(() {
    isTest = true;
    binding = _Binding();
    platformFFI.setBindingForTesting(binding);
  });
  tearDown(() => isTest = false);

  for (final status in [200,401]) {
    test('late status $status from an old login cannot reach legacy account consumers', () async {
      final response = http.get(Uri.parse('${_Binding.origin}/api/ab'),
          headers:{'Authorization':'Bearer old-login'});
      final assertion = expectLater(response, throwsA(isA<Exception>()));
      await _untilSent(binding,1);
      binding.token = 'new-login'; binding.generation++;
      binding.complete(0,status,'old account data');
      await assertion;
      expect(binding.token,'new-login');
    });
  }

  test('parallel account requests own independent strict native replies', () async {
    final first = http.get(Uri.parse('${_Binding.origin}/api/ab'),
        headers:{'Authorization':'Bearer old-login'});
    final rejected = expectLater(first, throwsA(isA<Exception>()));
    await _untilSent(binding,1);
    binding.token='new-login'; binding.generation++;
    final second = http.get(Uri.parse('${_Binding.origin}/api/ab'),
        headers:{'Authorization':'Bearer new-login'});
    await _untilSent(binding,2);
    expect(binding.sent[0]['token'], 'old-login');
    expect(binding.sent[1]['token'], 'new-login');
    expect(binding.sent[0]['path'], '/api/ab');
    binding.complete(1,200,'new account data');
    expect((await second).body,'new account data');
    binding.complete(0,401,'old unauthorized');
    await rejected;
    expect(binding.token,'new-login');
  });

  test('a new login generation rejects an old response even when token text is reused', () async {
    final response = http.get(Uri.parse('${_Binding.origin}/api/ab'),
        headers:{'Authorization':'Bearer old-login'});
    final assertion=expectLater(response,throwsA(isA<Exception>()));
    await _untilSent(binding,1);
    binding.generation++;
    binding.complete(0,200,'old data');
    await assertion;
  });

  test('legacy group reads use the same strict account bridge', () async {
    final response=http.get(Uri.parse('${_Binding.origin}/api/device-group/accessible?current=1&pageSize=100'),
        headers:{'Authorization':'Bearer old-login'});
    await _untilSent(binding,1);
    expect(binding.sent.single['method'],'GET');
    binding.complete(0,426,'{"error":"upgrade_required"}');
    expect((await response).statusCode,426);
  });
}
