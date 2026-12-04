import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:bot_toast/bot_toast.dart';
import 'package:get/get.dart';

import '../../common/bk_account_connection_flow.dart';
import '../../models/peer_model.dart';
import '../../models/state_model.dart';
import '../../consts.dart';
import '../../common/formatter/id_formatter.dart';
import '../../desktop/widgets/popup_menu.dart';
import 'peer_card.dart';

import '../../common.dart';
import '../../common/bk_remote_account_client.dart';
import '../../common/bk_remote_account_v2.dart';
import '../../common/bk_remote_device_time.dart';
import '../../common/bk_remote_device_capabilities.dart';
import '../../common/bk_remote_native_presence.dart';
import '../../models/bk_remote_model.dart';
import '../../models/platform_model.dart';
import '../../models/user_model.dart';
import '../widgets/login.dart';
import 'bk_offline_recovery_page.dart';

/// Matches the native peer-tab strip without adding a persisted native tab index.
class BkRemoteDevicesTabButton extends StatelessWidget {
  const BkRemoteDevicesTabButton({
    super.key,
    required this.label,
    required this.selected,
    required this.selectedColor,
    required this.unselectedColor,
    required this.onTap,
  });

  final String label;
  final bool selected;
  final Color? selectedColor;
  final Color? unselectedColor;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final color = (selected ? selectedColor : unselectedColor) ??
        Theme.of(context).colorScheme.onSurface;
    return Semantics(
      button: true,
      selected: selected,
      child: Tooltip(
        message: label,
        child: InkWell(
          key: const ValueKey('bk-my-devices-tab'),
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4),
            child: Container(
              decoration: selected
                  ? BoxDecoration(
                      border:
                          Border(bottom: BorderSide(width: 2, color: color)))
                  : null,
              padding: const EdgeInsets.symmetric(horizontal: 4),
              child: Icon(Icons.devices_outlined, color: color),
            ),
          ),
        ),
      ),
    );
  }
}

class BkRemoteDevicesPage extends StatefulWidget {
  const BkRemoteDevicesPage({super.key, this.embedded = false});
  final bool embedded;

  @override
  State<BkRemoteDevicesPage> createState() => _BkRemoteDevicesPageState();
}

class _BkRemoteDevicesPageState extends State<BkRemoteDevicesPage>
    with WidgetsBindingObserver {
  List<Map<String, dynamic>> _devices = [];
  bool _busy = false;
  bool _cached = false;
  String _error = '';
  String _origin = '';
  String _deviceId = '';
  DateTime? _lastSync;
  String _listToken = '';
  int? _listGeneration;
  int? _listUserId;
  int _accountRevision = 0;
  String _search = '';
  String _group = '';
  String? _connectRequestId;
  String _connectionPhase = '';
  int? _connectionSeconds;
  bool _pollingConnection = false;
  bool _connectionDispatched = false;
  StreamSubscription<String>? _accountSubscription;
  bool _refreshAfterOperation = false;
  String _backgroundState = 'unknown';
  Timer? _connectionTimer;
  bool _foreground = true;
  bool _detailsOpen = false;
  bool get _permissionsCached =>
      _cached || _listToken != bind.mainGetLocalOption(key: 'access_token');
  int _page = 0;
  static const _pageSize = BkNativePresenceController.maxPeers;
  late final BkNativePresenceController _nativePresence;
  Timer? _nativeTimer;
  Timer? _accountTimer;

  List<Map<String, dynamic>> get _filteredDevices => _devices.where((device) {
        final info = device['info'] is Map ? device['info'] as Map : const {};
        final searchable = [
          device['name'],
          info['device_name'],
          info['os'],
          device['id'],
          device['native_id']
        ].join(' ').toLowerCase();
        return (_group.isEmpty || device['device_group_name'] == _group) &&
            searchable.contains(_search.trim().toLowerCase());
      }).toList();

  List<Map<String, dynamic>> get _visibleDevices =>
      _filteredDevices.skip(_page * _pageSize).take(_pageSize).toList();

  bool get _canPoll =>
      mounted &&
      _foreground &&
      (_detailsOpen || (ModalRoute.of(context)?.isCurrent ?? true));

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _foreground = state == AppLifecycleState.resumed;
    if (_foreground && mounted) _refresh();
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _nativePresence = BkNativePresenceController(
        bridge: (key) => bind.mainGetCommon(key: key));
    _nativePresence.addListener(_presenceChanged);
    _accountSubscription = gFFI.userModel.userName.listen((_) {
      if (!mounted) return;
      _accountRevision++;
      _cancelConnection();
      _nativePresence.reset();
      setState(() {
        _devices = [];
        _listToken = '';
        _listGeneration = null;
        _listUserId = null;
        _deviceId = '';
        _lastSync = null;
        _cached = false;
        _error = '';
        _connectionPhase = '';
        _page = 0;
        _group = '';
      });
      if (gFFI.userModel.isLogin) {
        if (_busy) {
          _refreshAfterOperation = true;
        } else {
          _refresh();
        }
      }
    });
    _refresh();
    _nativeTimer =
        Timer.periodic(const Duration(seconds: 15), (_) => _refreshNative());
    _accountTimer = Timer.periodic(const Duration(seconds: 60), (_) {
      if (_canPoll && gFFI.userModel.isLogin) _refresh();
    });
  }

  void _presenceChanged() {
    if (mounted) setState(() {});
  }

  Future<void> _refreshNative() async {
    if (!_canPoll) return;
    final token = _listToken;
    final origin = _origin;
    final revision = _accountRevision;
    if (_cached || token.isEmpty || origin.isEmpty || _devices.isEmpty) {
      _nativePresence.reset();
      return;
    }
    String actualOrigin;
    try {
      actualOrigin =
          (await bind.mainGetApiServer()).replaceFirst(RegExp(r'/+$'), '');
    } catch (_) {
      if (mounted) _nativePresence.reset();
      return;
    }
    if (!mounted ||
        revision != _accountRevision ||
        token != _listToken ||
        origin != _origin) return;
    if (token != bind.mainGetLocalOption(key: 'access_token') ||
        origin != actualOrigin) {
      _nativePresence.reset();
      setState(() {
        _devices = [];
        _listToken = '';
        _listGeneration = null;
        _listUserId = null;
        _group = '';
        _cached = true;
        _error = translate('The account or server changed');
      });
      return;
    }
    await _nativePresence.refresh(
        _visibleDevices
            .map((device) => device['native_id'].toString())
            .toList(),
        accountOrigin: origin);
    if (!mounted ||
        revision != _accountRevision ||
        token != _listToken ||
        origin != _origin) return;
    if (token != bind.mainGetLocalOption(key: 'access_token')) {
      _nativePresence.reset();
    }
  }

  void _changePage(int page) {
    if (_busy) return;
    setState(() => _page = page);
    _refreshNative();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _accountSubscription?.cancel();
    // Switching tabs must not terminate an already dispatched native session.
    // The native session remains subject to revocation/logout checks.
    if (_connectionDispatched) {
      _connectRequestId = null;
      _connectionTimer?.cancel();
    } else {
      _cancelConnection();
    }
    _nativeTimer?.cancel();
    _accountTimer?.cancel();
    _nativePresence.removeListener(_presenceChanged);
    _nativePresence.dispose();
    super.dispose();
  }

  void _finishOperation() {
    if (!mounted) return;
    setState(() => _busy = false);
    if (_refreshAfterOperation) {
      _refreshAfterOperation = false;
      _refresh();
    }
  }

  Future<void> _refresh() async {
    if (_busy || !gFFI.userModel.isLogin) return;
    final revision = _accountRevision;
    final initialToken = bind.mainGetLocalOption(key: 'access_token');
    bool current() =>
        mounted &&
        revision == _accountRevision &&
        initialToken == bind.mainGetLocalOption(key: 'access_token') &&
        gFFI.userModel.isLogin;
    setState(() {
      _busy = true;
      _error = '';
    });
    BkRemoteAccountClientV2? account;
    try {
      account = await openBkRemoteAccount();
      final devices = await account.devices();
      await account.checkSession();
      final now = DateTime.now();
      await saveBkDeviceCache(account, devices, now);
      await account.checkSession();
      if (!current()) return;
      if (_listToken != account.token || _origin != account.origin) {
        _nativePresence.reset();
      }
      setState(() {
        _devices = devices;
        if (!_devices.any((device) => device['device_group_name'] == _group))
          _group = '';
        _page = _page
            .clamp(
                0,
                _filteredDevices.isEmpty
                    ? 0
                    : (_filteredDevices.length - 1) ~/ _pageSize)
            .toInt();
        _listToken = account!.token;
        _listGeneration = account.accountContext['session_generation'] as int?;
        _listUserId = account.accountContext['account_user_id'] as int?;
        _origin = account.origin;
        _deviceId = account.accountContext['local_device_id']?.toString() ?? '';
        _lastSync = now;
        _cached = false;
      });
      _refreshNative();
      _refreshBackground();
    } catch (error) {
      if (!current()) return;
      String origin = '';
      try {
        origin =
            (await bind.mainGetApiServer()).replaceFirst(RegExp(r'/+$'), '');
      } catch (_) {
        // An unverified origin cannot display another service's cache.
      }
      if (!current()) return;
      final userId = UserModel.getLocalUserInfo()?['id'];
      final domain = bind.mainGetLocalOption(key: 'bk-account-session-domain');
      final boundOrigin =
          bind.mainGetLocalOption(key: 'bk-account-session-origin');
      var devices = <Map<String, dynamic>>[];
      DateTime? synced;
      if (userId is int &&
          userId > 0 &&
          domain.isNotEmpty &&
          boundOrigin == origin &&
          bind.mainGetLocalOption(key: 'access_token').isNotEmpty &&
          !(error is BkRemoteAccountError && error.status == 401)) {
        try {
          final raw = bind.mainGetLocalOption(
              key: bkRemoteCacheKey(origin, domain, userId));
          if (raw.isNotEmpty) {
            final cache = jsonDecode(raw);
            devices = (cache['devices'] as List).cast<Map<String, dynamic>>();
            synced =
                DateTime.tryParse(cache['synced_at'].toString())?.toLocal();
          }
        } catch (_) {
          devices = [];
        }
      }
      if (!current()) return;
      _nativePresence.reset();
      setState(() {
        _devices = devices;
        _page = 0;
        if (!_devices.any((device) => device['device_group_name'] == _group)) {
          _group = '';
        }
        _listToken = '';
        _listGeneration = null;
        _listUserId = null;
        _origin = origin;
        _deviceId = '';
        _lastSync = synced;
        _cached = true;
        _error = _safeMessage(error);
      });
    } finally {
      account?.close();
      _finishOperation();
    }
  }

  String _safeMessage(Object error) => translate(error is BkRemoteAccountError
      ? error.message
      : 'The team device request failed');

  Future<void> _operate(
      Future<void> Function(BkRemoteAccountClientV2) operation) async {
    if (_busy) return;
    final revision = _accountRevision;
    setState(() {
      _busy = true;
      _error = '';
    });
    BkRemoteAccountClientV2? account;
    try {
      account = await openBkRemoteAccount();
      if (!mounted || revision != _accountRevision) return;
      await operation(account);
    } catch (error) {
      if (mounted && revision == _accountRevision) {
        setState(() {
          _error = _safeMessage(error);
          if (error is BkRemoteAccountError && error.status == 401) {
            _devices = [];
            _listToken = '';
            _nativePresence.reset();
            _deviceId = '';
            _lastSync = null;
            _cached = false;
          }
        });
      }
    } finally {
      account?.close();
      _finishOperation();
    }
  }

  Future<void> _enroll({String? recoverDeviceId}) async {
    var succeeded = false;
    await _operate((account) async {
      await account.enroll(recoverDeviceId: recoverDeviceId);
      succeeded = true;
      await UserModel.updateOtherModels();
    });
    if (succeeded && mounted) await _refresh();
  }

  Future<void> _registerNew() async {
    final approved = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
              title: Text(translate('Register as a new device')),
              content: Text(translate(
                  'Create a new product device identity after reinstalling. Previous ownership and member access are not inherited. A trusted native registration and possession proof are still required.')),
              actions: [
                TextButton(
                    onPressed: () => Navigator.pop(context, false),
                    child: Text(translate('Cancel'))),
                FilledButton(
                    onPressed: () => Navigator.pop(context, true),
                    child: Text(translate('Confirm'))),
              ],
            ));
    if (approved != true || !mounted) return;
    await _operate((account) => account.enrollDevice(operation: 'new_device'));
    if (mounted) await _refresh();
  }

  Future<void> _renewBackground() async {
    final approved = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
              title: Text(translate('Authorize background registration again')),
              content: Text(translate(
                  'Verify this device again with your current owner account. Previous background credentials and saved account shortcuts for this device will expire.')),
              actions: [
                TextButton(
                    onPressed: () => Navigator.pop(context, false),
                    child: Text(translate('Cancel'))),
                FilledButton(
                    onPressed: () => Navigator.pop(context, true),
                    child: Text(translate('Confirm'))),
              ],
            ));
    if (approved == true && mounted) await _enroll(recoverDeviceId: _deviceId);
  }

  Future<void> _refreshBackground() async {
    if (_deviceId.isEmpty) return;
    try {
      final result = await bkRemoteNative({'op': 'device_session_status'});
      if (mounted)
        setState(
            () => _backgroundState = (result['state'] ?? 'unknown').toString());
    } catch (_) {
      if (mounted) setState(() => _backgroundState = 'service_unavailable');
    }
  }

  Future<void> _pollConnection() async {
    final request = _connectRequestId;
    if (request == null || _pollingConnection) return;
    _pollingConnection = true;
    try {
      final status =
          await bkAccountConnection({'op': 'status', 'request_id': request});
      if (!mounted || _connectRequestId != request) return;
      final phase = status['phase']?.toString() ?? '';
      setState(() {
        _connectionPhase = phase;
        final milliseconds = status[phase == 'account_authorization'
            ? 'remaining_route_ms'
            : 'remaining_native_ms'];
        _connectionSeconds =
            (phase == 'account_authorization' || phase == 'native_network') &&
                    milliseconds is num
                ? (milliseconds / 1000).ceil()
                : null;
        if (phase == 'authenticated' || phase == 'canceled') {
          if (phase == 'authenticated') _connectionPhase = '';
          _connectRequestId = null;
          _connectionTimer?.cancel();
        }
      });
    } catch (_) {
      if (mounted && _connectRequestId == request && !_busy) {
        // A missing/closed status record must not cancel a native session.
        _connectRequestId = null;
        _connectionTimer?.cancel();
        setState(() {
          _connectionPhase = '';
          _connectionSeconds = null;
          _error = translate('Account connection must be verified again');
        });
      }
    } finally {
      _pollingConnection = false;
    }
  }

  String _phaseLabel() => translate(const {
        'account_authorization': 'Verifying account access',
        'native_network': 'Connecting to the verified device',
        'local_input': 'Waiting for your authentication input',
        'target_approval': 'Waiting for authorization at the target device',
        'authenticated': 'Connected',
        'canceled': 'Connection canceled',
      }[_connectionPhase] ??
      'Unknown');

  String _backgroundLabel() => translate(const {
        'active': 'Background device registration is active',
        'not_enrolled': 'This device has no background enrollment',
        'service_stopped': 'Receiving service is stopped',
        'service_not_running': 'Receiving service is not running',
        'service_unavailable':
            'Receiving service is unavailable; background registration is unconfirmed',
        'foreground_only':
            'Foreground only; system service standby is not active',
        'pending_validation':
            'Background registration is awaiting online verification',
        'authorization_required': 'Background device authorization is required',
        'storage_unavailable':
            'Background device secure storage is unavailable',
        'waiting_for_device_owner': 'Waiting for the active device service',
      }[_backgroundState] ??
      'Background device state is unknown');

  void _cancelConnection() {
    final request = _connectRequestId;
    _connectRequestId = null;
    _connectionDispatched = false;
    _connectionTimer?.cancel();
    _connectionSeconds = null;
    if (request != null) {
      bkAccountConnection({'op': 'cancel', 'request_id': request})
          .catchError((_) => <String, dynamic>{});
    }
  }

  String? _deviceBlocker(Map<String, dynamic> device) => bkAccountDeviceBlocker(
        signedIn: gFFI.userModel.isLogin,
        busy: _busy,
        connecting: _connectRequestId != null,
        cached: _cached,
        sessionMatches: _listToken.isNotEmpty &&
            _listGeneration != null &&
            _listUserId != null &&
            _listToken == bind.mainGetLocalOption(key: 'access_token') &&
            _devices.any((current) => identical(current, device)),
        active: device['state'] == 'active',
        deviceId: device['id']?.toString() ?? '',
        localDeviceId: _deviceId,
      );

  Future<void> _connectDevice(Map<String, dynamic> device) async {
    if (!_devices.any((current) => identical(current, device))) {
      BotToast.showText(
          text: translate('Device state changed; refresh and try again'));
      return;
    }
    final blocker = _deviceBlocker(device);
    if (blocker != null) {
      BotToast.showText(text: translate(blocker));
      if (!_busy &&
          _connectRequestId == null &&
          gFFI.userModel.isLogin &&
          _permissionsCached) {
        await _refresh();
      }
      return;
    }
    final id = device['id'].toString();
    final token = _listToken;
    final origin = _origin;
    final domain = device['service_domain_id'];
    final generation = _listGeneration;
    final userId = _listUserId;
    final request = bkRemoteRequestId();
    setState(() {
      _connectRequestId = request;
      _connectionDispatched = false;
      _connectionPhase = 'account_authorization';
      _connectionSeconds = null;
    });
    var launched = false;
    try {
      await _operate((account) async {
        if (account.token != token ||
            account.origin != origin ||
            account.accountContext['session_generation'] != generation ||
            account.accountContext['account_user_id'] != userId) {
          throw const BkRemoteAccountError('The account or server changed');
        }
        launched = await runBkAccountConnection(
          requestId: request,
          negotiate: () async {
            await account.negotiate();
            if (account.serviceDomain != domain) {
              throw const BkRemoteAccountError('The account or server changed');
            }
          },
          prepare: () => bkAccountConnection({
            'op': 'prepare',
            'request_id': request,
            'service_domain_id': account.serviceDomain,
            'device_id': id,
          }),
          verifySession: account.checkSession,
          isCurrent: () => mounted && _connectRequestId == request,
          launch: (nativeId, method) async {
            await connect(context, nativeId,
                loginMethod: method,
                shouldContinue: () => mounted && _connectRequestId == request);
            if (mounted && _connectRequestId == request) {
              _connectionDispatched = true;
            }
          },
        );
      });
    } finally {
      if (mounted && _connectRequestId == request) {
        if (!launched) {
          _cancelConnection();
          setState(() => _connectionPhase = _error.isEmpty ? 'canceled' : '');
          if (_error.isNotEmpty) BotToast.showText(text: _error);
        } else {
          // The native prepare operation has now registered a real ticket.
          // Polling earlier can observe a missing request and cancel it.
          _connectionTimer = Timer.periodic(
              const Duration(milliseconds: 500), (_) => _pollConnection());
          _pollConnection();
        }
      }
    }
  }

  Future<void> _revoke(Map<String, dynamic> device) async {
    final approved = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate('Pause device account access')),
        content: Text(translate(
            'This pauses account access and background registration. Ownership and member decisions are retained. The native password and service are unchanged.')),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(translate('Cancel'))),
          FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(translate('Confirm'))),
        ],
      ),
    );
    if (approved != true || !mounted) return;
    var succeeded = false;
    await _operate((account) async {
      await account.revoke(device['id'].toString());
      succeeded = true;
    });
    if (succeeded && mounted) await _refresh();
  }

  Future<void> _release(Map<String, dynamic> device) async {
    final approved = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate('Release device ownership')),
        content: Text(translate(
            'This releases team ownership. Another account must prove possession of this device before registering it. The local password and remote service remain unchanged.')),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(translate('Cancel'))),
          FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(translate('Confirm'))),
        ],
      ),
    );
    if (approved != true || !mounted) return;
    var succeeded = false;
    await _operate((account) async {
      await account.release(device['id'].toString());
      succeeded = true;
    });
    if (succeeded && mounted) await _refresh();
  }

  Future<void> _grant(Map<String, dynamic> device) async {
    final controller = TextEditingController();
    final selection = await showDialog<Map<String, dynamic>>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate('Manage member access')),
        content: TextField(
          controller: controller,
          keyboardType: TextInputType.number,
          decoration:
              InputDecoration(labelText: translate('Member account ID')),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(translate('Cancel'))),
          for (final revoke in [true, false])
            TextButton(
                onPressed: () {
                  final userId = int.tryParse(controller.text.trim());
                  if (userId != null && userId > 0) {
                    Navigator.pop(
                        context, {'user_id': userId, 'revoke': revoke});
                  }
                },
                child:
                    Text(translate(revoke ? 'Revoke access' : 'Grant access'))),
        ],
      ),
    );
    controller.dispose();
    if (selection == null || !mounted) return;
    await _operate((account) => account.grant(
          device['id'].toString(),
          selection['user_id'] as int,
          revoke: selection['revoke'] as bool,
        ));
  }

  Future<void> _recover() async {
    final controller = TextEditingController();
    final approval = TextEditingController();
    final selected = await showDialog<Map<String, String>>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate('Recover a reinstalled device')),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          Text(translate(
              'A changed device key requires an administrator approval based on independent verification. Previous ownership alone is insufficient.')),
          TextField(
              controller: controller,
              decoration:
                  InputDecoration(labelText: translate('Product device ID'))),
          TextField(
              controller: approval,
              decoration: InputDecoration(
                  labelText: translate('Administrator recovery approval ID'))),
        ]),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(translate('Cancel'))),
          FilledButton(
              onPressed: () {
                if (controller.text.trim().isNotEmpty &&
                    approval.text.trim().isNotEmpty) {
                  Navigator.pop(context, {
                    'id': controller.text.trim(),
                    'approval': approval.text.trim()
                  });
                }
              },
              child: Text(translate('Confirm'))),
        ],
      ),
    );
    controller.dispose();
    approval.dispose();
    if (selected == null || !mounted) return;
    await _operate((account) => account.enrollDevice(
        deviceId: selected['id'],
        operation: 'recover',
        recoveryApprovalId: selected['approval']!));
    if (mounted) await _refresh();
  }

  Future<void> _accountDetails() async {
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate('My devices')),
        content: SingleChildScrollView(
          child: SelectableText([
            translate(
                'Team access does not share device passwords. First connections use the target device password.'),
            if (_origin.isNotEmpty) _origin,
            if (_deviceId.isNotEmpty) _backgroundLabel(),
            if (_lastSync != null)
              translate('Last synchronized') +
                  ': ' +
                  formatBkRemoteDeviceTime(_lastSync),
            translate(
                'Native online status confirms registration, not screen capture or input permission.'),
          ].join('\n\n')),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(translate('Close'))),
        ],
      ),
    );
  }

  Widget _managementMenu() {
    final signedIn = gFFI.userModel.isLogin;
    return PopupMenuButton<String>(
      tooltip: translate('More'),
      icon: const Icon(Icons.more_vert),
      onSelected: (action) {
        if (!mounted) return;
        switch (action) {
          case 'enroll':
            _enroll();
            break;
          case 'new':
            _registerNew();
            break;
          case 'recover':
            _recover();
            break;
          case 'renew':
            _renewBackground();
            break;
          case 'offline':
            Navigator.of(context).push(MaterialPageRoute<void>(
                builder: (_) => const BkOfflineRecoveryPage()));
            break;
          case 'info':
            _accountDetails();
            break;
        }
      },
      itemBuilder: (_) => [
        if (signedIn) ...[
          PopupMenuItem(
              value: 'enroll',
              enabled: !_busy,
              child: Text(translate('Register this device'))),
          PopupMenuItem(
              value: 'new',
              enabled: !_busy,
              child: Text(translate('Register as a new device'))),
          PopupMenuItem(
              value: 'recover',
              enabled: !_busy,
              child: Text(translate('Recover a reinstalled device'))),
          if (!_permissionsCached &&
              _deviceId.isNotEmpty &&
              _devices.any((device) =>
                  device['id'] == _deviceId && device['can_manage'] == true))
            PopupMenuItem(
                value: 'renew',
                enabled: !_busy,
                child:
                    Text(translate('Authorize background registration again'))),
          const PopupMenuDivider(),
        ],
        PopupMenuItem(
            value: 'offline',
            enabled: !_busy,
            child: Text(translate('Offline device recovery'))),
        PopupMenuItem(value: 'info', child: Text(translate('Details'))),
      ],
    );
  }

  Widget _deviceCards() => Obx(() {
        final portrait = stateGlobal.isPortrait.isTrue;
        final type = peerCardUiType.value;
        final space = isDesktop ? 12.0 : 8.0;
        return LayoutBuilder(builder: (context, constraints) {
          final width =
              constraints.maxWidth < 220 ? constraints.maxWidth : 220.0;
          if (portrait || type == PeerUiType.list) {
            return Column(children: [
              for (final device in _visibleDevices)
                Padding(
                  padding: EdgeInsets.only(bottom: space / 2),
                  child: SizedBox(
                      height: portrait ? null : 45, child: _deviceCard(device)),
                ),
            ]);
          }
          return Wrap(
            spacing: space,
            runSpacing: space / 2,
            children: [
              for (final device in _visibleDevices)
                SizedBox(
                    width: width,
                    height: type == PeerUiType.grid ? 140 : 42,
                    child: _deviceCard(device)),
            ],
          );
        });
      });

  @override
  Widget build(BuildContext context) {
    final refreshButton = IconButton(
        onPressed: _busy ? null : _refresh,
        tooltip: translate('Refresh'),
        icon: const Icon(Icons.refresh));
    final content = ListView(
      padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 6),
      children: [
        Row(children: [
          Expanded(
              child: Text(translate('My devices'),
                  style: Theme.of(context).textTheme.titleMedium)),
          if (gFFI.userModel.isLogin) refreshButton,
          _managementMenu(),
        ]),
        if (!gFFI.userModel.isLogin)
          FilledButton.icon(
            onPressed: _busy
                ? null
                : () async {
                    await loginDialog();
                    if (mounted) await _refresh();
                  },
            icon: const Icon(Icons.login),
            label: Text(translate('Login')),
          ),
        if (_busy) const LinearProgressIndicator(),
        if (_connectionPhase.isNotEmpty)
          Text(_connectionSeconds == null
              ? _phaseLabel()
              : '${_phaseLabel()} · $_connectionSeconds ${translate('seconds remaining')}'),
        if (_connectRequestId != null)
          TextButton(
              onPressed: () {
                _cancelConnection();
                setState(() => _connectionPhase = 'canceled');
              },
              child: Text(translate('Cancel connection'))),
        const SizedBox(height: 12),
        if (gFFI.userModel.isLogin)
          TextField(
            decoration: InputDecoration(
                isDense: true,
                prefixIcon: const Icon(Icons.search, size: 18),
                labelText: translate('Search by device name or platform')),
            onChanged: (value) {
              setState(() {
                _search = value;
                _page = 0;
              });
              _refreshNative();
            },
          ),
        if (_devices.any((device) =>
            (device['device_group_name'] ?? '').toString().isNotEmpty))
          DropdownButton<String>(
            value: _group,
            isExpanded: true,
            items: [
              DropdownMenuItem(value: '', child: Text(translate('All groups'))),
              ..._devices
                  .map((device) =>
                      (device['device_group_name'] ?? '').toString())
                  .where((name) => name.isNotEmpty)
                  .toSet()
                  .map((name) =>
                      DropdownMenuItem(value: name, child: Text(name))),
            ],
            onChanged: (value) {
              setState(() {
                _group = value ?? '';
                _page = 0;
              });
              _refreshNative();
            },
          ),
        if (_error.isNotEmpty)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 12),
            child: Text(_error,
                style: TextStyle(color: Theme.of(context).colorScheme.error)),
          ),
        if (_cached && _devices.isNotEmpty)
          Text(translate(
              'Cached devices. Refresh succeeds before team connections are enabled.')),
        const SizedBox(height: 12),
        if (_filteredDevices.length > _pageSize)
          Row(mainAxisAlignment: MainAxisAlignment.center, children: [
            IconButton(
                onPressed:
                    _busy || _page == 0 ? null : () => _changePage(_page - 1),
                tooltip: translate('Previous page'),
                icon: const Icon(Icons.chevron_left)),
            Text(((_page * _pageSize) + 1).toString() +
                '-' +
                ((_page + 1) * _pageSize)
                    .clamp(0, _filteredDevices.length)
                    .toString() +
                ' / ' +
                _filteredDevices.length.toString()),
            IconButton(
                onPressed:
                    _busy || (_page + 1) * _pageSize >= _filteredDevices.length
                        ? null
                        : () => _changePage(_page + 1),
                tooltip: translate('Next page'),
                icon: const Icon(Icons.chevron_right)),
          ]),
        if (gFFI.userModel.isLogin &&
            _filteredDevices.isEmpty &&
            !_busy &&
            _error.isEmpty)
          Text(translate(
              'No authorized team devices. Register the target device from that device, or ask its owner to grant your account access.')),
        _deviceCards(),
      ],
    );
    if (widget.embedded) return content;
    return Scaffold(
      appBar: AppBar(title: Text(translate('My devices'))),
      body: content,
    );
  }

  Future<void> _rename(Map<String, dynamic> device) async {
    final controller =
        TextEditingController(text: (device['name'] ?? '').toString());
    final name = await showDialog<String>(
        context: context,
        builder: (context) => AlertDialog(
              title: Text(translate('Rename device')),
              content: TextField(
                  controller: controller,
                  maxLength: 80,
                  decoration:
                      InputDecoration(labelText: translate('Device name'))),
              actions: [
                TextButton(
                    onPressed: () => Navigator.pop(context),
                    child: Text(translate('Cancel'))),
                FilledButton(
                    onPressed: () {
                      if (controller.text.trim().isNotEmpty)
                        Navigator.pop(context, controller.text.trim());
                    },
                    child: Text(translate('Save'))),
              ],
            ));
    controller.dispose();
    if (name == null || !mounted) return;
    await _operate((account) => account.rename(device['id'].toString(), name));
    if (mounted) await _refresh();
  }

  Future<void> _details(Map<String, dynamic> selected) async {
    final id = selected['id'];
    _detailsOpen = true;
    final updates = Stream<int>.periodic(const Duration(seconds: 1), (tick) {
      if (tick % 15 == 14 && mounted && _foreground) _refresh();
      return tick;
    });
    try {
      await showDialog<void>(
          context: context,
          builder: (context) => StreamBuilder<int>(
                stream: updates,
                builder: (context, _) {
                  final device = mounted
                      ? _devices.where((entry) => entry['id'] == id).firstOrNull
                      : null;
                  final nativeId = device?['native_id']?.toString() ?? '';
                  final heartbeat = parseBkRemoteAccountTime(
                      device?['last_account_heartbeat']);
                  final heartbeatFresh = device != null &&
                      bkDeviceHeartbeatFresh(device,
                          cached: _permissionsCached, observedAt: _lastSync);
                  return AlertDialog(
                    title: Text(
                        (device?['name'] ?? selected['name'] ?? id).toString()),
                    content: SingleChildScrollView(
                        child: SelectableText(device == null
                            ? translate(
                                'Device registration or permission is required')
                            : [
                                translate('Product device ID') +
                                    ': ' +
                                    device['id'].toString(),
                                translate('Current native device ID') +
                                    ': ' +
                                    nativeId,
                                translate('Owner') +
                                    ': ' +
                                    (device['user_name'] ??
                                            device['owner_user_id'] ??
                                            '')
                                        .toString(),
                                translate('Registration state') +
                                    ': ' +
                                    translate((device['state'] ?? 'Unknown')
                                        .toString()),
                                translate('Account heartbeat') +
                                    ': ' +
                                    translate(
                                        heartbeatFresh ? 'Fresh' : 'Unknown'),
                                translate('Last account heartbeat') +
                                    ': ' +
                                    formatBkRemoteDeviceTime(heartbeat),
                                for (final field in const {
                                  'screen_permission':
                                      'Screen capture permission',
                                  'input_permission': 'Remote input permission',
                                  'file_permission': 'File access permission'
                                }.entries)
                                  translate(field.value) +
                                      ': ' +
                                      _permissionLabel(device, field.key),
                                translate('Last query attempt') +
                                    ': ' +
                                    formatBkRemoteDeviceTime(_nativePresence
                                        .attemptedAtFor(nativeId)),
                                translate('Last verified here') +
                                    ': ' +
                                    formatBkRemoteDeviceTime(_nativePresence
                                        .observedAtFor(nativeId)),
                                translate('Last seen online here') +
                                    ': ' +
                                    formatBkRemoteDeviceTime(_nativePresence
                                        .lastOnlineAtFor(nativeId)),
                                translate(
                                    'Native online status confirms registration, not screen capture or input permission.'),
                              ].join('\n\n'))),
                    actions: [
                      TextButton(
                          onPressed: () => Navigator.pop(context),
                          child: Text(translate('Close')))
                    ],
                  );
                },
              ));
    } finally {
      _detailsOpen = false;
    }
  }

  String _permissionLabel(Map<String, dynamic> device, String field) =>
      translate(const {
        'granted': 'Granted',
        'denied': 'Denied',
        'unknown': 'Unknown'
      }[bkDevicePermission(device, field,
          cached: _permissionsCached, observedAt: _lastSync)]!);

  Widget _deviceCard(Map<String, dynamic> device) {
    final id = device['id'].toString();
    final nativeId = device['native_id'].toString();
    final info = device['info'] is Map ? device['info'] as Map : const {};
    final name = (device['name'] ?? info['device_name'] ?? '').toString();
    final group = (device['device_group_name'] ?? '').toString();
    final nativeState = _permissionsCached
        ? BkNativeRegistrationState.unknown
        : _nativePresence.stateFor(nativeId);
    final online = switch (nativeState) {
      BkNativeRegistrationState.online => true,
      BkNativeRegistrationState.offline => false,
      BkNativeRegistrationState.unknown => null,
    };
    final platform = switch ((info['os'] ?? '').toString().toLowerCase()) {
      'windows' => kPeerPlatformWindows,
      'android' => kPeerPlatformAndroid,
      'linux' => kPeerPlatformLinux,
      'mac' || 'macos' || 'mac os' => kPeerPlatformMacOS,
      _ => '',
    };
    final active = device['state'] == 'active';
    final status = [
      translate(online == null
          ? 'Unknown'
          : online
              ? 'Online'
              : 'Offline'),
      if (nativeId.isNotEmpty) formatID(nativeId),
      if (group.isNotEmpty) group,
      if (id == _deviceId) translate('This device'),
      if (!active)
        translate('Account access is paused or requires verification'),
      if (['screen_permission', 'input_permission'].any((field) =>
          bkDevicePermission(device, field,
              cached: _permissionsCached, observedAt: _lastSync) ==
          'denied'))
        translate('Authorization is required at the target device'),
    ].join(' ? ');
    final peer = Peer.fromJson({
      'id': nativeId,
      'alias':
          name.isEmpty ? (nativeId.isEmpty ? id : formatID(nativeId)) : name,
      'hostname': status,
      'platform': platform,
    });
    MenuEntryButton<String> action(String label, VoidCallback run) =>
        MenuEntryButton<String>(
          childBuilder: (style) => Text(translate(label), style: style),
          proc: run,
          dismissOnClicked: true,
        );
    return BkManagedPeerCard(
      key: ValueKey('bk-device-$id'),
      peer: peer,
      online: online,
      onConnect: () => _connectDevice(device),
      menuItems: () => [
        action('Connect', () => _connectDevice(device)),
        action('Details', () => _details(device)),
        if (device['can_manage'] == true && !_busy && !_permissionsCached) ...[
          MenuEntryDivider<String>(),
          action('Rename device', () => _rename(device)),
          action('Manage member access', () => _grant(device)),
          if (active)
            action('Pause device account access', () => _revoke(device))
          else
            action('Restore this device account access',
                () => _enroll(recoverDeviceId: id)),
          action('Release device ownership', () => _release(device)),
        ],
      ],
    );
  }
}
