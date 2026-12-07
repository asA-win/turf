import 'dart:async';

import 'package:dio/dio.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';

part 'notification_service.g.dart';

@Riverpod(keepAlive: true)
class NotificationService extends _$NotificationService {
  FirebaseMessaging? _fcmInstance;
  FirebaseMessaging get _fcm => _fcmInstance ??= FirebaseMessaging.instance;

  bool _isInitialized = false;
  String? _lastUserId;
  String? _lastRegisteredToken;
  StreamSubscription<String>? _tokenRefreshSub;
  StreamSubscription<RemoteMessage>? _onMessageSub;

  @override
  FutureOr<void> build() async {
    ref.onDispose(_cancelSubscriptions);

    // Watch user profile
    final userProfileAsync = ref.watch(fetchUserProfileProvider);

    final userProfile = userProfileAsync.value;
    if (userProfile != null) {
      // If user changed or not initialized yet
      if (!_isInitialized || _lastUserId != userProfile.id.toString()) {
        _isInitialized = true;
        _lastUserId = userProfile.id.toString();
        await _initialize();
      }
    } else if (userProfileAsync.hasError ||
        (userProfileAsync.hasValue && userProfile == null)) {
      // Reset if logged out or error
      _isInitialized = false;
      _lastUserId = null;
      await _cancelSubscriptions();
    }
  }

  Future<void> _cancelSubscriptions() async {
    await _tokenRefreshSub?.cancel();
    _tokenRefreshSub = null;
    await _onMessageSub?.cancel();
    _onMessageSub = null;
  }

  Future<void> _initialize() async {
    try {
      await _cancelSubscriptions();

      // 1. Request permissions
      final NotificationSettings settings = await _fcm.requestPermission(
        alert: true,
        badge: true,
        sound: true,
      );

      if (settings.authorizationStatus == AuthorizationStatus.authorized ||
          settings.authorizationStatus == AuthorizationStatus.provisional) {
        debugPrint('User granted notification permission');

        // 2. Get the token (with Web support if needed)
        String? token;
        try {
          token = await _fcm.getToken();
        } catch (e) {
          debugPrint('Error getting FCM token: $e');
        }

        if (token != null && token.trim().isNotEmpty) {
          await _sendTokenToBackend(token.trim());
        }

        // 3. Listen for token refreshes
        _tokenRefreshSub = _fcm.onTokenRefresh.listen((newToken) {
          if (newToken.trim().isNotEmpty) {
            _sendTokenToBackend(newToken.trim());
          }
        });
      }

      // 4. Handle foreground messages
      _onMessageSub = FirebaseMessaging.onMessage.listen((RemoteMessage message) {
        debugPrint('Got a message whilst in the foreground!');
        if (message.notification != null) {
          debugPrint('Message notification: ${message.notification?.title}');
        }
      });
    } catch (e) {
      debugPrint('Error initializing FCM: $e');
    }
  }

  Future<void> _sendTokenToBackend(String token) async {
    try {
      final dio = ref.read(dioClientProvider);
      await dio.post('/users/fcm-token', data: {'token': token});
      _lastRegisteredToken = token;
      debugPrint('FCM token synced with backend');
    } catch (e) {
      if (e is! Exception) return;
      debugPrint('Failed to sync FCM token with backend: ${e.runtimeType}');
    }
  }

  Future<void> unregisterCurrentToken({String? authToken}) async {
    try {
      final dio = ref.read(dioClientProvider);
      final tokenToRemove = _lastRegisteredToken;
      _lastRegisteredToken = null;
      _isInitialized = false;
      _lastUserId = null;
      await _cancelSubscriptions();
      await dio.delete(
        '/users/fcm-token',
        queryParameters:
            (tokenToRemove != null && tokenToRemove.isNotEmpty)
                ? {'token': tokenToRemove}
                : null,
        options: (authToken != null && authToken.isNotEmpty)
            ? Options(
                headers: {'Authorization': 'Bearer $authToken'},
                sendTimeout: const Duration(seconds: 2),
                receiveTimeout: const Duration(seconds: 2),
              )
            : Options(
                sendTimeout: const Duration(seconds: 2),
                receiveTimeout: const Duration(seconds: 2),
              ),
      );
    } catch (_) {}
  }
}
