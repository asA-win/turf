import 'dart:async';
import 'dart:convert';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:web_socket_channel/io.dart';
import 'package:web_socket_channel/web_socket_channel.dart';
import 'package:turf_app/core/constants/api_constants.dart';
import 'package:turf_app/core/services/session_manager.dart';

part 'realtime_service.g.dart';

typedef WsChannelFactory = WebSocketChannel Function(
  Uri uri, {
  Map<String, dynamic>? headers,
  Iterable<String>? protocols,
});

class RealtimeService {
  final WsChannelFactory _channelFactory;
  final Future<String?> Function({bool forceRefresh})? _tokenProvider;
  final Map<String, WebSocketChannel> _channels = {};
  final Map<String, StreamController<Map<String, dynamic>>> _controllers = {};
  final Map<String, int> _reconnectAttempts = {};
  final Map<String, int> _authFailureCounts = {};
  final Map<String, String> _lastTokens = {};
  final Map<String, Timer> _reconnectTimers = {};
  Timer? _heartbeatTimer;
  String? _lastActivePath;
  bool _isDisposed = false;

  RealtimeService({
    WsChannelFactory? channelFactory,
    Future<String?> Function({bool forceRefresh})? tokenProvider,
  })  : _channelFactory = channelFactory ?? _defaultChannelFactory,
        _tokenProvider = tokenProvider {
    _startHeartbeat();
  }

  static WebSocketChannel _defaultChannelFactory(
    Uri uri, {
    Map<String, dynamic>? headers,
    Iterable<String>? protocols,
  }) {
    if (kIsWeb) {
      return WebSocketChannel.connect(uri, protocols: protocols);
    }
    return IOWebSocketChannel.connect(uri, headers: headers, protocols: protocols);
  }

  static String getBaseWsUrl() => ApiConstants.baseWsUrl;

  Future<String?> _resolveAuthToken({bool forceRefresh = false}) async {
    if (_tokenProvider != null) {
      try {
        return await _tokenProvider(forceRefresh: forceRefresh);
      } catch (_) {
        return null;
      }
    }

    if (!forceRefresh) {
      try {
        final sessionToken = await SessionManager.getToken();
        if (sessionToken != null && sessionToken.trim().isNotEmpty) {
          return sessionToken.trim();
        }
      } catch (_) {}
    }

    try {
      final fbUser = firebase_auth.FirebaseAuth.instance.currentUser;
      if (fbUser != null) {
        final fbToken = await fbUser.getIdToken(forceRefresh);
        if (fbToken != null && fbToken.trim().isNotEmpty) {
          return fbToken.trim();
        }
      }
    } catch (_) {}

    if (forceRefresh) {
      try {
        final refreshed = await SessionManager.refreshBackendToken();
        if (refreshed != null && refreshed.trim().isNotEmpty) {
          return refreshed.trim();
        }
      } catch (_) {}
    }
    return null;
  }

  void _startHeartbeat() {
    _heartbeatTimer?.cancel();
    // Send ping every 25 seconds to keep all active cloud WebSockets alive
    _heartbeatTimer = Timer.periodic(const Duration(seconds: 25), (_) {
      if (_isDisposed) return;
      for (final entry in _channels.entries) {
        try {
          entry.value.sink.add(jsonEncode({'type': 'ping', 'timestamp': DateTime.now().millisecondsSinceEpoch}));
        } catch (_) {}
      }
    });
  }

  Stream<Map<String, dynamic>> subscribeToChannel(String path) => connectToChannel(path);

  Stream<Map<String, dynamic>> connectToChannel(String path) {
    if (_isDisposed) {
      final closedController = StreamController<Map<String, dynamic>>.broadcast()..close();
      return closedController.stream;
    }
    _lastActivePath = path;

    if (_controllers.containsKey(path) && !_controllers[path]!.isClosed) {
      if (!_channels.containsKey(path)) {
        _authFailureCounts[path] = 0;
        _openChannel(path, _controllers[path]!);
      }
      return _controllers[path]!.stream;
    }

    final controller = StreamController<Map<String, dynamic>>.broadcast();
    _controllers[path] = controller;
    _reconnectAttempts[path] = 0;
    _authFailureCounts[path] = 0;

    _openChannel(path, controller);

    return controller.stream;
  }

  Future<void> _openChannel(
    String path,
    StreamController<Map<String, dynamic>> controller, {
    String? overrideToken,
  }) async {
    if (_isDisposed || controller.isClosed || !_controllers.containsKey(path)) return;
    final token = (overrideToken != null && overrideToken.isNotEmpty)
        ? overrideToken
        : await _resolveAuthToken();
    if (token == null || token.isEmpty) {
      debugPrint('Realtime connection skipped [$path]: missing auth token');
      return;
    }
    if (_isDisposed || controller.isClosed || !_controllers.containsKey(path)) return;

    final wsUrl = '${getBaseWsUrl()}/$path';
    _lastTokens[path] = token;

    try {
      final uri = Uri.parse(wsUrl);
      final channel = kIsWeb
          ? _channelFactory(uri, protocols: ['bearer.$token'])
          : _channelFactory(uri, headers: {'Authorization': 'Bearer $token'});
      _channels[path] = channel;

      channel.stream.listen(
        (data) {
          _reconnectAttempts[path] = 0;
          _authFailureCounts[path] = 0;
          try {
            final jsonMap = jsonDecode(data as String) as Map<String, dynamic>;
            if (jsonMap['type'] == 'pong') {
              return; // Keepalive response handled
            }
            if (!_isDisposed && !controller.isClosed) {
              controller.add(jsonMap);
            }
          } catch (e) {
            debugPrint('Realtime parse error [$path]: $e');
          }
        },
        onError: (err) {
          debugPrint('Realtime connection error [$path]: $err');
          _channels.remove(path);
          if (!_isDisposed) _scheduleReconnect(path, controller);
        },
        onDone: () {
          final closeCode = channel.closeCode;
          debugPrint('Realtime connection closed [$path] (code: $closeCode)');
          _channels.remove(path);
          if (_isDisposed) return;
          if (closeCode == 1008) {
            unawaited(_handleAuthRejection(path, controller));
            return;
          }
          _scheduleReconnect(path, controller);
        },
      );
    } catch (e) {
      debugPrint('Realtime connection failed [$path]: $e');
      if (!_isDisposed) _scheduleReconnect(path, controller);
    }
  }

  Future<void> _handleAuthRejection(
    String path,
    StreamController<Map<String, dynamic>> controller,
  ) async {
    if (_isDisposed || controller.isClosed || !_controllers.containsKey(path)) return;
    final failures = (_authFailureCounts[path] ?? 0) + 1;
    _authFailureCounts[path] = failures;
    if (failures > 1) {
      debugPrint('Realtime auth rejected [$path]; stopping reconnect attempts.');
      return;
    }

    final prevToken = _lastTokens[path];
    final freshToken = await _resolveAuthToken(forceRefresh: true);
    if (freshToken == null || freshToken.isEmpty || freshToken == prevToken) {
      debugPrint('Realtime token refresh unavailable [$path]; stopping reconnect attempts.');
      return;
    }
    await _openChannel(path, controller, overrideToken: freshToken);
  }

  void _scheduleReconnect(String path, StreamController<Map<String, dynamic>> controller) {
    if (_isDisposed || controller.isClosed) return;
    if (!_controllers.containsKey(path)) return; // Disconnected deliberately

    _reconnectTimers[path]?.cancel();
    final attempts = _reconnectAttempts[path] ?? 0;
    _reconnectAttempts[path] = attempts + 1;
    final delaySeconds = (attempts < 5) ? (2 * (attempts + 1)).clamp(2, 15) : 15;

    _reconnectTimers[path] = Timer(Duration(seconds: delaySeconds), () {
      if (_isDisposed || controller.isClosed || !_controllers.containsKey(path)) return;
      debugPrint('Attempting realtime reconnect to [$path] (attempt ${attempts + 1})...');
      _openChannel(path, controller);
    });
  }

  void reconnectAll() {
    if (_isDisposed) return;
    for (final entry in _controllers.entries.toList()) {
      final path = entry.key;
      final controller = entry.value;
      if (controller.isClosed) continue;
      _reconnectTimers.remove(path)?.cancel();
      _reconnectAttempts[path] = 0;
      _authFailureCounts[path] = 0;
      final existing = _channels.remove(path);
      try {
        existing?.sink.close();
      } catch (_) {}
      _openChannel(path, controller);
    }
  }

  void disconnectAll() {
    for (final timer in _reconnectTimers.values) {
      timer.cancel();
    }
    _reconnectTimers.clear();
    _reconnectAttempts.clear();
    _authFailureCounts.clear();
    _lastTokens.clear();
    final channelsToClose = List<WebSocketChannel>.from(_channels.values);
    _channels.clear();
    for (final channel in channelsToClose) {
      try {
        channel.sink.close();
      } catch (_) {}
    }
    final controllersToClose = List<StreamController<Map<String, dynamic>>>.from(_controllers.values);
    _controllers.clear();
    for (final controller in controllersToClose) {
      try {
        controller.close();
      } catch (_) {}
    }
  }

  void sendMessage(Map<String, dynamic> message, {String? channelPath}) {
    if (_isDisposed) return;
    final targetPath = channelPath ?? _lastActivePath;
    if (targetPath != null && _channels.containsKey(targetPath)) {
      try {
        _channels[targetPath]!.sink.add(jsonEncode(message));
      } catch (e) {
        debugPrint('Failed to send message to [$targetPath]: $e');
      }
    }
  }

  void emit(String channelPath, Map<String, dynamic> message) => emitToChannel(channelPath, message);

  void emitToChannel(String channelPath, Map<String, dynamic> message) {
    sendMessage(message, channelPath: channelPath);
  }

  bool isConnected(String path) => _channels.containsKey(path);

  void disconnectChannel(String path) {
    _reconnectTimers.remove(path)?.cancel();
    _reconnectAttempts.remove(path);
    final channel = _channels.remove(path);
    try {
      channel?.sink.close();
    } catch (_) {}
    final controller = _controllers.remove(path);
    try {
      controller?.close();
    } catch (_) {}
  }

  void dispose() {
    _isDisposed = true;
    _heartbeatTimer?.cancel();
    _heartbeatTimer = null;
    for (final timer in _reconnectTimers.values) {
      timer.cancel();
    }
    _reconnectTimers.clear();
    _reconnectAttempts.clear();
    final channelsToClose = List<WebSocketChannel>.from(_channels.values);
    _channels.clear();
    for (final channel in channelsToClose) {
      try {
        channel.sink.close();
      } catch (_) {}
    }
    final controllersToClose = List<StreamController<Map<String, dynamic>>>.from(_controllers.values);
    _controllers.clear();
    for (final controller in controllersToClose) {
      try {
        controller.close();
      } catch (_) {}
    }
  }
}

@riverpod
RealtimeService realtimeService(Ref ref) {
  final service = RealtimeService();
  ref.onDispose(() => service.dispose());
  return service;
}
