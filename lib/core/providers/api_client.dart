import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:turf_app/core/constants/api_constants.dart';
import 'package:turf_app/core/providers/firebase_providers.dart';
import 'package:turf_app/core/services/session_manager.dart';

part 'api_client.g.dart';

firebase_auth.FirebaseAuth? _resolveFirebaseAuth(Ref ref) {
  try {
    return ref.read(firebaseAuthProvider);
  } catch (_) {
    return null;
  }
}

@riverpod
Dio dioClient(Ref ref) {
  final options = BaseOptions(
    baseUrl: ApiConstants.baseUrl,
    connectTimeout: const Duration(milliseconds: ApiConstants.connectTimeout),
    receiveTimeout: const Duration(milliseconds: ApiConstants.receiveTimeout),
    contentType: 'application/json',
  );

  final dio = Dio(options);

  dio.interceptors.add(
    InterceptorsWrapper(
      onRequest: (options, handler) async {
        final path = options.path;
        final requiresAuthEvenUnderAuthPrefix =
            path.contains('/auth/change-password') ||
                path.contains('/auth/logout') ||
                path.contains('/auth/owner-application');
        final isAuthOrPublic = !requiresAuthEvenUnderAuthPrefix &&
            (path.contains('/auth/') || path.contains('check-availability'));

        final hasAuthHeader = options.headers['Authorization'] != null &&
            options.headers['Authorization'].toString().isNotEmpty;

        if (!isAuthOrPublic && !hasAuthHeader) {
          // 1. Check stored native backend JWT
          final token = await SessionManager.ensureBackendToken(dio: dio);
          if (token != null && token.isNotEmpty) {
            options.headers['Authorization'] = 'Bearer $token';
            return handler.next(options);
          }

          // 2. Fallback to Firebase ID token if authenticated with Firebase
          try {
            final user = _resolveFirebaseAuth(ref)?.currentUser;
            if (user != null) {
              final fbToken = await user.getIdToken();
              if (fbToken != null && fbToken.trim().isNotEmpty) {
                options.headers['Authorization'] = 'Bearer ${fbToken.trim()}';
              }
            }
          } catch (_) {}
        }

        return handler.next(options);
      },
      onError: (e, handler) async {
        final url = e.requestOptions.uri.toString();
        final status = e.response?.statusCode;
        final isRetry = e.requestOptions.extra['is_token_retry'] == true;
        final isAuthOrPublic = url.contains('/auth/') ||
            url.contains('check-availability');

        // Only handle confirmed 401 auth rejections on non-auth endpoints;
        // never clear session on timeouts, network errors (status == null), or 5xx responses.
        if (status == 401 && !isAuthOrPublic) {
          final fbAuth = _resolveFirebaseAuth(ref);
          if (!isRetry) {
            final hadStoredJwt = SessionManager.hasActiveSession;
            // Try safe Firebase ID token refresh first for Firebase-authenticated sessions
            final fbToken = await SessionManager.refreshFirebaseIdToken(
              firebaseAuth: fbAuth,
            );
            if (fbToken != null && fbToken.isNotEmpty) {
              if (hadStoredJwt) {
                await SessionManager.clearSession();
              }
              try {
                final retryOptions = e.requestOptions;
                retryOptions.extra['is_token_retry'] = true;
                retryOptions.headers['Authorization'] = 'Bearer $fbToken';
                final response = await dio.fetch(retryOptions);
                return handler.resolve(response);
              } on DioException catch (retryErr) {
                return handler.next(retryErr);
              } catch (_) {}
            }

            // No Firebase refresh path -> backend JWT refresh returns null safely;
            // clear the confirmed expired/revoked session so router redirects to /login.
            await SessionManager.refreshBackendToken(dio: dio);
            await SessionManager.clearSession();
            try {
              await fbAuth?.signOut();
            } catch (_) {}
          } else {
            await SessionManager.clearSession();
            try {
              await fbAuth?.signOut();
            } catch (_) {}
          }
        }

        debugPrint('API Error [$status] at $url: ${e.message}');
        if (e.response?.data != null) {
          debugPrint('Error Data: ${e.response?.data}');
        }
        return handler.next(e);
      },
    ),
  );

  return dio;
}

final apiClientProvider = dioClientProvider;

