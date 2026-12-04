import 'dart:async';
import 'dart:convert';

import 'package:bot_toast/bot_toast.dart';
import 'package:flutter/material.dart';
import 'package:flutter_hbb/common/hbbs/hbbs.dart';
import 'package:flutter_hbb/models/ab_model.dart';
import 'package:get/get.dart';

import '../common.dart';
import '../utils/http_service.dart' as http;
import 'model.dart';
import 'platform_model.dart';
import 'bk_remote_model.dart';

bool refreshingUser = false;

class UserModel {
  int _requestGeneration = 0;
  int? _pendingNativeGeneration;
  final Expando<int> _managedResponses = Expando<int>();
  final Expando<int> _responseRequests = Expando<int>();
  final Expando<String> _responseOrigins = Expando<String>();
  final Expando<Map<String, dynamic>> _responseUsers = Expando<Map<String, dynamic>>();
  final RxString logoutStatus = ''.obs;
  final RxString userName = ''.obs;
  final RxString displayName = ''.obs;
  final RxString avatar = ''.obs;
  final RxBool isAdmin = false.obs;
  final RxString networkError = ''.obs;
  // True when networkError carries a server-reported error rather than a
  // connectivity failure; netWorkErrorWidget hides the network tip then.
  final RxBool networkErrorFromServer = false.obs;
  // A missing local account endpoint is neither a server nor network failure.
  final RxBool networkErrorFromLocalConfig = false.obs;
  bool get isLogin => userName.isNotEmpty;
  String get displayNameOrUserName =>
      displayName.value.trim().isEmpty ? userName.value : displayName.value;
  String get accountLabelWithHandle {
    final username = userName.value.trim();
    if (username.isEmpty) {
      return '';
    }
    final preferred = displayName.value.trim();
    if (preferred.isEmpty || preferred == username) {
      return username;
    }
    return '$preferred (@$username)';
  }

  WeakReference<FFI> parent;

  UserModel(this.parent) {
    userName.listen((p0) {
      // When user name becomes empty, show login button
      // When user name becomes non-empty:
      //  For _updateLocalUserInfo, network error will be set later
      //  For login success, should clear network error
      networkErrorFromLocalConfig.value = false;
      networkError.value = '';
    });
  }

  void refreshCurrentUser() async {
    if (bind.isDisableAccount()) return;
    networkErrorFromLocalConfig.value = false;
    networkError.value = '';
    networkErrorFromServer.value = false;
    final token = bind.mainGetLocalOption(key: 'access_token');
    if (token == '') {
      await updateOtherModels();
      return;
    }
    _updateLocalUserInfo();
    final url = await bind.mainGetApiServer();
    if (url.trim().isEmpty) {
      if (await _sessionIsCurrent(token, url)) {
        networkErrorFromLocalConfig.value = true;
        networkError.value = translate('Configure the account server first');
      }
      return;
    }
    if (!await _sessionIsCurrent(token, url) || refreshingUser) return;
    int? sessionGeneration;
    try {
      refreshingUser = true;
      final http.Response response;
      var managed = false;
      try {
        final auth = isWeb ? <String, dynamic>{'managed': false} : await bkAccountAuth({'op': 'context'});
        managed = auth['managed'] == true;
        if (managed) {
          final result = await bkAccountAuth({'op': 'current_user'});
          sessionGeneration = result['generation'] as int;
          response = http.Response(jsonEncode(result['body']), result['status_code'] as int);
        } else {
          final body = {'id': await bind.mainGetMyId(), 'uuid': await bind.mainGetUuid()};
          response = await http.post(Uri.parse('$url/api/currentUser'),
              headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer $token'},
              body: json.encode(body));
        }
      } catch (e) {
        if (await _sessionIsCurrent(token, url)) {
          networkError.value = e.toString();
        }
        rethrow;
      }
      if (!await _sessionIsCurrent(token, url, generation: sessionGeneration)) return;
      final status = response.statusCode;
      if (status == 401 || status == 400) {
        await invalidateSession(token, url, generation: sessionGeneration);
        return;
      }
      final data = json.decode(decode_http_response(response));
      final error = data['error'];
      if (error != null) {
        // The only failure known to come from the server itself, so the
        // check-your-network tip does not apply. Flag before the message is
        // set in the catch below so rebuilds read a consistent pair.
        networkErrorFromServer.value = true;
        throw error;
      }

      final user = UserPayload.fromJson(data);
      _parseAndUpdateUser(user, persist: !managed);
    } catch (e) {
      if (!await _sessionIsCurrent(token, url, generation: sessionGeneration)) return;
      debugPrint('Failed to refreshCurrentUser: $e');
      // Surface failures in the address book / group tabs, which offer a
      // retry. Anything not flagged above -- transport errors, non-JSON or
      // unexpected-schema bodies (e.g. a filter's block page) -- keeps the
      // check-your-network tip.
      if (networkError.value.isEmpty) {
        networkError.value = e.toString();
      }
    } finally {
      refreshingUser = false;
      if (await _sessionIsCurrent(token, url, generation: sessionGeneration)) await updateOtherModels();
    }
  }

  static Map<String, dynamic>? getLocalUserInfo() {
    final userInfo = bind.mainGetLocalOption(key: 'user_info');
    if (userInfo == '') {
      return null;
    }
    try {
      return json.decode(userInfo);
    } catch (e) {
      debugPrint('Failed to decode local user information');
    }
    return null;
  }

  _updateLocalUserInfo() {
    final userInfo = getLocalUserInfo();
    if (userInfo != null) {
      userName.value = (userInfo['name'] ?? '').toString();
      displayName.value = (userInfo['display_name'] ?? '').toString();
      avatar.value = (userInfo['avatar'] ?? '').toString();
    }
  }

  Future<bool> _sessionIsCurrent(String token, String origin, {int? generation}) async {
    if (token.isEmpty || bind.mainGetLocalOption(key: 'access_token') != token) {
      return false;
    }
    final actual = await bind.mainGetApiServer();
    if (generation != null) {
      final auth = await bkAccountAuth({'op': 'context'});
      if (auth['generation'] != generation || auth['session_bound'] != true) return false;
    }
    return actual.replaceFirst(RegExp(r'/+$'), '') ==
            origin.replaceFirst(RegExp(r'/+$'), '') &&
        bind.mainGetLocalOption(key: 'access_token') == token;
  }

  Future<void> invalidateSession(String token, String origin, {int? generation}) async {
    if (!await _sessionIsCurrent(token, origin, generation: generation)) return;
    final result = await bkRemoteNative({
      'op': 'clear_session',
      'token': token,
      'audience': origin.replaceFirst(RegExp(r'/+$'), ''),
      if (generation != null) 'generation': generation,
    });
    // Native invalidation compares the old credentials under the same lock used
    // for login writes. A later login must also keep its newly populated UI.
    if (result['cleared'] != true ||
        bind.mainGetLocalOption(key: 'access_token').isNotEmpty) {
      return;
    }
    _requestGeneration++;
    userName.value = '';
    displayName.value = '';
    avatar.value = '';
    isAdmin.value = false;
    networkErrorFromLocalConfig.value = false;
    networkError.value = '';
    networkErrorFromServer.value = false;
    // These calls only clear the in-memory view; native invalidation already
    // removed this session's caches before releasing the login-write lock.
    await Future.wait([
      gFFI.abModel.reset(clearCache: false),
      gFFI.groupModel.reset(clearCache: false),
    ]);
  }

  Future<void> reset({bool resetOther = false}) async {
    _requestGeneration++;
    await bind.mainSetLocalOption(key: 'access_token', value: '');
    await bind.mainSetLocalOption(key: 'user_info', value: '');
    if (resetOther) {
      await gFFI.abModel.reset();
      await gFFI.groupModel.reset();
    }
    userName.value = '';
    displayName.value = '';
    avatar.value = '';
    isAdmin.value = false;
    networkErrorFromLocalConfig.value = false;
  }

  _parseAndUpdateUser(UserPayload user, {bool persist = true}) {
    userName.value = user.name;
    displayName.value = user.displayName;
    avatar.value = user.avatar;
    isAdmin.value = user.isAdmin;
    if (persist) bind.mainSetLocalOption(key: 'user_info', value: jsonEncode(user));
    if (isWeb) {
      // ugly here, tmp solution
      bind.mainSetLocalOption(key: 'verifier', value: user.verifier ?? '');
    }
  }

  // update ab and group status
  static Future<void> updateOtherModels() async {
    await Future.wait([
      gFFI.abModel.pullAb(force: ForcePullAb.listAndCurrent, quiet: false),
      gFFI.groupModel.pull()
    ]);
  }

  Future<bool> _clearLogoutView(String token, String origin, {int? generation, bool clearNative = true}) async {
    if (clearNative && bind.mainGetLocalOption(key: 'access_token') == token && token.isNotEmpty) {
      await bkRemoteNative({'op': 'clear_session', 'token': token, 'audience': origin,
        if (generation != null) 'generation': generation});
    }
    if (bind.mainGetLocalOption(key: 'access_token').isNotEmpty) return false;
    userName.value = '';
    displayName.value = '';
    avatar.value = '';
    isAdmin.value = false;
    networkError.value = '';
    networkErrorFromLocalConfig.value = false;
    networkErrorFromServer.value = false;
    await Future.wait([
      gFFI.abModel.reset(clearCache: false),
      gFFI.groupModel.reset(clearCache: false),
    ]);
    return true;
  }

  Future<void> logOut({String? apiServer}) async {
    cancelPendingLogin();
    final attempt = _requestGeneration;
    final token = bind.mainGetLocalOption(key: 'access_token');
    final origin = (apiServer ?? await bind.mainGetApiServer()).replaceFirst(RegExp(r'/+$'), '');
    if (!isWeb) {
      int? logoutGeneration;
      try {
        final auth = await bkAccountAuth({'op': 'context'});
        if (auth['managed'] == true) {
          logoutGeneration = auth['generation'] as int;
          final result = await bkAccountAuth({'op': 'begin_logout', 'token': token, 'audience': origin,
            'generation': logoutGeneration});
          if (result['local_cleared'] != true) return;
          if (!await _clearLogoutView(token, origin, clearNative: false) || attempt != _requestGeneration) return;
          logoutStatus.value = translate(result['credential_cleanup_failed'] == true
              ? 'Signed out locally; saved credential cleanup failed'
              : 'Signed out locally; server revocation is unconfirmed');
          BotToast.showText(text: logoutStatus.value);
          final id = result['request_id'];
          if (id is String) {
            for (var poll = 0; poll < 40 && attempt == _requestGeneration; poll++) {
              await Future<void>.delayed(const Duration(milliseconds: 250));
              final status = await bkAccountAuth({'op': 'logout_status', 'request_id': id});
              if (attempt != _requestGeneration) return;
              if (status['server_revocation_confirmed'] == true) {
                logoutStatus.value = translate(result['credential_cleanup_failed'] == true
                    ? 'Server session revoked; saved credential cleanup failed'
                    : 'Signed out locally and server session revoked');
                BotToast.showText(text: logoutStatus.value);
                return;
              }
              if (status['pending'] != true) break;
            }
          }
          return;
        }
      } catch (_) {
        var cleared = false;
        if (attempt != _requestGeneration) return;
        try { cleared = await _clearLogoutView(token, origin, generation: logoutGeneration); } catch (_) {}
        if (attempt == _requestGeneration) {
          logoutStatus.value = translate(cleared
              ? 'Signed out locally; server revocation is unconfirmed'
              : 'Local sign-out failed; retry before leaving this controller');
          BotToast.showText(text: logoutStatus.value);
        }
        return;
      }
    }
    final tag = gFFI.dialogManager.showLoading(translate('Waiting'));
    try {
      final authHeaders = getHttpHeaders();
      authHeaders['Content-Type'] = 'application/json';
      await http.post(Uri.parse('$origin/api/logout'),
          body: jsonEncode({'id': await bind.mainGetMyId(), 'uuid': await bind.mainGetUuid()}),
          headers: authHeaders).timeout(const Duration(seconds: 2));
    } catch (_) {
      logoutStatus.value = translate('Signed out locally; server revocation is unconfirmed');
    } finally {
      if (attempt == _requestGeneration) await reset(resetOther: true);
      gFFI.dialogManager.dismissByTag(tag);
    }
  }

  /// throw [RequestException]
  Future<LoginResponse> login(LoginRequest loginRequest) async {
    final url = await bind.mainGetApiServer();
    if (url.trim().isEmpty) {
      throw RequestException(0, 'Configure the account server first');
    }
    final requestGeneration = ++_requestGeneration;
    final auth = isWeb ? <String, dynamic>{'managed': false} : await bkAccountAuth({'op': 'context'});
    if (requestGeneration != _requestGeneration) {
      throw RequestException(0, 'The account or server changed');
    }
    if (auth['managed'] == true) {
      final nativeGeneration = auth['generation'];
      if (nativeGeneration is! int || auth['audience'] != url.replaceFirst(RegExp(r'/+$'), '')) {
        throw RequestException(0, 'The account or server changed');
      }
      _pendingNativeGeneration = nativeGeneration;
      final result = await bkAccountAuth({
        'op': 'login', 'generation': nativeGeneration, 'body': loginRequest.toJson(),
      });
      if (requestGeneration != _requestGeneration) {
        throw RequestException(0, 'The account or server changed');
      }
      final data = result['body'];
      if (result['status_code'] != 200 || data is! Map<String, dynamic> || data.containsKey('error')) {
        throw RequestException(result['status_code'] is int ? result['status_code'] : 0,
            data is Map && data['error'] is String ? data['error'] : 'The account request failed');
      }
      final response = LoginResponse.fromJson(data);
      _managedResponses[response] = result['generation'] as int;
      _responseRequests[response] = requestGeneration;
      _responseOrigins[response] = auth['audience'] as String;
      if (data['user'] is Map<String, dynamic>) {
        final user = data['user'] as Map<String, dynamic>;
        _responseUsers[response] = {for (final key in ['id', 'name', 'display_name', 'avatar', 'status', 'is_admin'])
          if (user.containsKey(key)) key: user[key]};
      }
      return response;
    }
    final officialBody = loginRequest.toJson();
    officialBody['id'] ??= await bind.mainGetMyId();
    officialBody['uuid'] ??= await bind.mainGetUuid();
    if (requestGeneration != _requestGeneration ||
        (await bind.mainGetApiServer()) != url) {
      throw RequestException(0, 'The account or server changed');
    }
    final resp = await http.post(Uri.parse('$url/api/login'),
        body: jsonEncode(officialBody));
    if (requestGeneration != _requestGeneration ||
        (await bind.mainGetApiServer()) != url) {
      throw RequestException(0, 'The account or server changed');
    }

    final Map<String, dynamic> body;
    try {
      body = jsonDecode(decode_http_response(resp));
    } catch (e) {
      debugPrint("login: jsonDecode resp body failed: ${e.toString()}");
      if (resp.statusCode != 200) {
        BotToast.showText(
            contentColor: Colors.red, text: 'HTTP ${resp.statusCode}');
      }
      rethrow;
    }
    if (resp.statusCode != 200) {
      throw RequestException(resp.statusCode, body['error'] ?? '');
    }
    if (body['error'] != null) {
      throw RequestException(0, body['error']);
    }

    return getLoginResponseFromAuthBody(body);
  }

  void cancelPendingLogin() {
    _requestGeneration++;
    final generation = _pendingNativeGeneration;
    _pendingNativeGeneration = null;
    if (generation != null) {
      bkAccountAuth({'op': 'cancel_login', 'generation': generation}).catchError(
          (_) => <String, dynamic>{});
    }
  }

  Future<void> storeLoginResponse(LoginResponse response) async {
    final token = response.access_token;
    if (token == null) return;
    final generation = _managedResponses[response];
    if (generation != null) {
      if (_responseRequests[response] != _requestGeneration) {
        throw RequestException(0, 'The account or server changed');
      }
      final checked = await bkAccountAuth({
        'op': 'commit_login', 'generation': generation, 'token': token,
        'audience': _responseOrigins[response], 'user': _responseUsers[response] ?? {},
      });
      if (_responseRequests[response] != _requestGeneration) {
        if (checked['current'] == true) {
          await bkAccountAuth({'op': 'begin_logout', 'token': token,
            'audience': _responseOrigins[response], 'generation': checked['generation']});
        }
        throw RequestException(0, 'The account or server changed');
      }
      if (checked['current'] != true) {
        throw RequestException(0, 'The account or server changed');
      }
      _pendingNativeGeneration = null;
      if (response.user != null) _parseAndUpdateUser(response.user!, persist: false);
      return;
    }
    await bind.mainSetLocalOption(key: 'access_token', value: token);
    await bind.mainSetLocalOption(key: 'user_info', value: jsonEncode(response.user ?? {}));
  }

  LoginResponse getLoginResponseFromAuthBody(Map<String, dynamic> body) {
    final LoginResponse loginResponse;
    try {
      loginResponse = LoginResponse.fromJson(body);
    } catch (e) {
      debugPrint("login: jsonDecode LoginResponse failed: ${e.toString()}");
      rethrow;
    }

    final isLogInDone = loginResponse.type == HttpType.kAuthResTypeToken &&
        loginResponse.access_token != null;
    if (isLogInDone && loginResponse.user != null) {
      _parseAndUpdateUser(loginResponse.user!);
    }

    return loginResponse;
  }

  /// Throws on network failures, non-success responses, and invalid response
  /// data. Returns an empty list when no API server is configured or a
  /// successful response contains no third-party login options.
  static Future<List<dynamic>> queryOidcLoginOptions() async {
    final url = await bind.mainGetApiServer();
    if (url.trim().isEmpty) return [];
    final resp = await http.get(Uri.parse('$url/api/login-options'));
    const successStatusCodeStart = 200;
    const successStatusCodeEnd = 300;
    if (resp.statusCode < successStatusCodeStart ||
        resp.statusCode >= successStatusCodeEnd) {
      throw RequestException(
          resp.statusCode, resp.reasonPhrase ?? 'Request failed');
    }
    final List<String> ops = [];
    for (final item in jsonDecode(resp.body)) {
      ops.add(item as String);
    }
    for (final item in ops) {
      if (item.startsWith('common-oidc/')) {
        return jsonDecode(item.substring('common-oidc/'.length));
      }
    }
    return ops
        .where((item) => item.startsWith('oidc/'))
        .map((item) => {'name': item.substring('oidc/'.length)})
        .toList();
  }
}
