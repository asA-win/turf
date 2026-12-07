import 'dart:async';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/core/widgets/bys_logo.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_navigation.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';

class SplashScreen extends ConsumerStatefulWidget {
  final Duration delay;

  const SplashScreen({
    super.key,
    this.delay = const Duration(seconds: 2),
  });

  @override
  ConsumerState<SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends ConsumerState<SplashScreen> {
  Timer? _navTimer;
  bool _navigated = false;

  @override
  void initState() {
    super.initState();
    _scheduleNavigation();
  }

  @override
  void dispose() {
    _navTimer?.cancel();
    super.dispose();
  }

  void _scheduleNavigation() {
    _navTimer = Timer(widget.delay, () {
      _resolveStartupNavigation();
    });
  }

  Future<void> _resolveStartupNavigation() async {
    if (_navigated || !mounted) return;
    _navigated = true;
    _navTimer?.cancel();

    await SessionManager.loadSession();
    firebase_auth.User? fbUser;
    try {
      fbUser = ref.read(authStateChangesProvider).valueOrNull;
    } catch (_) {}

    if (!mounted) return;
    final hasSession = SessionManager.hasActiveSession || fbUser != null;
    if (!hasSession) {
      context.go('/logo-animation');
      return;
    }

    try {
      final profile = await ref.read(fetchUserProfileProvider.future);
      if (!mounted) return;
      if (profile != null) {
        context.go(destinationRouteForProfile(profile));
      } else {
        context.go('/login');
      }
    } on ProfileSyncException {
      if (!mounted) return;
      context.go('/home');
    } catch (_) {
      if (!mounted) return;
      context.go('/home');
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      body: GestureDetector(
        onTap: _resolveStartupNavigation,
        child: Stack(
          fit: StackFit.expand,
        children: [
          // Background Image Placeholder (Stadium)
          Container(
            decoration: BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.topCenter,
                end: Alignment.bottomCenter,
                colors: [
                  Colors.black.withValues(alpha: 0.7),
                  Colors.black.withValues(alpha: 0.9),
                ],
              ),
            ),
          ),
          Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              const Spacer(flex: 3),
              const BYSLogo(fontSize: 80, showTagline: true),
              const SizedBox(height: 48),
              Text(
                'BOOK. PLAY. COMPETE.',
                style: GoogleFonts.poppins(
                  fontSize: 28,
                  fontWeight: FontWeight.bold,
                  color: Colors.white,
                  letterSpacing: 1.5,
                ),
                textAlign: TextAlign.center,
              ),
              const Spacer(flex: 2),
              const CircularProgressIndicator(
                color: AppTheme.primaryGreen,
                strokeWidth: 3,
              ),
              const SizedBox(height: 16),
              Text(
                'LOADING...',
                style: GoogleFonts.poppins(
                  fontSize: 12,
                  fontWeight: FontWeight.w500,
                  color: AppTheme.textGrey,
                  letterSpacing: 4,
                ),
              ),
              const SizedBox(height: 40),
              Text(
                'v 1.0.0',
                style: GoogleFonts.poppins(
                  fontSize: 12,
                  color: AppTheme.textGrey,
                ),
              ),
              const SizedBox(height: 24),
            ],
          ),
        ],
      ),
    ),
  );
}
}
