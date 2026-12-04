import 'dart:async';
import 'dart:convert';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/models/bk_remote_model.dart';
import 'package:flutter_hbb/common/bk_remote_account_client.dart';
import 'package:flutter_hbb/common/bk_remote_account_v2.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class _Binding extends Fake implements RustdeskImpl {
  String token='old-login';
  int userId=7;
  int generation=12;
  final cache=<int,Object>{};
  final requests=<Map<String,dynamic>>[];
  Completer<void>? gate;
  final started=Completer<void>();
  @override
  Future<String> mainGetCommon({required String key,dynamic hint}) async {
    final request=jsonDecode(key.substring('bk-remote-native:'.length)) as Map<String,dynamic>;
    expect(request['op'],'store_device_cache');
    requests.add(request);
    if (!started.isCompleted) started.complete();
    if (gate!=null) await gate!.future;
    final scope=request['scope'] as Map;
    if (scope['token']!=token || scope['user_id']!=userId || scope['generation']!=generation) {
      return jsonEncode({'ok':false,'error':'The account or server changed'});
    }
    cache[userId]=request['cache'];
    return jsonEncode({'ok':true,'data':{'stored':true}});
  }
}

void main() {
  const origin='https://accounts.example.test';
  const capabilities={'protocol_version':2,'service_domain_id':'domain-test',
    'identity_server':'identity.example.test','identity_server_key':'public-key'};
  late _Binding binding;
  late BkRemoteAccountClientV2 account;
  setUp(() async {
    isTest=true;
    binding=_Binding();
    platformFFI.setBindingForTesting(binding);
    account=BkRemoteAccountClientV2(origin:origin,token:'old-login',
      accountContext:{...capabilities,'account_user_id':7,'session_generation':12},
      currentToken:()=>binding.token,currentOrigin:()async=>origin,
      nativeRequest:(_)async=>{'service_domain_id':'domain-test'},
      client:MockClient((_)async=>http.Response(jsonEncode(capabilities),200)));
    await account.negotiate();
  });
  tearDown(() { account.close(); isTest=false; });

  test('old list data is never assigned the new current user number', () async {
    binding.token='new-login'; binding.userId=8; binding.generation=13;
    await expectLater(saveBkDeviceCache(account,[{'id':'old-device'}],DateTime.utc(2026)),
      throwsA(isA<BkRemoteAccountError>()));
    expect((binding.requests.single['scope'] as Map)['user_id'],7);
    expect(binding.cache,isEmpty);
  });

  test('a delayed cache write after logout cannot recreate the cleared cache', () async {
    binding.cache[7]='previous cache';
    binding.gate=Completer<void>();
    final write=saveBkDeviceCache(account,[{'id':'old-device'}],DateTime.utc(2026));
    final rejected=expectLater(write,throwsA(isA<BkRemoteAccountError>()));
    await binding.started.future;
    binding.token=''; binding.generation++; binding.cache.clear();
    binding.gate!.complete();
    await rejected;
    expect(binding.cache,isEmpty);
  });

  test('oversized lists remain available without overflowing the native cache bridge', () async {
    await saveBkDeviceCache(account,List.generate(201,(i)=>{'id':'device-$i'}),DateTime.utc(2026));
    await saveBkDeviceCache(account,[{'id':'device','name':'x'*15000}],DateTime.utc(2026));
    expect(binding.requests,isEmpty);
  });
}
