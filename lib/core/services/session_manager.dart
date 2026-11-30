import 'dart:async';

import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

abstract interface class SecureTokenStore {
  Future<String?> read(String key);
  Future<void> write(String key, String value);
  Future<void> delete(String key);
}

class _FlutterSecureTokenStore implements SecureTokenStore {
  const _FlutterSecureTokenStore(this._storage);

  final FlutterSecureStorage _storage;

  @override
  Future<String?> read(String key) => _storage.read(key: key);

  @override
  Future<void> write(String key, String value) =>
      _storage.write(key: key, value: value);

  @override
  Future<void> delete(String key) => _storage.delete(key: key);
}

class SessionManager {
  static const String _tokenKey = 'auth_token';
  static const String _legacyPasswordKey = 'saved_auth_pwd';
  static const String _emailKey = 'saved_auth_email';
  static const String _usernameKey = 'saved_auth_username';

  static SecureTokenStore _secureStore = const _FlutterSecureTokenStore(
    FlutterSecureStorage(),
  );

  static String? _cachedToken;
  static String? _cachedEmail;
  static String? _cachedUsername;
  static Completer<String?>? _refreshCompleter;
  static int _sessionEpoch = 0;
  static bool _saveInFlight = false;

  static final ValueNotifier<int> sessionNotifier = ValueNotifier<int>(0);

  @visibleForTesting
  static void setSecureStoreForTesting(SecureTokenStore? store) {
    _secureStore = store ??
        const _FlutterSecureTokenStore(
          FlutterSecureStorage(),
        );
  }

  @visibleForTesting
  static void resetInMemoryForTesting() {
    _sessionEpoch++;
    _saveInFlight = false;
    _cachedToken = null;
    _cachedEmail = null;
    _cachedUsername = null;
    _refreshCompleter = null;
    sessionNotifier.value++;
  }

  static String? get token => _cachedToken;
  static String? get email => _cachedEmail;
  static int get sessionEpoch => _sessionEpoch;
  static String? get username =>
      _cachedUsername ??
      (_cachedEmail != null && _cachedEmail!.contains('@')
          ? _cachedEmail!.split('@')[0]
          : null);

  static bool get hasActiveSession =>
      _cachedToken != null && _cachedToken!.isNotEmpty;

  static void _notifySessionChanged() {
    sessionNotifier.value++;
  }

  static void setToken(String? token) {
    final normalized = (token != null && token.trim().isNotEmpty)
        ? token.trim()
        : null;
    if (_cachedToken == normalized) return;
    _cachedToken = normalized;
    _notifySessionChanged();
  }

  static void setUsername(String? username) {
    if (username != null && username.trim().isNotEmpty) {
      final trimmed = username.trim();
      final myEpoch = _sessionEpoch;
      _cachedUsername = trimmed;
      SharedPreferences.getInstance().then((prefs) async {
        if (_sessionEpoch == myEpoch) {
          await prefs.setString(_usernameKey, trimmed);
        }
      }).catchError((_) {});
    }
  }

  static Future<String?> _readSecureToken() async {
    try {
      final value = await _secureStore.read(_tokenKey);
      if (value != null && value.trim().isNotEmpty) {
        return value.trim();
      }
    } catch (e) {
      debugPrint('[SESSION MANAGER] SecureStorage read error: $e');
    }
    return null;
  }

  static Future<bool> _writeSecureToken(String token) async {
    try {
      await _secureStore.write(_tokenKey, token);
      return true;
    } catch (e) {
      debugPrint('[SESSION MANAGER] SecureStorage save error: $e');
      return false;
    }
  }

  static Future<void> _deleteSecureToken() async {
    try {
      await _secureStore.delete(_tokenKey);
    } catch (e) {
      debugPrint('[SESSION MANAGER] SecureStorage delete error: $e');
    }
  }

  /// Load session from secure storage into memory on app launch and migrate legacy keys safely.
  static Future<void> loadSession() async {
    final startEpoch = _sessionEpoch;
    try {
      final prefs = await SharedPreferences.getInstance();
      if (_sessionEpoch != startEpoch || _saveInFlight) {
        return;
      }
      _cachedEmail = prefs.getString(_emailKey);
      _cachedUsername = prefs.getString(_usernameKey);

      if (prefs.containsKey(_legacyPasswordKey)) {
        await prefs.remove(_legacyPasswordKey);
      }

      String? secureToken = await _readSecureToken();
      if (_sessionEpoch != startEpoch || _saveInFlight) {
        return;
      }
      final legacyToken = prefs.getString(_tokenKey)?.trim();

      if (secureToken == null || secureToken.isEmpty) {
        if (legacyToken != null && legacyToken.isNotEmpty) {
          final migrated = await _writeSecureToken(legacyToken);
          if (migrated) {
            secureToken = legacyToken;
            await prefs.remove(_tokenKey);
          } else {
            // Keep in-memory only for current launch while scrubbing plaintext disk copy
            secureToken = legacyToken;
            await prefs.remove(_tokenKey);
          }
        }
      } else if (prefs.containsKey(_tokenKey)) {
        // Never overwrite an existing secure token with a legacy token
        await prefs.remove(_tokenKey);
      }

      if (_sessionEpoch != startEpoch || _saveInFlight) {
        return;
      }

      _cachedToken = (secureToken != null && secureToken.isNotEmpty)
          ? secureToken
          : null;
      _notifySessionChanged();

      debugPrint(
        '[SESSION MANAGER] Loaded token: ${_cachedToken != null ? "present" : "null"}',
      );
    } catch (e) {
      debugPrint('[SESSION MANAGER] Error loading session: $e');
    }
  }

  /// Get currently active token (memory -> FlutterSecureStorage with one-time legacy migration)
  static Future<String?> getToken() async {
    if (_cachedToken != null && _cachedToken!.isNotEmpty) {
      return _cachedToken;
    }
    await loadSession();
    return _cachedToken;
  }

  /// Save session credentials in memory, non-secret metadata in SharedPreferences, and token exclusively in FlutterSecureStorage
  static Future<void> saveSession({
    required String token,
    String? email,
    String? username,
  }) async {
    final myEpoch = ++_sessionEpoch;
    _saveInFlight = true;
    try {
      final cleanToken = token.trim();
      final nextToken = cleanToken.isNotEmpty ? cleanToken : null;
      _cachedToken = nextToken;

      if (email != null && email.trim().isNotEmpty) {
        _cachedEmail = email.trim();
      }
      if (username != null && username.trim().isNotEmpty) {
        _cachedUsername = username.trim();
      } else if (_cachedEmail != null && _cachedEmail!.contains('@')) {
        _cachedUsername = _cachedEmail!.split('@')[0];
      }

      try {
        final prefs = await SharedPreferences.getInstance();
        if (myEpoch != _sessionEpoch) return;
        if (prefs.containsKey(_tokenKey)) {
          await prefs.remove(_tokenKey);
        }
        if (prefs.containsKey(_legacyPasswordKey)) {
          await prefs.remove(_legacyPasswordKey);
        }
        if (_cachedEmail != null && _cachedEmail!.isNotEmpty) {
          await prefs.setString(_emailKey, _cachedEmail!);
        }
        if (_cachedUsername != null && _cachedUsername!.isNotEmpty) {
          await prefs.setString(_usernameKey, _cachedUsername!);
        }
      } catch (e) {
        debugPrint('[SESSION MANAGER] SharedPreferences metadata save error: $e');
      }

      if (myEpoch != _sessionEpoch) return;

      if (nextToken != null) {
        await _writeSecureToken(nextToken);
      } else {
        await _deleteSecureToken();
      }

      if (myEpoch != _sessionEpoch) return;
      _cachedToken = nextToken;
      _notifySessionChanged();
      debugPrint('[SESSION MANAGER] Successfully saved session token.');
    } finally {
      if (myEpoch == _sessionEpoch) {
        _saveInFlight = false;
      }
    }
  }

  /// Clear all stored credentials and cached user identity
  static Future<void> clearSession() async {
    final myEpoch = ++_sessionEpoch;
    _saveInFlight = false;
    _cachedToken = null;
    _cachedEmail = null;
    _cachedUsername = null;
    _refreshCompleter = null;

    try {
      final prefs = await SharedPreferences.getInstance();
      if (myEpoch == _sessionEpoch) {
        await prefs.remove(_tokenKey);
        await prefs.remove(_emailKey);
        await prefs.remove(_legacyPasswordKey);
        await prefs.remove(_usernameKey);
      }
    } catch (_) {}

    if (myEpoch == _sessionEpoch) {
      await _deleteSecureToken();
    }
    if (myEpoch == _sessionEpoch) {
      _notifySessionChanged();
      debugPrint('[SESSION MANAGER] Cleared session.');
    }
  }

  /// Ensure we have a valid stored native backend JWT.
  static Future<String?> ensureBackendToken({dynamic dio}) async {
    final currentToken = await getToken();
    if (currentToken != null && currentToken.isNotEmpty) {
      return currentToken;
    }
    return null;
  }

  /// Obtain a fresh Firebase ID token for Firebase-authenticated users only.
  /// Never writes a Firebase ID token into backend JWT storage or replays passwords.
  static Future<String?> refreshFirebaseIdToken({
    firebase_auth.FirebaseAuth? firebaseAuth,
  }) async {
    if (_refreshCompleter != null && !_refreshCompleter!.isCompleted) {
      return _refreshCompleter!.future;
    }

    final completer = Completer<String?>();
    _refreshCompleter = completer;

    try {
      final fbUser =
          (firebaseAuth ?? firebase_auth.FirebaseAuth.instance).currentUser;
      if (fbUser == null) {
        completer.complete(null);
        return null;
      }
      final fbToken = await fbUser.getIdToken(true);
      final normalized =
          (fbToken != null && fbToken.trim().isNotEmpty) ? fbToken.trim() : null;
      completer.complete(normalized);
      return normalized;
    } catch (e) {
      debugPrint('[SESSION MANAGER] Firebase token refresh failed: $e');
      if (!completer.isCompleted) {
        completer.complete(null);
      }
      return null;
    } finally {
      if (identical(_refreshCompleter, completer)) {
        _refreshCompleter = null;
      }
    }
  }

  /// Backend JWTs do not have a refresh-token endpoint and passwords are never stored.
  /// Returns null safely so callers fall back to Firebase ID token flow or re-login.
  static Future<String?> refreshBackendToken({dynamic dio}) async {
    return null;
  }
}
