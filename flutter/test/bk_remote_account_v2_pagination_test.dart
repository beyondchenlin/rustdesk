import 'dart:convert';

import 'package:flutter_hbb/common/bk_remote_account_client.dart';
import 'package:flutter_hbb/common/bk_remote_account_v2.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  const origin = 'https://pagination.example.test';
  const token = 'synthetic-pagination-session';
  final domain = 'bks_${List.filled(64, 'a').join()}';
  final capabilities = <String, dynamic>{
    'protocol_version': 2,
    'service_domain_id': domain,
    'identity_server': 'identity.example.test',
    'identity_server_key': 'synthetic-public-key',
  };

  String stableId(int index) =>
      'bkd_${index.toRadixString(16).padLeft(64, '0')}';

  Map<String, dynamic> device(int index) => {
        'id': stableId(index),
        'native_id': '${100000000 + index}',
        'name': 'Pagination device $index',
        'enrollment_generation': 1,
        'authorization_generation': 1,
        'route_version': 1,
        'record_version': 1,
        'state': 'active',
        'can_manage': false,
      };

  Map<String, dynamic> page(int total, List<Map<String, dynamic>> data) => {
        'protocol_version': 2,
        'service_domain_id': domain,
        'total': total,
        'data': data,
      };

  BkRemoteAccountClientV2 clientFor(
      List<int> pages, Map<String, dynamic> Function(int) response) {
    final client = BkRemoteAccountClientV2(
      origin: origin,
      token: token,
      accountContext: capabilities,
      currentToken: () => token,
      currentOrigin: () async => origin,
      nativeRequest: (request) async {
        expect(request['op'], 'accept_service_domain');
        expect(request['service_domain_id'], domain);
        return {'service_domain_id': domain};
      },
      client: MockClient((request) async {
        expect(request.headers['X-BK-Protocol-Version'], '2');
        if (request.url.path == '/api/bk/v2/capabilities') {
          return http.Response(jsonEncode(capabilities), 200);
        }
        expect(request.method, 'GET');
        expect(request.url.path, '/api/bk/v2/devices');
        expect(request.url.queryParameters['pageSize'], '200');
        expect(request.url.queryParameters['service_domain_id'], domain);
        final number = int.parse(request.url.queryParameters['page']!);
        pages.add(number);
        expect(number, inInclusiveRange(1, 2));
        return http.Response(jsonEncode(response(number)), 200);
      }),
    );
    addTearDown(client.close);
    return client;
  }

  final firstPage = List.generate(200, (index) => device(index + 1));

  test('v2 loads all 201 stable devices across the 200-item page boundary',
      () async {
    final pages = <int>[];
    final client = clientFor(
        pages, (number) => page(201, number == 1 ? firstPage : [device(201)]));

    final result = await client.devices();

    expect(pages, [1, 2]);
    expect(result.length, 201);
    expect(result.map((row) => row['id']),
        orderedEquals(List.generate(201, (index) => stableId(index + 1))));
    expect(result.last['native_id'], '100000201');
    expect(result.every((row) => row['service_domain_id'] == domain), isTrue);
  });

  test('v2 rejects a stable device repeated across the 200-item page boundary',
      () async {
    final pages = <int>[];
    final client = clientFor(
        pages,
        (number) =>
            page(201, number == 1 ? firstPage : [device(200), device(201)]));

    await expectLater(
        client.devices(),
        throwsA(isA<BkRemoteAccountError>().having((error) => error.message,
            'message', 'Invalid account server response')));
    expect(pages, [1, 2]);
  });

  test('v2 rejects a changed total even when the final unique count matches it',
      () async {
    final pages = <int>[];
    final client = clientFor(
        pages,
        (number) => number == 1
            ? page(201, firstPage)
            : page(202, [device(201), device(202)]));

    await expectLater(
        client.devices(),
        throwsA(isA<BkRemoteAccountError>().having((error) => error.message,
            'message', 'Invalid account server response')));
    expect(pages, [1, 2]);
  });
}
