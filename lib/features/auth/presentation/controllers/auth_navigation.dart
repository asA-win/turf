import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/auth/domain/models/user_profile.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';

bool hasOwnerOperationalAccess(UserProfile profile) {
  final role = (profile.role ?? 'user').trim().toLowerCase();
  if (role == 'admin') return true;
  if (role != 'owner') return false;
  final status = profile.ownerStatus?.trim().toLowerCase();
  // When backend omits owner_status in legacy responses, allow; otherwise require 'approved'
  return status == null || status.isEmpty || status == 'approved';
}

String destinationRouteForProfile(UserProfile profile) {
  final role = (profile.role ?? 'user').trim().toLowerCase();
  if (role == 'admin') {
    return '/analytics-dashboard';
  }
  if (role == 'owner' && hasOwnerOperationalAccess(profile)) {
    return '/venue-owner-dashboard';
  }
  return '/home';
}

/// Normalize phone input with selected country dial code, preserving explicit
/// '+' or '00' international prefixes without double-prefixing.
/// Returns null if final normalized digits (excluding '+') fall outside 7-15 digits.
String? normalizePhoneWithDialCode(String rawInput, String dialCode) {
  final trimmed = rawInput.trim();
  if (trimmed.isEmpty) return null;

  final cleanDigits = trimmed.replaceAll(RegExp(r'[^0-9]'), '');
  if (cleanDigits.isEmpty) return null;

  String finalDigits;
  if (trimmed.startsWith('+')) {
    finalDigits = cleanDigits;
  } else if (trimmed.startsWith('00')) {
    finalDigits = cleanDigits.length > 2 ? cleanDigits.substring(2) : '';
  } else {
    final dialDigits = dialCode.replaceAll(RegExp(r'[^0-9]'), '');
    finalDigits = '$dialDigits$cleanDigits';
  }

  if (finalDigits.length < 7 || finalDigits.length > 15) {
    return null;
  }
  return '+$finalDigits';
}

/// Shared post-authentication resolver & navigator.
/// Resolves UserProfile before navigating to any protected screen.
Future<bool> navigateForAuthenticatedUser(
  BuildContext context,
  WidgetRef ref, {
  String failureMessage = 'Unable to verify account profile. Please try again.',
}) async {
  ref.invalidate(fetchUserProfileProvider);
  final profile = await ref.read(fetchUserProfileProvider.future);
  if (!context.mounted) return false;
  if (profile == null) {
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(failureMessage),
        backgroundColor: AppTheme.errorRed,
      ),
    );
    return false;
  }
  context.go(destinationRouteForProfile(profile));
  return true;
}
