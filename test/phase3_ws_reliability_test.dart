import 'dart:async';
import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:turf_app/core/services/realtime_service.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

class _FakeSink implements WebSocketSink {
  final StreamController<dynamic> controller = StreamController<dynamic>.broadcast();
  final void Function(int? code) onClosed;
  _FakeSink(this.onClosed);

  @override
  void add(dynamic data) => controller.add(data);
  @override
  void addError(Object error, [StackTrace? stackTrace]) => controller.addError(error, stackTrace);
  @override
  Future addStream(Stream stream) => controller.addStream(stream);
  @override
  Future close([int? closeCode, String? closeReason]) async {
    onClosed(closeCode);
    if (!controller.isClosed) await controller.close();
  }
  @override
  Future get done => controller.done;
}

class _FakeChannel implements WebSocketChannel {
  final StreamController<dynamic> incoming = StreamController<dynamic>.broadcast();
  int? _closeCode;
  bool sinkClosed = false;

  @override
  int? get closeCode => _closeCode;
  @override
  String? get closeReason => null;
  @override
  String? get protocol => null;
  @override
  Future<void> get ready => Future.value();
  @override
  Stream get stream => incoming.stream;
  @override
  late final WebSocketSink sink = _FakeSink((code) {
    _closeCode = code;
    sinkClosed = true;
  });

  void simulateDisconnect(int code) {
    _closeCode = code;
    if (!incoming.isClosed) incoming.close();
  }

  void pushJson(Map<String, dynamic> data) {
    incoming.add(jsonEncode(data));
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('Exponential backoff caps at maxReconnectDelaySeconds', () {
    expect(RealtimeService.calculateReconnectDelaySeconds(0), equals(2));
    expect(RealtimeService.calculateReconnectDelaySeconds(1), equals(4));
    expect(RealtimeService.calculateReconnectDelaySeconds(2), equals(8));
    expect(RealtimeService.calculateReconnectDelaySeconds(3), equals(16));
    expect(RealtimeService.calculateReconnectDelaySeconds(4), equals(30));
    expect(RealtimeService.calculateReconnectDelaySeconds(10), equals(30));
  });

  test('Duplicate connectToChannel calls reuse existing socket and stream', () async {
    int opens = 0;
    late _FakeChannel activeChannel;
    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => 'tok_user_1',
      channelFactory: (uri, {headers, protocols}) {
        opens += 1;
        activeChannel = _FakeChannel();
        return activeChannel;
      },
    );
    addTearDown(service.dispose);

    final s1 = service.connectToChannel('slots/1');
    final s2 = service.connectToChannel('slots/1');
    final received1 = <Map<String, dynamic>>[];
    final received2 = <Map<String, dynamic>>[];
    final sub1 = s1.listen(received1.add);
    final sub2 = s2.listen(received2.add);
    await Future<void>.delayed(const Duration(milliseconds: 20));

    expect(opens, equals(1));
    expect(service.isConnected('slots/1'), isTrue);

    activeChannel.pushJson({'type': 'slot_locked', 'slot_id': 1});
    await Future<void>.delayed(const Duration(milliseconds: 20));

    expect(received1.length, equals(1));
    expect(received2.length, equals(1));
    expect(received1.first['slot_id'], equals(1));
    expect(received2.first['slot_id'], equals(1));
    expect(opens, equals(1));

    await sub1.cancel();
    await sub2.cancel();
  });

  test('Reconnects after unexpected disconnect and emits onReconnected, stops on disposal', () async {
    final channels = <_FakeChannel>[];
    final reconnected = <String>[];
    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => 'tok_user_1',
      reconnectDelayProvider: (_) => const Duration(milliseconds: 15),
      channelFactory: (uri, {headers, protocols}) {
        final ch = _FakeChannel();
        channels.add(ch);
        return ch;
      },
    );
    final reconSub = service.onReconnected.listen(reconnected.add);
    final sub = service.connectToChannel('slots/5').listen((_) {});
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(channels.length, equals(1));

    // Unexpected server drop (1006)
    channels.first.simulateDisconnect(1006);
    await Future<void>.delayed(const Duration(milliseconds: 40));

    expect(channels.length, equals(2));
    expect(reconnected, equals(['slots/5']));

    // Dispose and verify no further reconnects occur
    await sub.cancel();
    await reconSub.cancel();
    service.dispose();
    channels.last.simulateDisconnect(1006);
    await Future<void>.delayed(const Duration(milliseconds: 40));
    expect(channels.length, equals(2));
  });

  test('Disconnect on logout and account switching uses new token without duplicate sockets', () async {
    String currentToken = 'user_a_tok';
    final capturedAuth = <String?>[];
    final channels = <_FakeChannel>[];

    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => currentToken,
      reconnectDelayProvider: (_) => const Duration(milliseconds: 15),
      channelFactory: (uri, {headers, protocols}) {
        capturedAuth.add(headers?['Authorization']?.toString());
        final ch = _FakeChannel();
        channels.add(ch);
        return ch;
      },
    );
    addTearDown(service.dispose);

    final subA = service.connectToChannel('booking_updates').listen((_) {});
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(capturedAuth, equals(['Bearer user_a_tok']));

    // Logout
    service.disconnectAll();
    await subA.cancel();
    expect(channels.first.sinkClosed, isTrue);

    // Account switch
    currentToken = 'user_b_tok';
    final subB = service.connectToChannel('booking_updates').listen((_) {});
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(capturedAuth, equals(['Bearer user_a_tok', 'Bearer user_b_tok']));
    await subB.cancel();
  });

  test('Cancelling last subscriber closes unused channel automatically', () async {
    final channels = <_FakeChannel>[];
    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => 'tok_user_1',
      channelFactory: (uri, {headers, protocols}) {
        final ch = _FakeChannel();
        channels.add(ch);
        return ch;
      },
    );
    addTearDown(service.dispose);

    final sub = service.connectToChannel('slots/9').listen((_) {});
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(service.isConnected('slots/9'), isTrue);

    await sub.cancel();
    expect(service.isConnected('slots/9'), isFalse);
    expect(channels.first.sinkClosed, isTrue);
  });
}
