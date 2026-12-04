import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../common.dart';
import '../../mobile/widgets/dialog.dart' show showServerSettings;
import '../../models/bk_remote_model.dart';
import '../../models/platform_model.dart';
import '../bk_remote_profiles.dart';
import '../bk_remote_account_client.dart';

class BkRemoteProfilesPage extends StatefulWidget {
  const BkRemoteProfilesPage({super.key});

  @override
  State<BkRemoteProfilesPage> createState() => _BkRemoteProfilesPageState();
}

class _BkRemoteProfilesPageState extends State<BkRemoteProfilesPage> {
  late final BkProfileController _controller;
  Map<String, dynamic>? _state;
  String _selected = 'bk';
  String? _message;
  bool _busy = false;
  Timer? _timer;
  static const _labels = {
    'bk': 'BK Remote self-hosted server',
    'official': 'Official public servers',
    'manual': 'Manual self-hosted server',
  };

  @override
  void initState() {
    super.initState();
    _controller = BkProfileController(
      request: bkRemoteNative,
      restartAndroid: () async =>
          await platformFFI.invokeMethod('restart_bk_profile') == true,
    );
    _load();
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final state = await _controller.load();
      if (!mounted) return;
      setState(() {
        _state = state;
        _selected = state['profile'] as String;
        if (state['result'] == 'rolled_back') {
          _message = translate('The previous server profile was restored');
        }
      });
    } catch (_) {
      if (mounted) {
        setState(() => _message =
            translate('The server profile selection could not be read'));
      }
    }
  }

  Future<void> _switch({bool recover = false}) async {
    final state = _state;
    if (state == null || _busy) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate(recover
            ? 'Restore the previous server profile'
            : 'Restart and switch server profile')),
        content: Text(translate(
            'Switching ends all current sessions and restarts the application and its service. Each profile keeps its own account, device identity, passwords and connection history. Android screen capture must be authorized again. Windows requires administrator approval.')),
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
    if (confirmed != true || !mounted) return;
    setState(() {
      _busy = true;
      _message = null;
    });
    // Keep the current account alive until the native selection actually changes.
    // Native origin/identity checks reject old-profile requests after that change.
    try {
      final restart = await _controller
          .switchTo(_selected, state['generation'] as int, recover: recover);
      if (!mounted) return;
      setState(() {
        _message = translate(restart == 'none'
            ? 'This server profile is already active'
            : 'Restarting to activate the server profile');
        _busy = restart != 'none';
      });
      if (restart == 'automatic') {
        var ticks = 0;
        _timer?.cancel();
        _timer = Timer.periodic(const Duration(seconds: 2), (_) async {
          ticks++;
          await _load();
          if (ticks >= 45 && mounted) {
            _timer?.cancel();
            setState(() {
              _busy = false;
              _message = translate(
                  'The switch did not complete. Refresh to inspect the active profile or restore the previous profile.');
            });
          }
        });
      }
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _message = error is StateError
            ? translate(error.message)
            : error is BkRemoteAccountError
                ? translate(error.message)
                : translate('The server profile switch failed');
      });
      await _load();
    }
  }

  ServerConfig _config(Map<String, dynamic> state) => ServerConfig(
      idServer: state['rendezvous'] as String?,
      relayServer: state['relay'] as String?,
      apiServer: state['api'] as String?,
      key: state['public_key'] as String?);

  String _error(Object error) => translate(error is BkRemoteAccountError
      ? error.message
      : error is StateError
          ? error.message
          : 'Invalid server configuration');

  Future<void> _applyRoutes(
      Map<String, dynamic> before, ServerConfig value) async {
    if (_busy || !mounted) return;
    setState(() {
      _busy = true;
      _message = null;
    });
    try {
      final after = await _controller.applyBkRoutes(
          before, value.apiServer, value.relayServer);
      if (before['api'] != after['api']) {
        // Native already invalidated the old account; refresh only its UI view.
        await gFFI.userModel.reset(resetOther: true);
      }
      if (!mounted) return;
      setState(() {
        _state = after;
        _message = translate('Server configuration saved');
      });
    } catch (error) {
      if (mounted) setState(() => _message = _error(error));
      await _load();
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _editBk({bool restore = false, bool import = false}) async {
    final before = _state;
    if (before == null || _busy) return;
    final current = _config(before);
    ServerConfig proposed = current;
    try {
      if (restore) {
        final d = before['defaults'];
        if (d is! Map ||
            d['rendezvous'] != current.idServer ||
            d['key'] != current.key ||
            d['api'] is! String) {
          throw StateError(
              'The identity server and public key require a separate server profile');
        }
        proposed = ServerConfig(
            idServer: current.idServer,
            key: current.key,
            relayServer: d['relay'] as String?,
            apiServer: d['api'] as String?);
      } else if (import) {
        final raw = (await Clipboard.getData(Clipboard.kTextPlain))?.text ?? '';
        if (raw.isEmpty || raw.length > 8192) {
          throw StateError('Invalid server configuration');
        }
        proposed = ServerConfig.decode(raw);
        if (proposed.idServer != current.idServer ||
            proposed.key != current.key) {
          throw StateError(
              'The identity server and public key require a separate server profile');
        }
      }
    } catch (error) {
      if (mounted) setState(() => _message = _error(error));
      return;
    }
    if (!mounted) return;
    final api = TextEditingController(text: proposed.apiServer);
    final relay = TextEditingController(text: proposed.relayServer);
    final result = await showDialog<ServerConfig>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(translate(restore
            ? 'Restore default server configuration'
            : 'Edit server configuration')),
        content: SingleChildScrollView(
            child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
              Text(translate(
                  'Account and relay settings do not change the device ID. Changing the account server requires signing in and enrolling again.')),
              const SizedBox(height: 12),
              Text(translate('ID Server')),
              SelectableText(current.idServer),
              const SizedBox(height: 12),
              TextField(
                  controller: relay,
                  decoration: InputDecoration(
                      labelText: translate('Relay Server'),
                      hintText: translate('Automatic relay'))),
              const SizedBox(height: 12),
              TextField(
                  controller: api,
                  keyboardType: TextInputType.url,
                  decoration: InputDecoration(
                      labelText: translate('Team account server'),
                      hintText: 'https://')),
            ])),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(translate('Cancel'))),
          FilledButton(
              onPressed: () => Navigator.pop(
                  context,
                  ServerConfig(
                      idServer: current.idServer,
                      key: current.key,
                      apiServer: api.text,
                      relayServer: relay.text)),
              child: Text(translate('Save'))),
        ],
      ),
    );
    // Controllers remain alive through the exit animation of the route.
    await Future<void>.delayed(const Duration(milliseconds: 300));
    api.dispose();
    relay.dispose();
    if (result != null && mounted) await _applyRoutes(before, result);
  }

  Future<void> _export() async {
    final before = _state;
    if (before == null || _busy) return;
    try {
      await Clipboard.setData(ClipboardData(text: _config(before).encode()));
      if (mounted)
        setState(
            () => _message = translate('Public server configuration copied'));
    } catch (error) {
      if (mounted) setState(() => _message = _error(error));
    }
  }

  Future<void> _test() async {
    final before = _state;
    if (before == null || _busy) return;
    final config = _config(before);
    setState(() {
      _busy = true;
      _message = null;
    });
    final results = <String>[];
    try {
      Future<void> check(String label, String endpoint) async {
        if (endpoint.isEmpty) {
          results.add('$label: ' + translate('Not configured'));
          return;
        }
        try {
          final error = await bind.mainTestIfValidServer(
              server: endpoint, testWithProxy: true);
          results.add('$label: ' +
              translate(error.isEmpty ? 'Server reachable' : error));
        } catch (_) {
          results.add('$label: ' + translate('The account request failed'));
        }
      }

      await check(translate('ID Server'), config.idServer);
      if (config.relayServer.isEmpty) {
        results.add(
            translate('Relay Server') + ': ' + translate('Automatic relay'));
      } else {
        await check(translate('Relay Server'), config.relayServer);
      }
      if (config.apiServer.isEmpty) {
        results.add(translate('Team account server') +
            ': ' +
            translate('Not configured'));
      } else {
        try {
          final data = await bkRemoteNative(
              {'op': 'test_account_server', 'api_server': config.apiServer});
          results.add(translate('Team account server') +
              ': ' +
              translate(data['reachable'] == true
                  ? 'Server reachable'
                  : 'Invalid account server response'));
        } catch (error) {
          results.add(translate('Team account server') + ': ' + _error(error));
        }
      }
    } finally {
      if (mounted)
        setState(() {
          _busy = false;
          _message = results.join('\n');
        });
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = _state;
    final active = state?['profile'];
    return Scaffold(
      appBar: AppBar(
        title: Text(translate('Server profiles')),
        actions: [
          IconButton(
              tooltip: translate('Refresh'),
              onPressed: _busy ? null : _load,
              icon: const Icon(Icons.refresh)),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Text(translate(
              'Profiles keep accounts, device identities, local passwords, favorites, recent connections and address books separate. Switching back restores that profile without copying credentials.')),
          const SizedBox(height: 12),
          for (final profile in _labels.entries)
            RadioListTile<String>(
              value: profile.key,
              groupValue: _selected,
              title: Text(translate(profile.value)),
              subtitle: active == profile.key
                  ? Text(translate('Current profile'))
                  : null,
              onChanged: _busy || state?['can_switch'] != true
                  ? null
                  : (value) => setState(() => _selected = value!),
            ),
          if (state != null) ...[
            if (state['error'] != null)
              Text(translate(state['error'].toString())),
            if (state['phase'] == 'testing')
              Text(translate(
                  'A previous profile switch was interrupted. Restore the previous profile to continue.')),
            if (state['ready'] != true && active == 'bk')
              Card(
                child: Padding(
                  padding: const EdgeInsets.all(12),
                  child: Text(translate(
                      'The BK server address and public key are not configured. Use a build with the approved public server settings, import a signed configuration, or select another profile. Public servers will not be used automatically.')),
                ),
              ),
            if (active != 'official')
              ListTile(
                title: Text(translate('ID Server')),
                subtitle: Text(
                    (state['rendezvous'] as String?)?.isNotEmpty == true
                        ? state['rendezvous'].toString()
                        : translate('Not configured')),
              ),
            if (active != 'official')
              ListTile(
                title: Text(translate('Team account server')),
                subtitle: Text((state['api'] as String?)?.isNotEmpty == true
                    ? state['api'].toString()
                    : translate('Not configured')),
              ),
            if (active != 'official')
              ListTile(
                  title: Text(translate('Relay Server')),
                  subtitle: Text((state['relay'] as String?)?.isNotEmpty == true
                      ? state['relay'].toString()
                      : translate('Automatic relay'))),
            if (active != 'official')
              ListTile(
                  title: Text(translate('Key')),
                  subtitle: Text(state['key_configured'] == true
                      ? translate('Configured')
                      : translate('Not configured'))),
            if (active == 'bk' &&
                state['phase'] == 'stable' &&
                state['ready'] == true)
              Wrap(spacing: 8, runSpacing: 8, children: [
                OutlinedButton.icon(
                    icon: const Icon(Icons.edit_outlined),
                    label: Text(translate('Edit server configuration')),
                    onPressed: _busy ? null : () => _editBk()),
                OutlinedButton.icon(
                    icon: const Icon(Icons.download_outlined),
                    label: Text(translate('Import server configuration')),
                    onPressed: _busy ? null : () => _editBk(import: true)),
                OutlinedButton.icon(
                    icon: const Icon(Icons.upload_outlined),
                    label: Text(translate('Export server configuration')),
                    onPressed: _busy ? null : _export),
                OutlinedButton.icon(
                    icon: const Icon(Icons.restore),
                    label:
                        Text(translate('Restore default server configuration')),
                    onPressed: _busy ? null : () => _editBk(restore: true)),
              ]),
            if (active != 'official' && state['phase'] == 'stable')
              OutlinedButton.icon(
                  icon: const Icon(Icons.network_check),
                  label: Text(translate('Test server connection')),
                  onPressed: _busy ? null : _test),
            if (active == 'manual' && state['phase'] == 'stable')
              OutlinedButton.icon(
                icon: const Icon(Icons.dns_outlined),
                label: Text(translate('ID/Relay Server')),
                onPressed: _busy
                    ? null
                    : () => showServerSettings(gFFI.dialogManager, (callback) {
                          if (mounted) setState(callback);
                          _load();
                        }),
              ),
            if (active == 'bk')
              Text(translate(
                  'Account and relay settings do not change the device ID. Changing the account server requires signing in and enrolling again.')),
            const SizedBox(height: 12),
            FilledButton.icon(
              icon: const Icon(Icons.restart_alt),
              label: Text(translate('Restart and switch server profile')),
              onPressed: _busy ||
                      state['can_switch'] != true ||
                      _selected == active ||
                      state['phase'] != 'stable'
                  ? null
                  : () => _switch(),
            ),
            if (state['rollback_available'] == true)
              TextButton(
                  onPressed: _busy ? null : () => _switch(recover: true),
                  child:
                      Text(translate('Restore the previous server profile'))),
          ],
          if (_busy) const LinearProgressIndicator(),
          if (_message != null)
            Padding(
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text(_message!)),
        ],
      ),
    );
  }
}
