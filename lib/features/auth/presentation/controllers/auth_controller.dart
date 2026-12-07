import 'dart:async';
import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/foundation.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/providers/firebase_providers.dart';
import 'package:turf_app/core/services/local_chat_storage.dart';
import 'package:turf_app/core/services/notification_service.dart';
import 'package:turf_app/core/services/realtime_service.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/admin/presentation/controllers/user_management_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_navigation.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';
import 'package:turf_app/features/booking/data/repositories/booking_repository.dart';
import 'package:turf_app/features/coach/presentation/screens/coach_booking_screen.dart';
import 'package:turf_app/features/home/data/match_repository.dart';
import 'package:turf_app/features/home/data/repositories/match_repository.dart'
    as match_providers;
import 'package:turf_app/features/rental/presentation/screens/rental_screen.dart';
import 'package:turf_app/features/stocks/presentation/screens/stock_shares_screen.dart';
import 'package:turf_app/features/team/presentation/screens/team_dashboard_screen.dart';
import 'package:turf_app/features/tournament/data/tournament_repository.dart';
import 'package:turf_app/features/turf_details/data/repositories/favorite_repository.dart';
import 'package:turf_app/features/turf_details/data/repositories/turf_repository.dart';
import 'package:turf_app/features/wallet/presentation/controllers/wallet_provider.dart';

part 'auth_controller.g.dart';

@riverpod
class AuthController extends _$AuthController {
  @override
  FutureOr<void> build() {
    // Initial state is idle
  }

  /// Centralized, idempotent cleanup of all local user-specific state and caches.
  Future<void> _clearLocalUserState({bool preserveFirebaseSession = false}) async {
    try {
      ref.read(realtimeServiceProvider).disconnectAll();
    } catch (_) {}

    try {
      MatchRepository.instance.clearUserState();
    } catch (_) {}

    try {
      TournamentRepository.instance.clearUserState();
    } catch (_) {}

    try {
      await LocalChatStorage.clearAll();
    } catch (_) {}

    try {
      if (ref.exists(walletProvider)) {
        ref.read(walletProvider.notifier).reset();
      }
    } catch (_) {}

    try {
      await SessionManager.clearSession();
    } catch (_) {}

    if (!preserveFirebaseSession) {
      try {
        await ref.read(authRepositoryProvider).signOut();
      } catch (_) {}
    }

    try {
      ref.invalidate(fetchUserProfileProvider);
      ref.invalidate(fetchMyBookingsProvider);
      ref.invalidate(fetchMyFavoritesProvider);
      ref.invalidate(fetchMyTurfsProvider);
      ref.invalidate(fetchTurfStatsProvider);
      ref.invalidate(fetchAllUsersProvider);
      ref.invalidate(match_providers.fetchMatchesProvider);
      ref.invalidate(fetchStocksProvider);
      ref.invalidate(fetchTeamsProvider);
      ref.invalidate(fetchCoachesProvider);
      ref.invalidate(fetchRentalsProvider);
    } catch (_) {}
  }

  Future<String?> login(String email, String password) async {
    final keepAliveLink = ref.keepAlive();
    try {
      state = const AsyncValue.loading();
      final cleanEmail = email.trim().toLowerCase();
      final cleanPassword = password.trim();

      if (cleanEmail.isEmpty || cleanPassword.isEmpty) {
        state = const AsyncValue.error('Please enter email and password', StackTrace.empty);
        return null;
      }

      // Tier 1: Direct FastAPI backend login
      try {
        final dio = ref.read(dioClientProvider);
        final response = await dio.post('/auth/login', data: {
          'email': cleanEmail,
          'password': cleanPassword,
        });

        final token = response.data['access_token'];
        if (token != null) {
          final uName = response.data['user']?['full_name']?.toString() ??
              response.data['user']?['username']?.toString() ??
              cleanEmail.split('@')[0];
          await _clearLocalUserState();
          await SessionManager.saveSession(
            token: token.toString(),
            email: cleanEmail,
            username: uName,
          );
          final authEpoch = SessionManager.sessionEpoch;
          ref.invalidate(fetchUserProfileProvider);
          ref.read(realtimeServiceProvider).reconnectAll();

          // Best-effort background sync with Firebase Auth
          unawaited(
            ref
                .read(authRepositoryProvider)
                .loginWithEmail(cleanEmail, cleanPassword)
                .then((_) async {
                  if (SessionManager.sessionEpoch != authEpoch &&
                      SessionManager.email?.toLowerCase() != cleanEmail) {
                    try {
                      await ref.read(authRepositoryProvider).signOut();
                    } catch (_) {}
                  }
                }, onError: (_) => null),
          );

          final role = response.data['user']?['role']?.toString() ?? 'user';
          state = const AsyncValue.data(null);
          return role;
        }
      } on DioException catch (dioErr) {
        final statusCode = dioErr.response?.statusCode;
        debugPrint('[BACKEND LOGIN NOTE] /auth/login status: $statusCode');

        // Only fall back to Firebase Auth when backend rejects credentials / user missing;
        // surface connectivity, timeout, rate-limit, and 5xx errors accurately.
        if (statusCode != 401 && statusCode != 404) {
          final data = dioErr.response?.data;
          final detail = (data is Map && data['detail'] != null)
              ? data['detail'].toString().trim()
              : '';
          final isNetworkOrTimeout = statusCode == null ||
              dioErr.type == DioExceptionType.connectionTimeout ||
              dioErr.type == DioExceptionType.receiveTimeout ||
              dioErr.type == DioExceptionType.sendTimeout ||
              dioErr.type == DioExceptionType.connectionError;

          final errMsg = detail.isNotEmpty
              ? detail
              : isNetworkOrTimeout
                  ? 'Unable to reach server. Please check your connection and try again.'
                  : statusCode == 429
                      ? 'Too many login attempts. Please wait and try again.'
                      : 'Unable to sign in right now. Please try again.';
          state = AsyncValue.error(errMsg, StackTrace.current);
          return null;
        }
      } catch (e) {
        debugPrint('[BACKEND LOGIN NOTE] /auth/login err: $e');
      }

      // Tier 2: Firebase Auth fallback (for users registered through Firebase Auth)
      try {
        final fbResult = await ref.read(authRepositoryProvider).loginWithEmail(cleanEmail, cleanPassword);
        final fbUser = fbResult.fold((l) => null, (r) => r.user);

        if (fbUser != null) {
          debugPrint('[FIREBASE AUTH SUCCESS] Logged in via Firebase UID: ${fbUser.uid}');

          // Sync with backend database using authenticated Firebase ID token
          try {
            await _clearLocalUserState(preserveFirebaseSession: true);
            final dio = ref.read(dioClientProvider);
            final profile = await syncFirebaseUserProfile(dio, fbUser);
            ref.invalidate(fetchUserProfileProvider);
            ref.read(realtimeServiceProvider).reconnectAll();
            state = const AsyncValue.data(null);
            return profile.role;
          } on ProfileSyncException catch (syncErr) {
            debugPrint('[BACKEND SYNC ERROR] ${syncErr.message}');
            await _clearLocalUserState();
            state = AsyncValue.error(syncErr.message, StackTrace.current);
            return null;
          } catch (syncErr) {
            debugPrint('[BACKEND SYNC ERROR] $syncErr');
            await _clearLocalUserState();
            state = AsyncValue.error(
              'Unable to synchronize your account profile. Please try again.',
              StackTrace.current,
            );
            return null;
          }
        }
      } catch (fbErr) {
        debugPrint('[FIREBASE AUTH EXCEPTION] $fbErr');
      }

      // Tier 3: Neither succeeded -> clear error state and stop spinning
      state = const AsyncValue.error('Invalid email or password', StackTrace.empty);
      return null;
    } finally {
      keepAliveLink.close();
    }
  }

  Future<String?> loginWithPhone(String phoneNumber, String password) async {
    final cleanDigits = phoneNumber.replaceAll(RegExp(r'[^0-9]'), '');
    final email = '$cleanDigits@turfapp.com';
    return login(email, password);
  }

  Future<String?> signUp(String email, String password, String username, String contact) async {
    final keepAliveLink = ref.keepAlive();
    try {
      state = const AsyncValue.loading();
      final cleanEmail = email.trim().toLowerCase();
      final cleanPassword = password.trim();
      final cleanUsername = username.trim();
      final cleanContact = contact.trim();

      final dio = ref.read(dioClientProvider);

      try {
        final registerRes = await dio.post('/auth/register', data: {
          'email': cleanEmail,
          'password': cleanPassword,
          'full_name': cleanUsername.isNotEmpty ? cleanUsername : 'User',
          'phone': cleanContact.isNotEmpty ? cleanContact : null,
        });

        final token = registerRes.data['access_token'];
        if (token != null) {
          final uName = registerRes.data['user']?['full_name']?.toString() ??
              (cleanUsername.isNotEmpty ? cleanUsername : cleanEmail.split('@')[0]);
          await _clearLocalUserState();
          await SessionManager.saveSession(
            token: token.toString(),
            email: cleanEmail,
            username: uName,
          );
          final authEpoch = SessionManager.sessionEpoch;
          ref.invalidate(fetchUserProfileProvider);
          ref.read(realtimeServiceProvider).reconnectAll();

          // Best-effort Firebase Auth signup after backend registration succeeds
          unawaited(
            ref
                .read(authRepositoryProvider)
                .signUpWithEmail(cleanEmail, cleanPassword, cleanUsername, cleanContact)
                .then((_) async {
                  if (SessionManager.sessionEpoch != authEpoch &&
                      SessionManager.email?.toLowerCase() != cleanEmail) {
                    try {
                      await ref.read(authRepositoryProvider).signOut();
                    } catch (_) {}
                  }
                }, onError: (_) => null),
          );

          final role = registerRes.data['user']?['role']?.toString() ?? 'user';
          state = const AsyncValue.data(null);
          return role;
        }

        state = AsyncValue.error('Signup failed. Please try again.', StackTrace.current);
        return null;
      } on DioException catch (e) {
        String msg = 'Signup failed. Please try again.';
        if (e.response?.data != null && e.response?.data is Map) {
          msg = e.response?.data['detail']?.toString() ?? msg;
        }
        if (msg.toLowerCase().contains('invalid email or password')) {
          msg = 'An account with this email may already exist. Please try logging in.';
        }
        state = AsyncValue.error(msg, StackTrace.current);
        return null;
      } catch (e) {
        state = AsyncValue.error('Signup error: $e', StackTrace.current);
        return null;
      }
    } finally {
      keepAliveLink.close();
    }
  }

  Future<void> signInWithGoogle() async {
    final keepAliveLink = ref.keepAlive();
    try {
      state = const AsyncValue.loading();
      final result = await ref.read(authRepositoryProvider).signInWithGoogle();

      await result.fold(
        (failure) async {
          state = AsyncValue.error(failure.message, StackTrace.current);
        },
        (userCredential) async {
          final fbUser = userCredential.user;
          if (fbUser == null) {
            state = AsyncValue.error(
              'Google authentication did not return an account. Please try again.',
              StackTrace.current,
            );
            return;
          }
          try {
            await _clearLocalUserState(preserveFirebaseSession: true);
            await syncFirebaseUserProfile(ref.read(dioClientProvider), fbUser);
            ref.invalidate(fetchUserProfileProvider);
            ref.read(realtimeServiceProvider).reconnectAll();
            state = const AsyncValue.data(null);
          } on ProfileSyncException catch (syncErr) {
            await _clearLocalUserState();
            state = AsyncValue.error(syncErr.message, StackTrace.current);
          } catch (_) {
            await _clearLocalUserState();
            state = AsyncValue.error(
              'Unable to synchronize your Google account profile. Please try again.',
              StackTrace.current,
            );
          }
        },
      );
    } finally {
      keepAliveLink.close();
    }
  }

  Future<Map<String, dynamic>> _fallbackToBackendOtp(
    String formattedPhone, {
    String? firebaseError,
  }) async {
    final backendResult = await sendOtp(formattedPhone);
    if (backendResult['success'] == true) {
      return {
        ...backendResult,
        'method': 'backend_fallback',
        if (firebaseError != null) 'firebaseError': firebaseError,
      };
    }
    return {
      'success': false,
      'error': backendResult['error'] ??
          firebaseError ??
          'Unable to send verification code. Please try again.',
      'method': 'backend_fallback',
    };
  }

  Future<Map<String, dynamic>> sendOtpUnified(
    String phoneNumber, {
    Duration firebaseTimeout = const Duration(seconds: 10),
  }) async {
    final completer = Completer<Map<String, dynamic>>();
    bool resolved = false;
    bool completionInFlight = false;
    Timer? timeoutTimer;

    final cleanPhone = normalizePhoneWithDialCode(phoneNumber, '+91');
    final formattedPhone = cleanPhone ?? '+${phoneNumber.replaceAll(RegExp(r'[^0-9]'), '')}';
    final normalizedDigits = formattedPhone.replaceAll(RegExp(r'[^0-9]'), '');
    if (normalizedDigits.length < 8 || normalizedDigits.length > 15) {
      return {
        'success': false,
        'error': 'Please enter a valid phone number (8 to 15 digits)',
      };
    }

    void finish(Map<String, dynamic> payload) {
      if (!resolved) {
        resolved = true;
        timeoutTimer?.cancel();
        completer.complete(payload);
      }
    }

    timeoutTimer = Timer(firebaseTimeout, () async {
      if (resolved || completionInFlight) return;
      completionInFlight = true;
      final fallback = await _fallbackToBackendOtp(formattedPhone);
      finish(fallback);
    });

    try {
      final repo = ref.read(authRepositoryProvider);
      await repo.sendPhoneOtp(
        phoneNumber: formattedPhone,
        onCodeSent: (verificationId, resendToken) {
          if (resolved || completionInFlight) return;
          finish({
            'success': true,
            'verificationId': verificationId,
            'resendToken': resendToken,
            'method': 'firebase_sms',
          });
        },
        onVerificationFailed: (error) async {
          if (resolved || completionInFlight) return;
          completionInFlight = true;
          debugPrint('[FIREBASE PHONE AUTH] ${error.message}');
          final fallback = await _fallbackToBackendOtp(
            formattedPhone,
            firebaseError: error.message,
          );
          finish(fallback);
        },
        onVerificationCompleted: (credential) async {
          if (resolved || completionInFlight) return;
          completionInFlight = true;
          timeoutTimer?.cancel();
          state = const AsyncValue.loading();

          final fbResult = await repo.signInWithPhoneCredential(credential);
          await fbResult.fold(
            (failure) async {
              debugPrint('[FIREBASE INSTANT VERIFY ERROR] ${failure.message}');
              state = AsyncValue.error(failure.message, StackTrace.current);
              finish({
                'success': false,
                'autoVerified': false,
                'method': 'firebase_sms',
                'error': failure.message,
              });
            },
            (userCredential) async {
              final fbUser = userCredential.user;
              if (fbUser == null) {
                const msg = 'Firebase instant verification did not return a user session.';
                state = AsyncValue.error(msg, StackTrace.current);
                finish({
                  'success': false,
                  'autoVerified': false,
                  'method': 'firebase_sms',
                  'error': msg,
                });
                return;
              }
              try {
                await _clearLocalUserState(preserveFirebaseSession: true);
                await syncFirebaseUserProfile(ref.read(dioClientProvider), fbUser);
                ref.invalidate(fetchUserProfileProvider);
                ref.read(realtimeServiceProvider).reconnectAll();
                state = const AsyncValue.data(null);
                finish({
                  'success': true,
                  'autoVerified': true,
                  'method': 'firebase_auto_verified',
                });
              } on ProfileSyncException catch (syncErr) {
                await _clearLocalUserState();
                state = AsyncValue.error(syncErr.message, StackTrace.current);
                finish({
                  'success': false,
                  'autoVerified': false,
                  'method': 'firebase_sms',
                  'error': syncErr.message,
                });
              } catch (_) {
                await _clearLocalUserState();
                const msg = 'Unable to synchronize your verified phone account. Please try again.';
                state = AsyncValue.error(msg, StackTrace.current);
                finish({
                  'success': false,
                  'autoVerified': false,
                  'method': 'firebase_sms',
                  'error': msg,
                });
              }
            },
          );
        },
        onCodeAutoRetrievalTimeout: (verificationId) {
          if (verificationId.isNotEmpty && !resolved && !completionInFlight) {
            finish({
              'success': true,
              'verificationId': verificationId,
              'method': 'firebase_sms',
            });
          }
        },
      );
    } catch (e) {
      if (!resolved && !completionInFlight) {
        completionInFlight = true;
        debugPrint('[FIREBASE EXCEPTION] $e');
        final fallback = await _fallbackToBackendOtp(formattedPhone);
        finish(fallback);
      }
    }

    return completer.future;
  }

  Future<Map<String, dynamic>> sendOtp(String identifier) async {
    try {
      final dio = ref.read(dioClientProvider);
      final response = await dio.post('/auth/send-otp', data: {'identifier': identifier});
      final data = response.data;
      if (data is Map && data['success'] == true) {
        final devOtp = (data['dev_mode'] == true && data['otp'] != null)
            ? data['otp'].toString()
            : null;
        return {
          'success': true,
          if (devOtp != null) 'otp': devOtp,
          if (data['message'] != null) 'message': data['message'].toString(),
        };
      }
      return {
        'success': false,
        'error': 'Failed to dispatch verification code.',
      };
    } on DioException catch (e) {
      String msg = 'Failed to dispatch verification code.';
      if (e.response?.data is Map && e.response?.data['detail'] != null) {
        msg = e.response!.data['detail'].toString();
      }
      return {
        'success': false,
        'error': msg,
      };
    } catch (_) {
      return {
        'success': false,
        'error': 'Failed to dispatch verification code.',
      };
    }
  }

  Future<bool> verifyOtp(
    String identifier,
    String code, {
    String? verificationId,
    bool isFirebase = false,
  }) async {
    final keepAliveLink = ref.keepAlive();
    try {
      state = const AsyncValue.loading();
      final trimmedCode = code.trim();
      if (trimmedCode.isEmpty) {
        state = AsyncValue.error('Please enter the verification code.', StackTrace.current);
        return false;
      }

      final useFirebasePhoneAuth =
          isFirebase || (verificationId != null && verificationId.isNotEmpty);

      if (useFirebasePhoneAuth) {
        if (verificationId == null || verificationId.isEmpty) {
          state = AsyncValue.error(
            'Missing Firebase verification session. Please resend the code.',
            StackTrace.current,
          );
          return false;
        }

        final repo = ref.read(authRepositoryProvider);
        final fbResult = await repo.verifyPhoneOtp(
          verificationId: verificationId,
          smsCode: trimmedCode,
        );

        return await fbResult.fold(
          (failure) async {
            state = AsyncValue.error(failure.message, StackTrace.current);
            return false;
          },
          (credential) async {
            final fbUser = credential.user;
            if (fbUser == null) {
              state = AsyncValue.error(
                'Firebase phone verification did not return a user session.',
                StackTrace.current,
              );
              return false;
            }
            try {
              await _clearLocalUserState(preserveFirebaseSession: true);
              await syncFirebaseUserProfile(ref.read(dioClientProvider), fbUser);
              ref.invalidate(fetchUserProfileProvider);
              ref.read(realtimeServiceProvider).reconnectAll();
              state = const AsyncValue.data(null);
              return true;
            } on ProfileSyncException catch (syncErr) {
              await _clearLocalUserState();
              state = AsyncValue.error(syncErr.message, StackTrace.current);
              return false;
            } catch (_) {
              await _clearLocalUserState();
              state = AsyncValue.error(
                'Unable to synchronize your verified phone account. Please try again.',
                StackTrace.current,
              );
              return false;
            }
          },
        );
      }

      try {
        final dio = ref.read(dioClientProvider);
        final response = await dio.post('/auth/verify-otp', data: {
          'identifier': identifier,
          'code': trimmedCode,
          'role': 'user',
        });
        final token = response.data['access_token'];
        if (token != null) {
          final userData = response.data['user'] is Map
              ? Map<String, dynamic>.from(response.data['user'] as Map)
              : null;
          final uEmail = userData?['email']?.toString() ??
              (identifier.contains('@') ? identifier : null);
          final uName = userData?['full_name']?.toString();
          await _clearLocalUserState();
          await SessionManager.saveSession(
            token: token.toString(),
            email: uEmail,
            username: uName,
          );
          ref.invalidate(fetchUserProfileProvider);
          ref.read(realtimeServiceProvider).reconnectAll();
          state = const AsyncValue.data(null);
          return true;
        }
        state = AsyncValue.error('Verification failed. Please try again.', StackTrace.current);
        return false;
      } on DioException catch (e) {
        String msg = 'Invalid or expired verification code.';
        if (e.response?.data is Map && e.response?.data['detail'] != null) {
          msg = e.response!.data['detail'].toString();
        }
        debugPrint('[AUTH OTP VERIFY ERROR] $msg');
        state = AsyncValue.error(msg, StackTrace.current);
        return false;
      } catch (e) {
        debugPrint('[AUTH OTP VERIFY ERROR] $e');
        state = AsyncValue.error('Verification failed. Please try again.', StackTrace.current);
        return false;
      }
    } finally {
      keepAliveLink.close();
    }
  }

  Future<void> logout({bool skipBackendRequest = false}) async {
    final keepAliveLink = ref.keepAlive();
    try {
      if (!skipBackendRequest) {
        try {
          String? logoutToken = await SessionManager.getToken();
          if (logoutToken == null || logoutToken.isEmpty) {
            firebase_auth.User? fbUser;
            try {
              fbUser = ref.read(firebaseAuthProvider).currentUser;
            } catch (_) {}
            if (fbUser != null) {
              final fbToken = await fbUser.getIdToken();
              if (fbToken != null && fbToken.trim().isNotEmpty) {
                logoutToken = fbToken.trim();
              }
            }
          }
          if (logoutToken != null && logoutToken.isNotEmpty) {
            try {
              await ref
                  .read(notificationServiceProvider.notifier)
                  .unregisterCurrentToken(authToken: logoutToken)
                  .timeout(const Duration(seconds: 2));
            } catch (_) {}
            final dio = ref.read(dioClientProvider);
            await dio
                .post(
                  '/auth/logout',
                  options: Options(
                    headers: {'Authorization': 'Bearer $logoutToken'},
                    sendTimeout: const Duration(seconds: 2),
                    receiveTimeout: const Duration(seconds: 2),
                  ),
                )
                .timeout(const Duration(seconds: 2));
          }
        } catch (_) {}
      }
      await _clearLocalUserState();
    } finally {
      keepAliveLink.close();
    }
  }
}
