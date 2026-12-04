import 'package:flutter/material.dart';
import 'package:flutter_hbb/common/widgets/bk_remote_devices_page.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('My devices is a compact tab icon with a selected state',
      (tester) async {
    bool selected = false;
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: StatefulBuilder(
          builder: (context, setState) => Align(
            alignment: Alignment.topLeft,
            child: SizedBox(
              height: 32,
              child: BkRemoteDevicesTabButton(
                label: 'My devices',
                selected: selected,
                selectedColor: Colors.blue,
                unselectedColor: Colors.grey,
                onTap: () => setState(() => selected = true),
              ),
            ),
          ),
        ),
      ),
    ));
    final tab = find.byKey(const ValueKey('bk-my-devices-tab'));
    expect(tab, findsOneWidget);
    expect(find.byTooltip('My devices'), findsOneWidget);
    expect(find.byType(FilledButton), findsNothing);
    expect(tester.getSize(tab).width, lessThanOrEqualTo(48));
    expect(tester.widget<Icon>(find.byIcon(Icons.devices_outlined)).color,
        Colors.grey);
    await tester.tap(tab);
    await tester.pump();
    expect(tester.widget<Icon>(find.byIcon(Icons.devices_outlined)).color,
        Colors.blue);
    expect(tester.takeException(), isNull);
  });
}
