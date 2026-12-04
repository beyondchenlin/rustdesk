import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../common.dart';
import '../../models/bk_remote_model.dart';
import '../bk_offline_recovery.dart';
import '../bk_remote_account_client.dart';

class BkOfflineRecoveryPage extends StatefulWidget {
  const BkOfflineRecoveryPage({super.key});

  @override
  State<BkOfflineRecoveryPage> createState() => _BkOfflineRecoveryPageState();
}

class _BkOfflineRecoveryPageState extends State<BkOfflineRecoveryPage> {
  final _input = TextEditingController();
  final _controller = BkOfflineRecoveryController(bkRemoteNative);
  Map<String, dynamic>? _preview;
  bool _busy = false;
  bool _confirmed = false;
  String _proof = '';
  String _message = '';

  @override
  void dispose() {
    _controller.cancel();
    _input.dispose();
    super.dispose();
  }

  Future<void> _inspect() async {
    if (_busy) return;
    setState(() { _busy = true; _message = ''; _proof = ''; _preview = null; _confirmed = false; });
    try {
      final preview = await _controller.inspect(_input.text);
      if (mounted) setState(() => _preview = preview);
    } catch (error) {
      if (mounted) setState(() => _message = translate(error is BkRemoteAccountError
          ? error.message : 'Invalid offline recovery challenge'));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _prove() async {
    if (_busy || !_confirmed || _preview == null) return;
    setState(() { _busy = true; _message = ''; });
    try {
      final proof = await _controller.prove(confirmed: _confirmed,
          confirmNewDomain: _preview!['requires_domain_confirmation'] == true);
      if (mounted) setState(() { _proof = proof; _confirmed = false; });
    } catch (error) {
      if (mounted) setState(() => _message = translate(error is BkRemoteAccountError
          ? error.message : 'Invalid offline recovery challenge'));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Widget _field(String label, Object? value) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 5),
    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(translate(label), style: Theme.of(context).textTheme.labelLarge),
      SelectableText(value == null || value.toString().isEmpty ? translate('None') : value.toString()),
    ]),
  );

  @override
  Widget build(BuildContext context) {
    final preview = _preview;
    return Scaffold(
      appBar: AppBar(title: Text(translate('Offline device recovery'))),
      body: Center(child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 820),
        child: ListView(padding: const EdgeInsets.all(16), children: [
          Text(translate('Use the public recovery challenge supplied by the administrator after independent ownership verification. No account password or token is needed here.')),
          const SizedBox(height: 12),
          TextField(
            controller: _input, enabled: !_busy, minLines: 4, maxLines: 8,
            autocorrect: false, enableSuggestions: false,
            decoration: InputDecoration(labelText: translate('Public recovery challenge'), border: const OutlineInputBorder()),
            onChanged: (_) {
              _controller.cancel();
              setState(() { _preview = null; _proof = ''; _confirmed = false; _message = ''; });
            },
          ),
          const SizedBox(height: 12),
          FilledButton(onPressed: _busy ? null : _inspect,
              child: Text(translate('Check this device and recovery details'))),
          if (preview != null) ...[
            const SizedBox(height: 12),
            Text(translate('The local device identity matches this challenge. Check the owner and service details before creating the proof.')),
            _field('Service domain', preview['service_domain_id']),
            _field('Account server', preview['audience']),
            _field('ID Server', preview['identity_server']),
            _field('Server public key', preview['identity_server_key']),
            _field('Owner', preview['owner_name']),
            _field('Member account ID', preview['owner_user_id']),
            _field('New product device ID', preview['device_id']),
            _field('Previous product device ID', preview['source_device_id']),
            _field('Current native device ID', preview['native_id']),
            _field('Security generation', preview['security_epoch']),
            _field('Recovery classification', translate('New device record after incomplete security history')),
            _field('Recovery challenge ID', preview['challenge_id']),
            _field('Independent verification evidence hash', preview['evidence_hash']),
            _field('Device public key', preview['public_key']),
            _field('Recovery expires at', DateTime.fromMillisecondsSinceEpoch(
                (preview['expires_at'] as int) * 1000, isUtc: true).toLocal()),
            Text(translate('Missing security history requires a new product device record. Previous ownership and inherited member access stay closed.')),
            if (preview['requires_domain_confirmation'] == true)
              Text(translate('This device has no previously trusted recovery domain. Confirm the domain with the administrator through an independent channel before continuing.')),
            CheckboxListTile(
              contentPadding: EdgeInsets.zero, value: _confirmed,
              onChanged: _busy || _proof.isNotEmpty ? null : (value) => setState(() => _confirmed = value == true),
              title: Text(translate('I verified the current owner and the trusted service details shown above')),
            ),
            FilledButton(onPressed: _busy || !_confirmed || _proof.isNotEmpty ? null : _prove,
                child: Text(translate('Create device possession proof'))),
          ],
          if (_proof.isNotEmpty) ...[
            const SizedBox(height: 12),
            Text(translate('Return this public proof to the administrator to complete verification. Creating the proof does not reopen device access.')),
            SelectableText(_proof),
            TextButton.icon(onPressed: () async {
              await Clipboard.setData(ClipboardData(text: _proof));
              if (mounted) setState(() => _message = translate('Copied'));
            }, icon: const Icon(Icons.copy), label: Text(translate('Copy public proof'))),
          ],
          if (_busy) const LinearProgressIndicator(),
          if (_message.isNotEmpty) Padding(padding: const EdgeInsets.symmetric(vertical: 12), child: Text(_message)),
        ]),
      )),
    );
  }
}
