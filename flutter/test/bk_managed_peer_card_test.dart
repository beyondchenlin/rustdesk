import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/peer_card.dart';
import 'package:flutter_hbb/desktop/widgets/popup_menu.dart';
import 'package:flutter_hbb/generated_bridge.dart';
import 'package:flutter_hbb/models/peer_model.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/models/state_model.dart';
import 'package:flutter_test/flutter_test.dart';

class _Binding extends Fake implements RustdeskImpl {
  @override
  String translate(
          {required String name, required String locale, dynamic hint}) =>
      name;
}

void main() {
  setUp(() {
    isTest = true;
    platformFFI.setBindingForTesting(_Binding());
  });
  tearDown(() {
    stateGlobal.isPortrait.value = false;
    peerCardUiType.value = PeerUiType.grid;
    isTest = false;
  });

  for (final mode in ['portrait', 'grid', 'tile', 'list']) {
    testWidgets(
        'managed $mode card uses native layout without native selection state',
        (tester) async {
      stateGlobal.isPortrait.value = mode == 'portrait';
      peerCardUiType.value = mode == 'grid'
          ? PeerUiType.grid
          : mode == 'tile'
              ? PeerUiType.tile
              : PeerUiType.list;
      var connections = 0;
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: Align(
            alignment: Alignment.topLeft,
            child: SizedBox(
              width: mode == 'portrait' ? 320 : 220,
              height: mode == 'grid'
                  ? 140
                  : mode == 'portrait'
                      ? null
                      : 45,
              child: BkManagedPeerCard(
                peer: Peer.fromJson({
                  'id': '123456789',
                  'alias': 'Test computer',
                  'hostname': 'Unknown · 123 456 789',
                  'platform': '',
                }),
                online: null,
                onConnect: () => connections++,
                menuItems: () => [
                  MenuEntryButton<String>(
                    childBuilder: (style) => Text('Connect', style: style),
                    proc: () => connections++,
                    dismissOnClicked: true,
                  ),
                ],
              ),
            ),
          ),
        ),
      ));
      await tester.pumpAndSettle();
      expect(find.text('Test computer'), findsOneWidget);
      expect(find.byTooltip('Unknown'), findsOneWidget);
      expect(find.byType(CircleAvatar), findsWidgets);
      expect(tester.takeException(), isNull);
      await tester.tap(find.text('Test computer'));
      await tester.pumpAndSettle();
      expect(connections, 1);
      expect(tester.takeException(), isNull);
    });
  }
}
