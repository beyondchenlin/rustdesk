import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/hbbs/hbbs.dart';
import 'package:flutter_hbb/common/widgets/login.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/ab_model.dart';
import 'package:flutter_hbb/models/peer_model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_test/flutter_test.dart';

class _Binding extends Fake implements RustdeskImpl {
  String hidePasswordLogin = '';
  String apiServer = 'https://example.com';
  final localOptions = <String, String>{};
  int httpRequests = 0;
  int cacheWrites = 0;
  bool failCurrentUserTransport = false;
  String? authenticatedProvider;
  Future<String?>? loginOptionsResponse;
  Completer<String>? verificationResponse;
  int verificationRequests = 0;
  int verificationCancels = 0;
  int verificationCommits = 0;

  @override
  String translate(
          {required String name, required String locale, dynamic hint}) =>
      name.replaceAll('{', '').replaceAll('}', '');

  @override
  String mainGetBuildinOption({required String key, dynamic hint}) =>
      key == kOptionHideAccountPasswordLogin ? hidePasswordLogin : '';

  @override
  String mainGetLocalOption({required String key, dynamic hint}) =>
      key == kOptionEnableFlutterHttpOnRust ? 'Y' : localOptions[key] ?? '';

  @override
  Future<void> mainSetLocalOption(
      {required String key, required String value, dynamic hint}) async {
    localOptions[key] = value;
  }

  @override
  Future<String> mainGetCommon({required String key, dynamic hint}) async {
    if (verificationResponse != null && key.startsWith('bk-account-auth:')) {
      final request = jsonDecode(key.substring('bk-account-auth:'.length));
      switch (request['op']) {
        case 'context':
          return jsonEncode({'ok': true, 'data': {
            'managed': true, 'generation': 7, 'audience': apiServer,
          }});
        case 'login':
          verificationRequests++;
          return verificationResponse!.future;
        case 'cancel_login':
          verificationCancels++;
          return jsonEncode({'ok': true, 'data': {'canceled': true}});
        case 'commit_login':
          verificationCommits++;
          localOptions['access_token'] = request['token'];
          return jsonEncode({'ok': true, 'data': {'current': true, 'generation': 8}});
      }
    }
    if (key == 'bk-account-auth:{"op":"context"}') {
      return jsonEncode({'ok': true, 'data': {'managed': false}});
    }
    throw StateError('Unexpected bridge request');
  }

  @override
  Future<String> mainGetMyId({dynamic hint}) async => 'test-device';

  @override
  Future<String> mainGetUuid({dynamic hint}) async => 'test-uuid';

  @override
  Future<void> mainSaveGroup({required String json, dynamic hint}) async {
    cacheWrites++;
  }

  @override
  Future<void> mainSaveAb({required String json, dynamic hint}) async {
    cacheWrites++;
  }

  @override
  String getLocalFlutterOption({required String k, dynamic hint}) => '';

  @override
  bool isDisableAb({dynamic hint}) => false;

  @override
  bool isDisableAccount({dynamic hint}) => false;

  @override
  bool isDisableGroupPanel({dynamic hint}) => false;

  @override
  Future<String> mainGetApiServer({dynamic hint}) async => apiServer;

  @override
  Future<void> mainHttpRequest(
      {required String url,
      required String method,
      String? body,
      required String header,
      dynamic hint}) async {
    httpRequests++;
    if (apiServer.trim().isEmpty) {
      throw StateError('Request attempted without an account API');
    }
    if (failCurrentUserTransport &&
        Uri.parse(url).path == '/api/currentUser') {
      throw const SocketException('Account transport unavailable');
    }
    expectSync(Uri.parse(url).path, '/api/login-options');
  }

  @override
  Future<String?> mainGetHttpStatus(
          {required String url, dynamic hint}) async =>
      await loginOptionsResponse ??
      jsonEncode({'body': '["oidc/azure"]', 'headers': {}, 'status_code': 200});

  @override
  Future<void> mainAccountAuth(
      {required String op, required bool rememberMe, dynamic hint}) async {
    authenticatedProvider = op;
  }

  @override
  Future<void> mainAccountAuthCancel({dynamic hint}) async {}

  @override
  Future<String> mainAccountAuthResult({dynamic hint}) async => '';
}

void main() {
  final binding = _Binding();

  setUpAll(() async {
    isTest = true;
    platformFFI.setBindingForTesting(binding);
    await initGlobalFFI();
  });

  Future<void> openLogin(WidgetTester tester) async {
    await tester.pumpWidget(MaterialApp(
      navigatorKey: globalKey,
      home: const Scaffold(),
    ));
    loginDialog();
    addTearDown(gFFI.dialogManager.dismissAll);
    await tester.pumpAndSettle();
  }

  for (final externalDismiss in [false, true]) {
    testWidgets('closing verification dialog rejects late login (external: $externalDismiss)',
        (tester) async {
      binding.verificationResponse = Completer<String>();
      binding.verificationRequests = 0;
      binding.verificationCancels = 0;
      binding.verificationCommits = 0;
      binding.localOptions.clear();
      addTearDown(() {
        gFFI.dialogManager.dismissAll();
        binding.verificationResponse = null;
        binding.localOptions.clear();
      });
      await tester.pumpWidget(MaterialApp(
        navigatorKey: globalKey,
        home: const Scaffold(),
      ));
      final result = verificationCodeDialog(
          UserPayload.fromJson({'name': 'operator'}), 'synthetic-proof', false);
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField).last, '123456');
      await tester.pump();
      expect(binding.verificationRequests, 1);
      // A repeated submit must not create another in-flight login.
      final dialog = tester.widget<CustomAlertDialog>(find.byType(CustomAlertDialog));
      dialog.onSubmit?.call();
      await tester.pump();
      expect(binding.verificationRequests, 1);
      if (externalDismiss) {
        gFFI.dialogManager.dismissAll();
      } else {
        await tester.tap(find.text('Cancel'));
      }
      await tester.pumpAndSettle();
      expect(await result, externalDismiss ? isNull : isFalse);
      expect(binding.verificationCancels, 1);
      binding.verificationResponse!.complete(jsonEncode({'ok': true, 'data': {
        'status_code': 200, 'generation': 7, 'audience': binding.apiServer,
        'body': {'type': 'access_token', 'access_token': 'late-verification-token',
          'user': {'id': 12, 'name': 'operator', 'status': 1}},
      }}));
      await tester.pumpAndSettle();
      expect(binding.verificationCommits, 0);
      expect(binding.localOptions['access_token'], isNull);
      expect(gFFI.userModel.isLogin, false);
      expect(tester.takeException(), isNull);
    });
  }

  test('account login reports an unconfigured API server', () async {
    addTearDown(() => binding.apiServer = 'https://example.com');
    for (final apiServer in ['', '   ']) {
      binding.apiServer = apiServer;
      await expectLater(gFFI.userModel.login(LoginRequest()),
          throwsA(isA<RequestException>().having((e) => e.cause, 'cause',
              'Configure the account server first')));
    }
  });

  for (final entry in ['session', 'group', 'address book']) {
    testWidgets('cached $entry refresh requires an account API', (tester) async {
      final userInfo = jsonEncode({'name': 'cached-user'});
      binding.localOptions.addAll({
        'access_token': 'cached-token',
        'user_info': userInfo,
      });
      addTearDown(() async {
        binding.localOptions.clear();
        binding.apiServer = 'https://example.com';
        gFFI.userModel.userName.value = '';
        gFFI.userModel.networkError.value = '';
        gFFI.abModel.current.peers.clear();
        await gFFI.groupModel.reset(clearCache: false);
        await gFFI.abModel.reset(clearCache: false);
      });
      for (final apiServer in ['', '   ']) {
        binding.apiServer = apiServer;
        binding.httpRequests = 0;
        binding.cacheWrites = 0;
        gFFI.userModel.userName.value = 'cached-user';
        gFFI.userModel.networkError.value = '';
        await gFFI.groupModel.reset(clearCache: false);
        await gFFI.abModel.reset(clearCache: false);
        gFFI.groupModel.peers.value = [Peer.fromJson({'id': 'cached-team'})];
        gFFI.abModel.current.peers.value =
            [Peer.fromJson({'id': 'cached-address-book'})];

        String error;
        if (entry == 'session') {
          gFFI.userModel.refreshCurrentUser();
          await tester.pumpAndSettle();
          error = gFFI.userModel.networkError.value;
        } else if (entry == 'group') {
          await gFFI.groupModel.pull();
          error = gFFI.groupModel.groupLoadError.value;
        } else {
          await gFFI.abModel.pullAb(
              force: ForcePullAb.listAndCurrent, quiet: false);
          error = gFFI.abModel.abPullError.value;
        }
        expect(binding.httpRequests, 0);
        expect(error, contains('Configure the account server first'));
        expect(binding.localOptions, {
          'access_token': 'cached-token',
          'user_info': userInfo,
        });
        expect(gFFI.userModel.userName.value, 'cached-user');
        expect(binding.cacheWrites, 0);
        expect(gFFI.groupModel.peers.map((peer) => peer.id), ['cached-team']);
        expect(gFFI.abModel.current.peers.map((peer) => peer.id),
            ['cached-address-book']);
        expect(gFFI.groupModel.groupLoading.value, isFalse);
        expect(gFFI.groupModel.initialized, isFalse);
        expect(gFFI.abModel.listInitialized, isFalse);
        if (entry == 'session') {
          await tester.pumpWidget(MaterialApp(
            home: Scaffold(body: netWorkErrorWidget()),
          ));
          expect(find.text('Configure the account server first'), findsOneWidget);
          expect(find.text('network_error_tip'), findsNothing);
          expect(find.widgetWithText(ElevatedButton, 'Retry'), findsOneWidget);
          expect(gFFI.userModel.networkErrorFromServer.value, isFalse);
        }
      }
    });
  }

  for (final action in ['refresh', 'reset']) {
    testWidgets('$action clears the local account configuration error state',
        (tester) async {
      binding.localOptions.addAll({
        'access_token': 'cached-token',
        'user_info': jsonEncode({'name': 'cached-user'}),
      });
      binding.apiServer = '';
      binding.httpRequests = 0;
      addTearDown(() async {
        binding.failCurrentUserTransport = false;
        await gFFI.userModel.reset();
        binding.localOptions.clear();
        binding.apiServer = 'https://example.com';
        gFFI.userModel.networkError.value = '';
        await tester.pumpAndSettle();
      });
      gFFI.userModel.refreshCurrentUser();
      await tester.pumpAndSettle();
      expect(binding.httpRequests, 0);
      expect(gFFI.userModel.networkError.value,
          'Configure the account server first');

      if (action == 'refresh') {
        binding.apiServer = 'https://example.com';
        binding.failCurrentUserTransport = true;
        gFFI.userModel.refreshCurrentUser();
        await tester.pumpAndSettle();
        expect(binding.httpRequests, 1);
        expect(binding.localOptions['access_token'], 'cached-token');
        expect(gFFI.userModel.userName.value, 'cached-user');
      } else {
        await gFFI.userModel.reset();
        await tester.pumpAndSettle();
        expect(gFFI.userModel.networkError.value, isEmpty);
        expect(gFFI.userModel.userName.value, isEmpty);
        // Exercise the original error widget after reset, without a refresh
        // that could independently clear a stale configuration-error flag.
        gFFI.userModel.networkError.value =
            const SocketException('Account transport unavailable').toString();
      }

      await tester.pumpWidget(MaterialApp(
        home: Scaffold(body: netWorkErrorWidget()),
      ));
      expect(find.text('network_error_tip'), findsOneWidget);
      expect(find.text('SocketException: Account transport unavailable'),
          findsOneWidget);
      expect(gFFI.userModel.networkErrorFromServer.value, isFalse);
    });
  }

  for (final option in ['', 'N', 'Y']) {
    testWidgets('account password visibility with option "$option"',
        (tester) async {
      binding.hidePasswordLogin = option;
      binding.authenticatedProvider = null;
      await openLogin(tester);
      final hidden = option == 'Y';
      expect(find.byType(TextField), hidden ? findsNothing : findsNWidgets(2));
      expect(find.widgetWithText(ElevatedButton, 'Login'),
          hidden ? findsNothing : findsOneWidget);
      expect(find.text('or'), hidden ? findsNothing : findsOneWidget);
      expect(find.text('Continue with Microsoft'), findsOneWidget);
      final dialog =
          tester.widget<CustomAlertDialog>(find.byType(CustomAlertDialog));
      expect(dialog.onSubmit, hidden ? isNull : isNotNull);
      await tester.tap(find.text('Continue with Microsoft'));
      await tester.pump();
      expect(binding.authenticatedProvider, 'azure');
      gFFI.dialogManager.dismissAll();
      await tester.pumpAndSettle();
    });
  }

  testWidgets('OIDC-only login shows loading before an empty provider response',
      (tester) async {
    binding.hidePasswordLogin = 'Y';
    final response = Completer<String?>();
    binding.loginOptionsResponse = response.future;
    addTearDown(() async {
      binding.loginOptionsResponse = null;
      gFFI.dialogManager.dismissAll();
      await tester.pumpAndSettle();
    });
    await tester.pumpWidget(MaterialApp(
      navigatorKey: globalKey,
      home: const Scaffold(),
    ));
    loginDialog();
    final unavailable = find.text('username-login-disabled-oidc-unavailable');

    // Render the first frame before the zero-delay fetch timer runs.
    await tester.pump();
    expect(find.byType(LinearProgressIndicator), findsOneWidget);
    expect(unavailable, findsNothing);

    await tester.pump(const Duration(milliseconds: 100));
    expect(find.byType(LinearProgressIndicator), findsOneWidget);
    expect(unavailable, findsNothing);

    response.complete(
        jsonEncode({'body': '[]', 'headers': {}, 'status_code': 200}));
    await tester.pumpAndSettle();
    expect(find.byType(LinearProgressIndicator), findsNothing);
    expect(unavailable, findsOneWidget);
    expect(find.text('Retry'), findsNothing);
  });
}
