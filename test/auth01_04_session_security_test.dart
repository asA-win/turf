import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:fpdart/fpdart.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:turf_app/core/error/failure.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/providers/firebase_providers.dart';
import 'package:turf_app/core/services/local_chat_storage.dart';
import 'package:turf_app/core/services/realtime_service.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/auth/domain/models/user_profile.dart';
import 'package:turf_app/features/auth/domain/repositories/auth_repository.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_navigation.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';
import 'package:turf_app/features/auth/presentation/screens/login_screen.dart';
import 'package:turf_app/features/auth/presentation/screens/otp_verification_screen.dart';
import 'package:turf_app/features/auth/presentation/screens/signup_screen.dart';
import 'package:turf_app/features/coach/presentation/screens/coach_booking_screen.dart';
import 'package:turf_app/features/home/data/match_repository.dart';
import 'package:turf_app/features/rental/presentation/screens/rental_screen.dart';
import 'package:turf_app/features/stocks/presentation/screens/stock_shares_screen.dart';
import 'package:turf_app/features/team/presentation/screens/team_dashboard_screen.dart';
import 'package:turf_app/features/tournament/data/tournament_repository.dart';
import 'package:turf_app/features/wallet/presentation/controllers/wallet_provider.dart';
import 'package:turf_app/router.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

class _InMemorySecureStore implements SecureTokenStore {
  final Map<String, String> values = {};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async {
    values[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    values.remove(key);
  }
}

class _FakeFirebaseUser extends Fake implements firebase_auth.User {
  _FakeFirebaseUser({
    required this.uidValue,
    this.emailValue,
  });

  final String uidValue;
  final String? emailValue;
  int getIdTokenCalls = 0;
  int forceRefreshCalls = 0;
  bool lastForceRefresh = false;

  @override
  String get uid => uidValue;

  @override
  String? get email => emailValue;

  @override
  String? get displayName => null;

  @override
  String? get phoneNumber => null;

  @override
  Future<String?> getIdToken([bool forceRefresh = false]) async {
    getIdTokenCalls += 1;
    if (forceRefresh) {
      forceRefreshCalls += 1;
    }
    lastForceRefresh = forceRefresh;
    return forceRefresh ? 'fb-id-token-refreshed' : 'fb-id-token-initial';
  }
}

class _FakeFirebaseAuth extends Fake implements firebase_auth.FirebaseAuth {
  _FakeFirebaseAuth(this._user);

  firebase_auth.User? _user;
  int signOutCalls = 0;

  @override
  firebase_auth.User? get currentUser => _user;

  @override
  Future<void> signOut() async {
    signOutCalls += 1;
    _user = null;
  }
}

class _FakeUserCredential extends Fake implements firebase_auth.UserCredential {
  _FakeUserCredential(this._user);

  final firebase_auth.User? _user;

  @override
  firebase_auth.User? get user => _user;
}

class _FakePhoneAuthCredential extends Fake
    implements firebase_auth.PhoneAuthCredential {}

class _FakeAuthRepository extends Fake implements AuthRepository {
  _FakeAuthRepository({
    this.currentUser,
    this.onSendPhoneOtpFull,
    this.onSignInWithPhoneCredential,
  });

  firebase_auth.User? currentUser;
  Future<void> Function({
    required String phoneNumber,
    required Function(firebase_auth.PhoneAuthCredential credential)
        onVerificationCompleted,
    required Function(firebase_auth.FirebaseAuthException error)
        onVerificationFailed,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(String verificationId) onCodeAutoRetrievalTimeout,
  })? onSendPhoneOtpFull;
  Future<Either<Failure, firebase_auth.UserCredential>> Function(
    firebase_auth.PhoneAuthCredential credential,
  )? onSignInWithPhoneCredential;

  int signOutCalls = 0;

  @override
  Stream<firebase_auth.User?> get authStateChanges => Stream.value(currentUser);

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> loginWithEmail(
    String email,
    String password,
  ) async =>
      left(AuthFailure('not mocked'));

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> signUpWithEmail(
    String email,
    String password,
    String username,
    String contact,
  ) async =>
      left(AuthFailure('not mocked'));

  @override
  Future<Either<Failure, void>> signOut() async {
    signOutCalls += 1;
    currentUser = null;
    return right(null);
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> verifyPhoneOtp({
    required String verificationId,
    required String smsCode,
  }) async {
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<void> sendPhoneOtp({
    required String phoneNumber,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(firebase_auth.FirebaseAuthException error)
        onVerificationFailed,
    required Function(firebase_auth.PhoneAuthCredential credential)
        onVerificationCompleted,
    required Function(String verificationId) onCodeAutoRetrievalTimeout,
    int? resendToken,
  }) async {
    if (onSendPhoneOtpFull != null) {
      await onSendPhoneOtpFull!(
        phoneNumber: phoneNumber,
        onVerificationCompleted: onVerificationCompleted,
        onVerificationFailed: onVerificationFailed,
        onCodeSent: onCodeSent,
        onCodeAutoRetrievalTimeout: onCodeAutoRetrievalTimeout,
      );
    }
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>>
      signInWithPhoneCredential(
    firebase_auth.PhoneAuthCredential credential,
  ) async {
    if (onSignInWithPhoneCredential != null) {
      return onSignInWithPhoneCredential!(credential);
    }
    return left(AuthFailure('not mocked'));
  }
}

class _RecordedRequest {
  final String method;
  final String path;
  final dynamic data;
  final Map<String, dynamic> headers;

  _RecordedRequest(this.method, this.path, this.data, this.headers);
}

class _MockAdapter implements HttpClientAdapter {
  final List<_RecordedRequest> requests = [];
  final Map<String, dynamic> Function(RequestOptions options) handler;

  _MockAdapter(this.handler);

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    dynamic parsedData = options.data;
    if (parsedData is String) {
      try {
        parsedData = jsonDecode(parsedData);
      } catch (_) {}
    }
    requests.add(
      _RecordedRequest(
        options.method,
        options.path,
        parsedData,
        Map<String, dynamic>.from(options.headers),
      ),
    );
    final res = handler(options);
    if (res['throwTimeout'] == true) {
      throw DioException(
        requestOptions: options,
        type: DioExceptionType.connectionTimeout,
        message: 'Simulated network timeout',
      );
    }
    final status = res['status'] as int? ?? 200;
    return ResponseBody.fromString(
      jsonEncode(res['body'] ?? {}),
      status,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

Dio _buildDio(_MockAdapter adapter) {
  final dio = Dio(BaseOptions(baseUrl: 'http://test.local/api/v1'));
  dio.httpClientAdapter = adapter;
  return dio;
}

class _FakeWebSocketSink implements WebSocketSink {
  @override
  void add(dynamic data) {}

  @override
  void addError(Object error, [StackTrace? stackTrace]) {}

  @override
  Future addStream(Stream stream) async {}

  @override
  Future close([int? closeCode, String? closeReason]) async {}

  @override
  Future get done => Future.value();
}

class _FakeWebSocketChannel extends Fake implements WebSocketChannel {
  final StreamController<dynamic> _controller =
      StreamController<dynamic>.broadcast();

  @override
  int? get closeCode => null;

  @override
  Stream get stream => _controller.stream;

  @override
  WebSocketSink get sink => _FakeWebSocketSink();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late _InMemorySecureStore secureStore;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    secureStore = _InMemorySecureStore();
    SessionManager.setSecureStoreForTesting(secureStore);
    SessionManager.resetInMemoryForTesting();
    MatchRepository.instance.clearUserState();
    TournamentRepository.instance.clearUserState();
  });

  tearDown(() {
    SessionManager.setSecureStoreForTesting(null);
    SessionManager.resetInMemoryForTesting();
  });

  group('AUTH-01 & AUTH-02 — Session storage and safe refresh', () {
    test(
        'saveSession stores token exclusively in secure storage and never writes passwords or plaintext tokens',
        () async {
      SharedPreferences.setMockInitialValues({
        'auth_token': 'stale_plaintext_tok',
        'saved_auth_pwd': 'stale_plaintext_pwd',
      });

      await SessionManager.saveSession(
        token: 'jwt_secure_token_1',
        email: 'player@example.com',
        username: 'Player One',
      );

      final prefs = await SharedPreferences.getInstance();
      expect(prefs.containsKey('auth_token'), isFalse);
      expect(prefs.containsKey('saved_auth_pwd'), isFalse);
      expect(prefs.getString('saved_auth_email'), equals('player@example.com'));
      expect(prefs.getString('saved_auth_username'), equals('Player One'));
      expect(secureStore.values['auth_token'], equals('jwt_secure_token_1'));
      expect(await SessionManager.getToken(), equals('jwt_secure_token_1'));
    });

    test(
        'loadSession performs one-time migration of legacy token without overwriting existing secure token',
        () async {
      SharedPreferences.setMockInitialValues({
        'auth_token': 'legacy_pref_jwt',
        'saved_auth_pwd': 'legacy_pwd_must_be_removed',
        'saved_auth_email': 'legacy@example.com',
        'saved_auth_username': 'Legacy User',
      });
      SessionManager.resetInMemoryForTesting();

      await SessionManager.loadSession();

      var prefs = await SharedPreferences.getInstance();
      expect(secureStore.values['auth_token'], equals('legacy_pref_jwt'));
      expect(SessionManager.token, equals('legacy_pref_jwt'));
      expect(prefs.containsKey('auth_token'), isFalse);
      expect(prefs.containsKey('saved_auth_pwd'), isFalse);

      secureStore.values['auth_token'] = 'newer_secure_jwt';
      SharedPreferences.setMockInitialValues({
        'auth_token': 'older_legacy_jwt',
        'saved_auth_pwd': 'bad_legacy_pwd',
      });
      SessionManager.resetInMemoryForTesting();

      await SessionManager.loadSession();

      prefs = await SharedPreferences.getInstance();
      expect(secureStore.values['auth_token'], equals('newer_secure_jwt'));
      expect(SessionManager.token, equals('newer_secure_jwt'));
      expect(prefs.containsKey('auth_token'), isFalse);
      expect(prefs.containsKey('saved_auth_pwd'), isFalse);
    });

    test('clearSession clears all cached identity, metadata, and secure storage keys',
        () async {
      await SessionManager.saveSession(
        token: 'jwt_to_clear',
        email: 'user@example.com',
        username: 'TargetUser',
      );
      await SessionManager.clearSession();

      final prefs = await SharedPreferences.getInstance();
      expect(SessionManager.token, isNull);
      expect(SessionManager.email, isNull);
      expect(SessionManager.username, isNull);
      expect(SessionManager.hasActiveSession, isFalse);
      expect(secureStore.values.containsKey('auth_token'), isFalse);
      expect(prefs.containsKey('auth_token'), isFalse);
      expect(prefs.containsKey('saved_auth_email'), isFalse);
      expect(prefs.containsKey('saved_auth_username'), isFalse);
      expect(prefs.containsKey('saved_auth_pwd'), isFalse);
    });

    test(
        'refreshBackendToken never uses password123 or hits /auth/login, and refreshFirebaseIdToken coalesces concurrent calls',
        () async {
      final adapter = _MockAdapter((_) => {'status': 500, 'body': {}});
      final dio = _buildDio(adapter);

      await SessionManager.saveSession(
        token: 'expired_jwt',
        email: 'user@example.com',
        username: 'User',
      );

      final refreshed = await SessionManager.refreshBackendToken(dio: dio);
      expect(refreshed, isNull);
      expect(adapter.requests, isEmpty);

      final fbUser = _FakeFirebaseUser(
        uidValue: 'fb_u1',
        emailValue: 'fb@example.com',
      );
      final fbAuth = _FakeFirebaseAuth(fbUser);

      final results = await Future.wait([
        SessionManager.refreshFirebaseIdToken(firebaseAuth: fbAuth),
        SessionManager.refreshFirebaseIdToken(firebaseAuth: fbAuth),
      ]);
      expect(results, equals(['fb-id-token-refreshed', 'fb-id-token-refreshed']));
      expect(fbUser.getIdTokenCalls, equals(1));
      expect(fbUser.lastForceRefresh, isTrue);
      expect(SessionManager.token, equals('expired_jwt'));

      final missingUserRefresh = await SessionManager.refreshFirebaseIdToken(
        firebaseAuth: _FakeFirebaseAuth(null),
      );
      expect(missingUserRefresh, isNull);
    });

    test(
        'apiClient interceptor clears confirmed 401 session without clearing on timeouts or 500 errors',
        () async {
      await SessionManager.saveSession(
        token: 'jwt_active',
        email: 'player@example.com',
        username: 'Player',
      );

      int mode = 500;
      final adapter = _MockAdapter((options) {
        if (mode == 0) {
          return {'throwTimeout': true};
        }
        return {
          'status': mode,
          'body': {'detail': 'status_$mode'}
        };
      });

      final container = ProviderContainer();
      addTearDown(container.dispose);
      final dio = container.read(dioClientProvider);
      dio.httpClientAdapter = adapter;

      mode = 500;
      await expectLater(dio.get('/users/me'), throwsA(isA<DioException>()));
      expect(SessionManager.hasActiveSession, isTrue);

      mode = 0;
      await expectLater(dio.get('/users/me'), throwsA(isA<DioException>()));
      expect(SessionManager.hasActiveSession, isTrue);

      mode = 401;
      await expectLater(dio.get('/users/me'), throwsA(isA<DioException>()));
      expect(SessionManager.hasActiveSession, isFalse);
      expect(SessionManager.token, isNull);
      expect(adapter.requests.any((r) => r.path.contains('/auth/login')), isFalse);
    });
  });

  group('AUTH-04 — Logout and account-switch user state isolation', () {
    test(
        'logout clears wallet, chat, match, tournament, realtime, and session state even when offline',
        () async {
      SharedPreferences.setMockInitialValues({'theme_dark': true});

      await SessionManager.saveSession(
        token: 'user_a_jwt',
        email: 'usera@example.com',
        username: 'User A',
      );
      await LocalChatStorage.saveMessage('dm_u1_u2', {
        'id': 1,
        'sender': 'User A',
        'isMe': true,
        'text': 'Private message from A',
      });
      await LocalChatStorage.updateConversation(
        myUsername: 'user a',
        partnerUsername: 'bob',
        partnerName: 'Bob',
        lastMsg: 'Private message from A',
        time: '10:00 AM',
      );

      final adapter = _MockAdapter((options) {
        if (options.path == '/users/wallet') {
          return {
            'status': 200,
            'body': {'balance': 1250.0, 'coins': 300}
          };
        }
        if (options.path == '/users/wallet/transactions') {
          return {'status': 200, 'body': []};
        }
        if (options.path == '/matches/' || options.path == '/matches/my') {
          return {
            'status': 200,
            'body': [
              {
                'id': 55,
                'creator_id': 1,
                'team_a_name': 'User A FC',
                'team_b_name': 'Rivals',
                'status': 'live',
              }
            ]
          };
        }
        if (options.path == '/auth/logout') {
          return {'throwTimeout': true};
        }
        return {'status': 500, 'body': {}};
      });
      final dio = _buildDio(adapter);

      await MatchRepository.instance.fetchMatches(dio: dio, currentUserId: 1);
      await MatchRepository.instance.fetchMyMatches(dio: dio, currentUserId: 1);
      MatchRepository.instance
          .attachTestScoreboardChannel(_FakeWebSocketChannel());
      TournamentRepository.instance.addTournament({'id': 9, 'title': 'A Cup'});

      final fakeAuthRepo = _FakeAuthRepository();
      final realtime = RealtimeService(
        tokenProvider: ({bool forceRefresh = false}) async => 'user_a_jwt',
        channelFactory: (uri, {headers, protocols}) => _FakeWebSocketChannel(),
      );

      final container = ProviderContainer(
        overrides: [
          dioClientProvider.overrideWithValue(dio),
          authRepositoryProvider.overrideWithValue(fakeAuthRepo),
          realtimeServiceProvider.overrideWithValue(realtime),
        ],
      );
      addTearDown(container.dispose);

      // Hydrate wallet for Account A
      await container.read(walletProvider.notifier).loadWallet();
      expect(container.read(walletProvider).balance, equals(1250.0));

      realtime.connectToChannel('community');
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(realtime.isConnected('community'), isTrue);
      expect(MatchRepository.instance.allMatches, isNotEmpty);
      expect(MatchRepository.instance.myMatches, isNotEmpty);
      expect(TournamentRepository.instance.tournaments, isNotEmpty);

      // Logout while /auth/logout fails offline
      await container.read(authControllerProvider.notifier).logout();

      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getBool('theme_dark'), isTrue); // unrelated pref preserved
      expect(container.read(walletProvider).balance, equals(0.0));
      expect(container.read(walletProvider).coins, equals(50));
      expect(await LocalChatStorage.getMessages('dm_u1_u2'), isEmpty);
      expect(await LocalChatStorage.getConversations('user a'), isEmpty);
      expect(MatchRepository.instance.allMatches, isEmpty);
      expect(MatchRepository.instance.myMatches, isEmpty);
      expect(MatchRepository.instance.hasActiveScoreboardSocket, isFalse);
      expect(TournamentRepository.instance.tournaments, isEmpty);
      expect(realtime.isConnected('community'), isFalse);
      expect(SessionManager.token, isNull);
      expect(SessionManager.username, isNull);
      expect(fakeAuthRepo.signOutCalls, equals(1));
    });

    test('switching accounts clears Account A caches before Account B activates',
        () async {
      await SessionManager.saveSession(
        token: 'user_a_jwt',
        email: 'usera@example.com',
        username: 'User A',
      );
      await LocalChatStorage.saveMessage('dm_u1_u2', {
        'id': 10,
        'sender': 'User A',
        'isMe': true,
        'text': 'Secret A',
      });
      TournamentRepository.instance
          .addTournament({'id': 1, 'title': 'Secret A Tournament'});

      final adapter = _MockAdapter((options) {
        if (options.path == '/auth/login') {
          return {
            'status': 200,
            'body': {
              'access_token': 'user_b_jwt',
              'user': {
                'id': 2,
                'email': 'userb@example.com',
                'full_name': 'User B',
                'role': 'user',
              }
            }
          };
        }
        if (options.path == '/users/wallet') {
          return {
            'status': 200,
            'body': {'balance': 900.0, 'coins': 99}
          };
        }
        if (options.path == '/users/wallet/transactions') {
          return {'status': 200, 'body': []};
        }
        return {'status': 404, 'body': {}};
      });

      final container = ProviderContainer(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
        ],
      );
      addTearDown(container.dispose);

      await container.read(walletProvider.notifier).loadWallet();
      expect(container.read(walletProvider).balance, equals(900.0));

      final role = await container
          .read(authControllerProvider.notifier)
          .login('userb@example.com', 'UserBPass!123');

      expect(role, equals('user'));
      expect(SessionManager.token, equals('user_b_jwt'));
      expect(SessionManager.username, equals('User B'));
      expect(container.read(walletProvider).balance, equals(0.0));
      expect(await LocalChatStorage.getMessages('dm_u1_u2'), isEmpty);
      expect(TournamentRepository.instance.tournaments, isEmpty);
    });
  });

  group('AUTH-03 & AUTH-04 — GoRouter guards and Guest removal', () {
    Future<GoRouter> pumpGuardedApp(
      WidgetTester tester, {
      required AsyncValue<UserProfile?> profileOverride,
      firebase_auth.User? fbUser,
      String? initialRoute,
    }) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);

      late GoRouter activeRouter;
      await tester.pumpWidget(
        ProviderScope(
          key: UniqueKey(),
          overrides: [
            authRepositoryProvider
                .overrideWithValue(_FakeAuthRepository(currentUser: fbUser)),
            fetchUserProfileProvider.overrideWith((ref) async {
              return profileOverride.when(
                data: (p) => p,
                loading: () => Completer<UserProfile?>().future,
                error: (e, st) => throw e,
              );
            }),
          ],
          child: Consumer(
            builder: (context, ref, _) {
              activeRouter = ref.watch(routerProvider);
              return MaterialApp.router(routerConfig: activeRouter);
            },
          ),
        ),
      );
      await tester.pump();
      if (initialRoute != null) {
        activeRouter.go(initialRoute);
        await tester.pumpAndSettle();
      }
      return activeRouter;
    }

    testWidgets(
        'unauthenticated users and cached profiles without active session are redirected from protected routes to /login',
        (tester) async {
      final cachedOnlyProfile = UserProfile(
        id: 1,
        email: 'cached@example.com',
        fullName: 'Cached User',
        role: 'admin',
      );
      // SessionManager has NO token and fbUser is null
      final router = await pumpGuardedApp(
        tester,
        profileOverride: AsyncValue.data(cachedOnlyProfile),
        initialRoute: '/admin-dashboard',
      );
      expect(router.routeInformationProvider.value.uri.path, equals('/login'));

      for (final protectedPath in [
        '/home',
        '/wallet',
        '/venue-owner-dashboard',
        '/analytics-dashboard',
        '/admin/users',
      ]) {
        router.go(protectedPath);
        await tester.pumpAndSettle();
        expect(router.routeInformationProvider.value.uri.path, equals('/login'));
      }

      // Public static route remains accessible
      router.go('/terms-conditions');
      await tester.pumpAndSettle();
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/terms-conditions'),
      );
    });

    testWidgets('customer cannot open owner or admin routes', (tester) async {
      await SessionManager.saveSession(
        token: 'customer_jwt',
        email: 'cust@example.com',
        username: 'Cust',
      );
      final customerProfile = UserProfile(
        id: 10,
        email: 'cust@example.com',
        fullName: 'Cust',
        role: 'user',
      );

      final router = await pumpGuardedApp(
        tester,
        profileOverride: AsyncValue.data(customerProfile),
        initialRoute: '/admin-dashboard',
      );
      expect(router.routeInformationProvider.value.uri.path, equals('/home'));

      for (final restricted in [
        '/analytics-dashboard',
        '/admin/users',
        '/venue-owner-dashboard',
        '/venue-settings',
        '/live-booking-requests',
      ]) {
        router.go(restricted);
        await tester.pumpAndSettle();
        expect(router.routeInformationProvider.value.uri.path, equals('/home'));
      }
    });

    testWidgets(
        'approved owner can access owner routes but not admin-only routes; pending/suspended owner is blocked from owner routes',
        (tester) async {
      await SessionManager.saveSession(
        token: 'owner_jwt',
        email: 'owner@example.com',
        username: 'Owner',
      );
      final approvedOwner = UserProfile(
        id: 20,
        email: 'owner@example.com',
        fullName: 'Owner',
        role: 'owner',
        ownerStatus: 'approved',
      );

      final router = await pumpGuardedApp(
        tester,
        profileOverride: AsyncValue.data(approvedOwner),
        initialRoute: '/admin-dashboard',
      );
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/venue-owner-dashboard'),
      );

      router.go('/venue-settings');
      await tester.pumpAndSettle();
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/venue-settings'),
      );

      router.go('/admin/users');
      await tester.pumpAndSettle();
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/venue-owner-dashboard'),
      );

      // Suspended / pending owner cannot open operational owner routes
      await SessionManager.saveSession(
        token: 'pending_owner_jwt',
        email: 'pending@example.com',
        username: 'PendingOwner',
      );
      final pendingOwner = UserProfile(
        id: 21,
        email: 'pending@example.com',
        fullName: 'PendingOwner',
        role: 'owner',
        ownerStatus: 'pending',
      );
      final pendingRouter = await pumpGuardedApp(
        tester,
        profileOverride: AsyncValue.data(pendingOwner),
        initialRoute: '/venue-owner-dashboard',
      );
      expect(
        pendingRouter.routerDelegate.currentConfiguration.uri.path,
        equals('/home'),
      );
    });

    testWidgets('admin can access admin and owner routes', (tester) async {
      await SessionManager.saveSession(
        token: 'admin_jwt',
        email: 'admin@example.com',
        username: 'Admin',
      );
      final adminProfile = UserProfile(
        id: 99,
        email: 'admin@example.com',
        fullName: 'Admin',
        role: 'admin',
      );

      final router = await pumpGuardedApp(
        tester,
        profileOverride: AsyncValue.data(adminProfile),
        initialRoute: '/admin-dashboard',
      );
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/admin-dashboard'),
      );

      router.go('/analytics-dashboard');
      await tester.pumpAndSettle();
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/analytics-dashboard'),
      );

      router.go('/admin/users');
      await tester.pumpAndSettle();
      expect(
        router.routeInformationProvider.value.uri.path,
        equals('/admin/users'),
      );
    });

    testWidgets('startup profile loading does not create premature /login redirect loops',
        (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);

      await SessionManager.saveSession(
        token: 'valid_jwt',
        email: 'user@example.com',
        username: 'User',
      );

      final profileCompleter = Completer<UserProfile?>();
      late GoRouter activeRouter;

      await tester.pumpWidget(
        ProviderScope(
          key: UniqueKey(),
          overrides: [
            authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
            fetchUserProfileProvider.overrideWith((ref) => profileCompleter.future),
          ],
          child: Consumer(
            builder: (context, ref, _) {
              activeRouter = ref.watch(routerProvider);
              return MaterialApp.router(routerConfig: activeRouter);
            },
          ),
        ),
      );

      activeRouter.go('/wallet');
      await tester.pump();
      // While profile is still loading with active session, must NOT bounce to /login
      expect(activeRouter.routeInformationProvider.value.uri.path, equals('/wallet'));

      profileCompleter.complete(
        UserProfile(id: 5, email: 'user@example.com', fullName: 'User', role: 'user'),
      );
      await tester.pumpAndSettle();
      expect(activeRouter.routeInformationProvider.value.uri.path, equals('/wallet'));
    });

    testWidgets('LoginScreen removes unauthenticated Guest bypass button',
        (tester) async {
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
          ],
          child: const MaterialApp(home: LoginScreen()),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Guest'), findsNothing);
      expect(find.text('Google'), findsOneWidget);
    });
  });

  group('AUTH-03 — OTP role-based navigation and Signup phone normalization',
      () {
    test('normalizePhoneWithDialCode handles dial codes, + and 00 prefixes, and 7-15 digit validation', () {
      expect(
        normalizePhoneWithDialCode('98765 43210', '+91'),
        equals('+919876543210'),
      );
      expect(
        normalizePhoneWithDialCode('+971 50 123 4567', '+91'),
        equals('+971501234567'),
      );
      expect(
        normalizePhoneWithDialCode('00971 50 123 4567', '+91'),
        equals('+971501234567'),
      );
      expect(normalizePhoneWithDialCode('1234', '+91'), isNull); // 6 total digits < 7
      expect(
        normalizePhoneWithDialCode('+1234567890123456', '+91'),
        isNull, // 16 digits > 15
      );
    });

    Future<GoRouter> pumpOtpWidget(
      WidgetTester tester, {
      required _MockAdapter adapter,
      required UserProfile? Function() resolvedProfile,
      String? initialOtp,
      String? verificationId,
      bool isFirebase = false,
      AuthRepository? authRepo,
    }) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);

      final router = GoRouter(
        initialLocation: '/otp-verification',
        routes: [
          GoRoute(
            path: '/otp-verification',
            builder: (_, __) => OtpVerificationScreen(
              phoneNumber: '+919876543210',
              initialOtp: initialOtp,
              verificationId: verificationId,
              isFirebase: isFirebase,
            ),
          ),
          GoRoute(
            path: '/home',
            builder: (_, __) => const Scaffold(body: Text('DEST_HOME')),
          ),
          GoRoute(
            path: '/venue-owner-dashboard',
            builder: (_, __) => const Scaffold(body: Text('DEST_OWNER')),
          ),
          GoRoute(
            path: '/analytics-dashboard',
            builder: (_, __) => const Scaffold(body: Text('DEST_ADMIN')),
          ),
        ],
      );

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            dioClientProvider.overrideWithValue(_buildDio(adapter)),
            authRepositoryProvider
                .overrideWithValue(authRepo ?? _FakeAuthRepository()),
            fetchUserProfileProvider.overrideWith((ref) async => resolvedProfile()),
          ],
          child: MaterialApp.router(routerConfig: router),
        ),
      );
      await tester.pump();
      return router;
    }

    testWidgets(
        'manual OTP verification routes admin -> /analytics-dashboard, owner -> /venue-owner-dashboard, user -> /home',
        (tester) async {
      for (final scenario in [
        ('admin', 'DEST_ADMIN'),
        ('owner', 'DEST_OWNER'),
        ('user', 'DEST_HOME'),
      ]) {
        final role = scenario.$1;
        final expectedText = scenario.$2;

        final adapter = _MockAdapter((options) {
          if (options.path == '/auth/verify-otp') {
            return {
              'status': 200,
              'body': {
                'access_token': 'otp_jwt_$role',
                'user': {
                  'id': 77,
                  'email': '$role@example.com',
                  'full_name': 'OTP $role',
                  'role': role,
                }
              }
            };
          }
          return {'status': 404, 'body': {}};
        });

        await pumpOtpWidget(
          tester,
          adapter: adapter,
          initialOtp: '654321',
          resolvedProfile: () => UserProfile(
            id: 77,
            email: '$role@example.com',
            fullName: 'OTP $role',
            role: role,
            ownerStatus: 'approved',
          ),
        );

        await tester.tap(find.text('Auto-Fill'));
        await tester.pumpAndSettle();

        expect(find.text(expectedText), findsOneWidget);
      }
    });

    testWidgets(
        'OTP verification stops safely without navigating when profile resolution returns null',
        (tester) async {
      final adapter = _MockAdapter((options) {
        if (options.path == '/auth/verify-otp') {
          return {
            'status': 200,
            'body': {
              'access_token': 'otp_jwt_broken',
              'user': {'id': 88, 'role': 'admin'}
            }
          };
        }
        return {'status': 404, 'body': {}};
      });

      await pumpOtpWidget(
        tester,
        adapter: adapter,
        initialOtp: '654321',
        resolvedProfile: () => null,
      );

      await tester.tap(find.text('Auto-Fill'));
      await tester.pumpAndSettle();

      expect(find.text('DEST_HOME'), findsNothing);
      expect(find.text('DEST_OWNER'), findsNothing);
      expect(find.text('DEST_ADMIN'), findsNothing);
      expect(
        find.text('Unable to verify account profile. Please try again.'),
        findsOneWidget,
      );
    });

    testWidgets(
        'instant auto-verified OTP on OtpVerificationScreen and LoginScreen routes by resolved role',
        (tester) async {
      final fbUser = _FakeFirebaseUser(
        uidValue: 'fb_owner_otp',
        emailValue: 'ownerotp@example.com',
      );
      final fakeRepo = _FakeAuthRepository(
        onSendPhoneOtpFull: ({
          required phoneNumber,
          required onVerificationCompleted,
          required onVerificationFailed,
          required onCodeSent,
          required onCodeAutoRetrievalTimeout,
        }) async {
          onVerificationCompleted(_FakePhoneAuthCredential());
        },
        onSignInWithPhoneCredential: (_) async =>
            right(_FakeUserCredential(fbUser)),
      );
      final adapter = _MockAdapter((options) {
        if (options.path == '/users/me') {
          return {
            'status': 200,
            'body': {
              'id': 33,
              'firebase_uid': 'fb_owner_otp',
              'full_name': 'Owner Instant',
              'role': 'owner',
              'owner_status': 'approved',
            }
          };
        }
        return {'status': 404, 'body': {}};
      });

      // 1. OtpVerificationScreen initState instant verification -> /venue-owner-dashboard
      await pumpOtpWidget(
        tester,
        adapter: adapter,
        authRepo: fakeRepo,
        resolvedProfile: () => UserProfile(
          id: 33,
          fullName: 'Owner Instant',
          role: 'owner',
          ownerStatus: 'approved',
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('DEST_OWNER'), findsOneWidget);

      // 2. LoginScreen instant verification -> /analytics-dashboard for admin
      final adminRouter = GoRouter(
        initialLocation: '/login',
        routes: [
          GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
          GoRoute(
            path: '/home',
            builder: (_, __) => const Scaffold(body: Text('DEST_HOME')),
          ),
          GoRoute(
            path: '/analytics-dashboard',
            builder: (_, __) => const Scaffold(body: Text('DEST_ADMIN')),
          ),
        ],
      );
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            dioClientProvider.overrideWithValue(_buildDio(adapter)),
            authRepositoryProvider.overrideWithValue(fakeRepo),
            fetchUserProfileProvider.overrideWith(
              (ref) async => UserProfile(
                id: 1,
                fullName: 'Admin Instant',
                role: 'admin',
              ),
            ),
          ],
          child: MaterialApp.router(routerConfig: adminRouter),
        ),
      );
      await tester.pumpAndSettle();

      await tester.enterText(find.byType(TextField).first, '9876543210');
      await tester.tap(find.text('Continue with Phone'));
      await tester.pumpAndSettle();
      expect(find.text('DEST_ADMIN'), findsOneWidget);
    });

    testWidgets(
        'SignupScreen includes selected country dial code and avoids double-prefixing',
        (tester) async {
      final adapter = _MockAdapter((options) {
        if (options.path == '/auth/register') {
          return {
            'status': 200,
            'body': {
              'access_token': 'signup_jwt',
              'user': {
                'id': 501,
                'email': 'signup@example.com',
                'full_name': 'New Player',
                'role': 'user',
              }
            }
          };
        }
        if (options.path == '/users/check-availability') {
          return {'status': 200, 'body': {'available': true, 'message': 'OK'}};
        }
        return {'status': 404, 'body': {}};
      });

      final router = GoRouter(
        initialLocation: '/signup',
        routes: [
          GoRoute(path: '/signup', builder: (_, __) => const SignupScreen()),
          GoRoute(
            path: '/home',
            builder: (_, __) => const Scaffold(body: Text('SIGNUP_HOME')),
          ),
        ],
      );

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            dioClientProvider.overrideWithValue(_buildDio(adapter)),
            authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
            fetchUserProfileProvider.overrideWith(
              (ref) async => UserProfile(
                id: 501,
                email: 'signup@example.com',
                fullName: 'New Player',
                role: 'user',
              ),
            ),
          ],
          child: MaterialApp.router(routerConfig: router),
        ),
      );
      await tester.pumpAndSettle();

      // Switch selected country to United Arab Emirates (+971)
      await tester.tap(find.text('+91'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('United Arab Emirates'));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.widgetWithText(TextField, 'Username'),
        'New Player',
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'Email Id'),
        'signup@example.com',
      );
      await tester.enterText(
        find.widgetWithText(TextField, '98765 43210'),
        '50 123 4567',
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'New Password'),
        'StrongPass!123',
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'Confirm Password'),
        'StrongPass!123',
      );

      final signUpBtn = find.widgetWithText(ElevatedButton, 'Sign-Up');
      await tester.ensureVisible(signUpBtn);
      await tester.tap(signUpBtn);
      await tester.pumpAndSettle();

      final regReq = adapter.requests.singleWhere((r) => r.path == '/auth/register');
      expect(regReq.data['phone'], equals('+971501234567'));
      expect(find.text('SIGNUP_HOME'), findsOneWidget);
    });
  });

  group('FINAL AUTH FIXES — AUTH-AUD-01 to AUTH-AUD-04', () {
    test(
        'AUTH-AUD-01: logout and account switch invalidate stock, team, coach, and rental provider caches',
        () async {
      int activeAccount = 1;
      final adapter = _MockAdapter((options) {
        if (options.path == '/stocks/') {
          return {
            'status': 200,
            'body': [
              {'id': 1, 'shares_owned': activeAccount == 1 ? 25 : 0}
            ],
          };
        }
        if (options.path == '/teams/') {
          return {
            'status': 200,
            'body': [
              {'id': activeAccount, 'name': 'Team $activeAccount'}
            ],
          };
        }
        if (options.path == '/coaches/') {
          return {
            'status': 200,
            'body': [
              {'id': activeAccount, 'name': 'Coach $activeAccount'}
            ],
          };
        }
        if (options.path == '/rentals/') {
          return {
            'status': 200,
            'body': [
              {'id': activeAccount, 'name': 'Kit $activeAccount'}
            ],
          };
        }
        if (options.path == '/auth/logout') {
          return {'status': 200, 'body': {'success': true}};
        }
        return {'status': 404, 'body': {}};
      });

      final container = ProviderContainer(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
        ],
      );
      addTearDown(container.dispose);

      // Keep active listeners as mounted screens would while logging out
      final sSub = container.listen(fetchStocksProvider, (_, __) {});
      final tSub = container.listen(fetchTeamsProvider, (_, __) {});
      final cSub = container.listen(fetchCoachesProvider, (_, __) {});
      final rSub = container.listen(fetchRentalsProvider, (_, __) {});
      addTearDown(() {
        sSub.close();
        tSub.close();
        cSub.close();
        rSub.close();
      });

      final stocksA = await container.read(fetchStocksProvider.future);
      final teamsA = await container.read(fetchTeamsProvider.future);
      final coachesA = await container.read(fetchCoachesProvider.future);
      final rentalsA = await container.read(fetchRentalsProvider.future);
      expect(stocksA.first['shares_owned'], equals(25));
      expect(teamsA.first['name'], equals('Team 1'));
      expect(coachesA.first['name'], equals('Coach 1'));
      expect(rentalsA.first['name'], equals('Kit 1'));

      activeAccount = 2;
      await container.read(authControllerProvider.notifier).logout();

      final stocksB = await container.read(fetchStocksProvider.future);
      final teamsB = await container.read(fetchTeamsProvider.future);
      final coachesB = await container.read(fetchCoachesProvider.future);
      final rentalsB = await container.read(fetchRentalsProvider.future);
      expect(stocksB.first['shares_owned'], equals(0));
      expect(teamsB.first['name'], equals('Team 2'));
      expect(coachesB.first['name'], equals('Coach 2'));
      expect(rentalsB.first['name'], equals('Kit 2'));
    });

    test(
        'AUTH-AUD-02: Firebase-only logout sends Firebase Bearer token to /auth/logout, and confirmed terminal 401 signs out FirebaseAuth without signing out on 500/timeouts',
        () async {
      final fbUser = _FakeFirebaseUser(
        uidValue: 'fb_only_uid',
        emailValue: 'fbonly@example.com',
      );
      final fbAuth = _FakeFirebaseAuth(fbUser);
      final fakeAuthRepo = _FakeAuthRepository(currentUser: fbUser);

      final adapter = _MockAdapter((options) {
        if (options.path == '/auth/logout') {
          return {'status': 200, 'body': {'success': true}};
        }
        return {'status': 404, 'body': {}};
      });

      final logoutContainer = ProviderContainer(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          firebaseAuthProvider.overrideWithValue(fbAuth),
          authRepositoryProvider.overrideWithValue(fakeAuthRepo),
        ],
      );
      addTearDown(logoutContainer.dispose);

      // Pure Firebase user (no stored backend JWT)
      expect(SessionManager.token, isNull);
      await logoutContainer.read(authControllerProvider.notifier).logout();

      final logoutReq = adapter.requests.singleWhere((r) => r.path == '/auth/logout');
      expect(logoutReq.headers['Authorization'], equals('Bearer fb-id-token-initial'));
      expect(fakeAuthRepo.signOutCalls, equals(1));

      // Now test dioClient interceptor: 500 & timeout keep FirebaseAuth signed in,
      // confirmed terminal 401 signs out FirebaseAuth too.
      final fbUser2 = _FakeFirebaseUser(
        uidValue: 'fb_retry_uid',
        emailValue: 'fbretry@example.com',
      );
      final fbAuth2 = _FakeFirebaseAuth(fbUser2);
      int mode = 500;
      final dioAdapter = _MockAdapter((options) {
        if (mode == 0) {
          return {'throwTimeout': true};
        }
        return {'status': mode, 'body': {'detail': 'status_$mode'}};
      });

      final dioContainer = ProviderContainer(
        overrides: [
          firebaseAuthProvider.overrideWithValue(fbAuth2),
        ],
      );
      addTearDown(dioContainer.dispose);
      final dio = dioContainer.read(dioClientProvider);
      dio.httpClientAdapter = dioAdapter;

      mode = 500;
      await expectLater(dio.get('/users/me'), throwsA(isA<DioException>()));
      expect(fbAuth2.signOutCalls, equals(0));
      expect(fbAuth2.currentUser, isNotNull);

      mode = 0;
      await expectLater(dio.get('/users/me'), throwsA(isA<DioException>()));
      expect(fbAuth2.signOutCalls, equals(0));
      expect(fbAuth2.currentUser, isNotNull);

      mode = 401;
      await expectLater(dio.get('/users/me'), throwsA(isA<DioException>()));
      expect(fbUser2.forceRefreshCalls, equals(1)); // retried once with force-refreshed token
      expect(fbAuth2.signOutCalls, equals(1)); // terminal 401 cleared FirebaseAuth
      expect(fbAuth2.currentUser, isNull);
    });

    testWidgets(
        'AUTH-AUD-03: LoginScreen normalizes phone with selected dial code and avoids double prefixing',
        (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);

      String? sentPhone;
      final fakeRepo = _FakeAuthRepository(
        onSendPhoneOtpFull: ({
          required phoneNumber,
          required onVerificationCompleted,
          required onVerificationFailed,
          required onCodeSent,
          required onCodeAutoRetrievalTimeout,
        }) async {
          sentPhone = phoneNumber;
          onCodeSent('fb_login_vid', null);
        },
      );

      final router = GoRouter(
        initialLocation: '/login',
        routes: [
          GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
          GoRoute(
            path: '/otp-verification',
            builder: (_, state) {
              final extra = state.extra as Map<String, dynamic>?;
              return Scaffold(body: Text('OTP_TARGET:${extra?['phone']}'));
            },
          ),
        ],
      );

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            authRepositoryProvider.overrideWithValue(fakeRepo),
          ],
          child: MaterialApp.router(routerConfig: router),
        ),
      );
      await tester.pumpAndSettle();

      // Already-prefixed international number should not be double-prefixed by default +91
      await tester.enterText(
        find.widgetWithText(TextField, '98765 43210'),
        '+971 50 123 4567',
      );
      final phoneBtn = find.widgetWithText(ElevatedButton, 'Continue with Phone');
      await tester.ensureVisible(phoneBtn);
      await tester.tap(phoneBtn);
      await tester.pumpAndSettle();

      expect(sentPhone, equals('+971501234567'));
      expect(find.text('OTP_TARGET:+971501234567'), findsOneWidget);
    });

    test(
        'AUTH-AUD-04: switching from Firebase A to backend B signs out prior Firebase session and guards delayed username writes',
        () async {
      // 1. Delayed setUsername cannot write Account A username after clearSession advances sessionEpoch
      SessionManager.setUsername('StaleAccountA');
      await SessionManager.clearSession();
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('saved_auth_username'), isNull);
      expect(SessionManager.username, isNull);

      // 2. Switching from Firebase-authenticated Account A directly to backend Account B signs out Account A
      final fbUserA = _FakeFirebaseUser(
        uidValue: 'fb_user_a',
        emailValue: 'usera@example.com',
      );
      final fakeAuthRepo = _FakeAuthRepository(currentUser: fbUserA);

      final adapter = _MockAdapter((options) {
        if (options.path == '/auth/login') {
          return {
            'status': 200,
            'body': {
              'access_token': 'user_b_jwt',
              'user': {
                'id': 22,
                'email': 'userb@example.com',
                'full_name': 'User B',
                'role': 'user',
              }
            }
          };
        }
        return {'status': 404, 'body': {}};
      });

      final container = ProviderContainer(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          authRepositoryProvider.overrideWithValue(fakeAuthRepo),
        ],
      );
      addTearDown(container.dispose);

      final role = await container
          .read(authControllerProvider.notifier)
          .login('userb@example.com', 'UserBPass!123');

      expect(role, equals('user'));
      expect(fakeAuthRepo.signOutCalls, greaterThanOrEqualTo(1));
      expect(fakeAuthRepo.currentUser, isNull);
      expect(SessionManager.token, equals('user_b_jwt'));
      expect(SessionManager.email, equals('userb@example.com'));
    });
  });
}
