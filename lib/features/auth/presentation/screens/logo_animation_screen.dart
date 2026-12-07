import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_navigation.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';

class LogoAnimationScreen extends ConsumerStatefulWidget {
  const LogoAnimationScreen({super.key});

  @override
  ConsumerState<LogoAnimationScreen> createState() => _LogoAnimationScreenState();
}

class _LogoAnimationScreenState extends ConsumerState<LogoAnimationScreen>
    with SingleTickerProviderStateMixin {
  late AnimationController _controller;
  late Animation<double> _progressAnimation;
  bool _navigated = false;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      vsync: this,
      duration: const Duration(seconds: 3),
    );
    _progressAnimation = Tween<double>(begin: 0.0, end: 1.0).animate(
      CurvedAnimation(parent: _controller, curve: Curves.easeInOut),
    );

    _controller.forward().then((_) {
      _resolveNextRoute();
    });
  }

  Future<void> _resolveNextRoute() async {
    if (_navigated || !mounted) return;
    _navigated = true;

    await SessionManager.loadSession();
    firebase_auth.User? fbUser;
    try {
      fbUser = ref.read(authStateChangesProvider).valueOrNull;
    } catch (_) {}

    if (!mounted) return;
    final hasSession = SessionManager.hasActiveSession || fbUser != null;
    if (!hasSession) {
      context.go('/login');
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
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      body: GestureDetector(
        onTap: _resolveNextRoute,
        child: SafeArea(
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 24.0),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                const Spacer(),
                // Animated Ball Icon
                Container(
                  width: 100,
                  height: 100,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: AppTheme.surfaceDark,
                    boxShadow: [
                      BoxShadow(
                        color: AppTheme.primaryGreen.withValues(alpha: 0.4),
                        blurRadius: 30,
                        spreadRadius: 5,
                      ),
                    ],
                  ),
                  child: const Icon(
                    Icons.sports_soccer,
                    size: 60,
                    color: AppTheme.primaryGreen,
                  ),
                ),
                const SizedBox(height: 32),
              Text(
                'BYS',
                style: GoogleFonts.poppins(
                  fontSize: 48,
                  fontWeight: FontWeight.w900,
                  letterSpacing: 2,
                  color: Colors.white,
                ),
              ),
              Text(
                'BOOK YOUR SLOT',
                style: GoogleFonts.poppins(
                  fontSize: 14,
                  fontWeight: FontWeight.w600,
                  letterSpacing: 4,
                  color: AppTheme.primaryGreen,
                ),
              ),
              const Spacer(),
              // Green Loading Progress Bar
              AnimatedBuilder(
                animation: _progressAnimation,
                builder: (context, child) {
                  return ClipRRect(
                    borderRadius: BorderRadius.circular(10),
                    child: LinearProgressIndicator(
                      value: _progressAnimation.value,
                      backgroundColor: AppTheme.cardDark,
                      color: AppTheme.primaryGreen,
                      minHeight: 6,
                    ),
                  );
                },
              ),
              const SizedBox(height: 48),
            ],
          ),
        ),
      ),
    ),
  );
}
}
