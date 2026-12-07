import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/auth/domain/models/user_profile.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';

part 'user_provider.g.dart';

class ProfileSyncException implements Exception {
  final String message;
  final int? statusCode;

  const ProfileSyncException(this.message, {this.statusCode});

  @override
  String toString() => message;
}

String _extractDetail(dynamic data, String fallback) {
  if (data is Map && data['detail'] != null) {
    final detail = data['detail'].toString().trim();
    if (detail.isNotEmpty) return detail;
  }
  return fallback;
}

void _cacheProfileUsername(UserProfile profile) {
  final rawName = profile.fullName?.trim();
  if (rawName != null &&
      rawName.isNotEmpty &&
      rawName.toLowerCase() != 'user' &&
      rawName.toLowerCase() != 'player') {
    SessionManager.setUsername(rawName);
  } else if (profile.email != null && profile.email!.contains('@')) {
    SessionManager.setUsername(profile.email!.split('@')[0]);
  }
}

/// Synchronizes a Firebase-authenticated customer with the backend using a verified Firebase ID token.
/// Throws [ProfileSyncException] if verification, registration, or profile lookup fails.
Future<UserProfile> syncFirebaseUserProfile(
  Dio dio,
  firebase_auth.User user,
) async {
  final idToken = await user.getIdToken();
  if (idToken == null || idToken.isEmpty) {
    throw const ProfileSyncException(
      'Unable to obtain a verified Firebase token. Please sign in again.',
    );
  }

  final fbOptions = Options(headers: {'Authorization': 'Bearer $idToken'});

  try {
    final response = await dio.get('/users/me', options: fbOptions);
    final profile = UserProfile.fromJson(response.data);
    _cacheProfileUsername(profile);
    return profile;
  } on DioException catch (e) {
    final status = e.response?.statusCode;
    if (status == 404) {
      try {
        final syncResponse = await dio.post(
          '/users/',
          data: {
            'firebase_uid': user.uid,
            'email': user.email,
            'full_name': (user.displayName != null && user.displayName!.isNotEmpty)
                ? user.displayName
                : 'New User',
            'phone': user.phoneNumber,
          },
          options: fbOptions,
        );
        final profile = UserProfile.fromJson(syncResponse.data);
        _cacheProfileUsername(profile);
        return profile;
      } on DioException catch (syncErr) {
        final syncStatus = syncErr.response?.statusCode;
        final detail = _extractDetail(syncErr.response?.data, '');
        if (syncStatus == 409) {
          try {
            final retryRes = await dio.get('/users/me', options: fbOptions);
            final profile = UserProfile.fromJson(retryRes.data);
            _cacheProfileUsername(profile);
            return profile;
          } catch (_) {
            throw ProfileSyncException(
              detail.isNotEmpty
                  ? detail
                  : 'An account with this email or phone already exists. Please sign in with your existing method.',
              statusCode: 409,
            );
          }
        }
        if (syncStatus == 403) {
          throw ProfileSyncException(
            detail.toLowerCase().contains('verified') ||
                    detail.toLowerCase().contains('email')
                ? 'Please verify your Firebase email address before continuing. Check your inbox and try again.'
                : (detail.isNotEmpty
                    ? detail
                    : 'Account verification required before registering.'),
            statusCode: 403,
          );
        }
        throw ProfileSyncException(
          detail.isNotEmpty
              ? detail
              : 'Unable to complete account setup. Please try again.',
          statusCode: syncStatus,
        );
      }
    }

    final detail = _extractDetail(e.response?.data, '');
    if (status == 403) {
      throw ProfileSyncException(
        detail.isNotEmpty
            ? detail
            : 'Please verify your Firebase email address before continuing.',
        statusCode: 403,
      );
    }
    throw ProfileSyncException(
      detail.isNotEmpty
          ? detail
          : 'Unable to synchronize your account profile. Please try again.',
      statusCode: status,
    );
  } catch (e) {
    if (e is ProfileSyncException) rethrow;
    throw const ProfileSyncException(
      'Unable to synchronize your account profile. Please try again.',
    );
  }
}

@riverpod
Future<UserProfile?> fetchUserProfile(Ref ref) async {
  final dio = ref.watch(dioClientProvider);
  final authState = ref.watch(authStateChangesProvider);

  // Check Firebase auth state and persistent session token
  final user = authState.valueOrNull;
  final storedToken = await SessionManager.getToken();

  if (user == null && (storedToken == null || storedToken.isEmpty)) {
    return null;
  }

  try {
    if (storedToken != null && storedToken.isNotEmpty) {
      final response = await dio.get('/users/me');
      final profile = UserProfile.fromJson(response.data);
      _cacheProfileUsername(profile);
      return profile;
    }
    if (user != null) {
      return await syncFirebaseUserProfile(dio, user);
    }
    return null;
  } on ProfileSyncException catch (syncErr) {
    final status = syncErr.statusCode;
    if (status == 401 || status == 403 || status == 404) {
      debugPrint('fetchUserProfile auth/missing error ($status): ${syncErr.message}');
      return null;
    }
    debugPrint('fetchUserProfile transient sync error ($status): ${syncErr.message}');
    rethrow;
  } on DioException catch (e) {
    final status = e.response?.statusCode;
    if (status == 404 && user != null) {
      try {
        return await syncFirebaseUserProfile(dio, user);
      } on ProfileSyncException catch (syncErr) {
        final syncStatus = syncErr.statusCode;
        if (syncStatus == null ||
            syncStatus >= 500 ||
            syncStatus == 408 ||
            syncStatus == 429) {
          rethrow;
        }
        debugPrint('Sync failed ($syncStatus): $syncErr');
        return null;
      } catch (syncErr) {
        debugPrint('Sync failed transiently: $syncErr');
        throw const ProfileSyncException('Temporary profile synchronization error.');
      }
    }
    if (status == 401 || status == 403 || status == 404) {
      debugPrint('fetchUserProfile auth error ($status): $e');
      return null;
    }
    debugPrint('fetchUserProfile transient error ($status): $e');
    throw ProfileSyncException(
      'Temporary error verifying session.',
      statusCode: status,
    );
  } catch (e) {
    debugPrint('fetchUserProfile unexpected transient error: $e');
    throw ProfileSyncException('Temporary error verifying session: $e');
  }
}

final currentUserProvider = Provider<UserProfile?>((ref) {
  return ref.watch(fetchUserProfileProvider).valueOrNull;
});
