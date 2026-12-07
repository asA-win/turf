import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/services/realtime_service.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/core/theme/app_theme.dart';

class AccountSecurityScreen extends ConsumerStatefulWidget {
  const AccountSecurityScreen({super.key});

  @override
  ConsumerState<AccountSecurityScreen> createState() => _AccountSecurityScreenState();
}

class _AccountSecurityScreenState extends ConsumerState<AccountSecurityScreen> {
  bool _biometrics = true;
  bool _twoFactor = true;
  bool _loginAlerts = true;
  bool _isLoading = true;

  @override
  void initState() {
    super.initState();
    _loadPreferences();
  }

  void _loadPreferences() async {
    final prefs = await SharedPreferences.getInstance();
    if (mounted) {
      setState(() {
        _biometrics = prefs.getBool('sec_biometrics') ?? true;
        _twoFactor = prefs.getBool('sec_twoFactor') ?? true;
        _loginAlerts = prefs.getBool('sec_loginAlerts') ?? true;
        _isLoading = false;
      });
    }
  }

  void _savePreferences() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool('sec_biometrics', _biometrics);
    await prefs.setBool('sec_twoFactor', _twoFactor);
    await prefs.setBool('sec_loginAlerts', _loginAlerts);
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(
        content: Text('Security settings updated successfully'),
        backgroundColor: AppTheme.primaryGreen,
        duration: Duration(seconds: 2),
      ),
    );
    context.pop();
  }

  void _openChangePasswordModal() {
    final messenger = ScaffoldMessenger.of(context);
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppTheme.cardDark,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) => _ChangePasswordSheet(
        onSuccess: () {
          messenger.showSnackBar(
            const SnackBar(
              content: Text('Password changed successfully!'),
              backgroundColor: AppTheme.primaryGreen,
            ),
          );
        },
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      appBar: AppBar(
        title: const Text('Account Security'),
        leading: IconButton(
          icon: const Icon(Icons.arrow_back),
          onPressed: () => context.pop(),
        ),
      ),
      body: SafeArea(
        child: _isLoading
            ? const Center(child: CircularProgressIndicator(color: AppTheme.primaryGreen))
            : SingleChildScrollView(
                padding: const EdgeInsets.all(24.0),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Center(
                      child: Container(
                        padding: const EdgeInsets.all(20),
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: AppTheme.primaryGreen.withOpacity(0.15),
                        ),
                        child: const Icon(Icons.security, size: 64, color: AppTheme.primaryGreen),
                      ),
                    ),
                    const SizedBox(height: 20),
                    Text(
                      'Secure Your Account',
                      style: GoogleFonts.poppins(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                        color: Colors.white,
                      ),
                    ),
                    Text(
                      'Manage biometric access, two-factor authentication, and credentials.',
                      style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13),
                    ),
                    const SizedBox(height: 24),
                    _switchTile(
                      'Enable Biometric Login',
                      'Use fingerprint or face recognition',
                      _biometrics,
                      (v) => setState(() => _biometrics = v),
                    ),
                    _switchTile(
                      'Two-Factor Authentication',
                      'Require OTP code during new device logins',
                      _twoFactor,
                      (v) => setState(() => _twoFactor = v),
                    ),
                    _switchTile(
                      'Login Alerts',
                      'Receive live push notifications on new sign-ins',
                      _loginAlerts,
                      (v) => setState(() => _loginAlerts = v),
                    ),
                    const SizedBox(height: 12),
                    ListTile(
                      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                        side: const BorderSide(color: AppTheme.cardBorder),
                      ),
                      tileColor: AppTheme.cardDark,
                      leading: const Icon(Icons.password, color: AppTheme.primaryGreen),
                      title: Text(
                        'Change Password',
                        style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.w600, fontSize: 14),
                      ),
                      subtitle: Text(
                        'Update your account login password',
                        style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 11),
                      ),
                      trailing: const Icon(Icons.arrow_forward_ios, size: 14, color: AppTheme.textGrey),
                      onTap: _openChangePasswordModal,
                    ),
                    const SizedBox(height: 24),
                    ElevatedButton(
                      onPressed: _savePreferences,
                      child: const Text('Save Security Settings'),
                    ),
                    Center(
                      child: TextButton(
                        onPressed: () => context.pop(),
                        child: Text('Cancel', style: GoogleFonts.poppins(color: AppTheme.textGrey)),
                      ),
                    ),
                  ],
                ),
              ),
      ),
    );
  }

  Widget _switchTile(String title, String subtitle, bool value, ValueChanged<bool> onChanged) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: AppTheme.cardBorder),
      ),
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(title, style: GoogleFonts.poppins(fontWeight: FontWeight.bold, color: Colors.white, fontSize: 14)),
                Text(subtitle, style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 11)),
              ],
            ),
          ),
          Switch(
            value: value,
            activeColor: AppTheme.primaryGreen,
            onChanged: onChanged,
          ),
        ],
      ),
    );
  }
}

class _ChangePasswordSheet extends ConsumerStatefulWidget {
  final VoidCallback onSuccess;

  const _ChangePasswordSheet({required this.onSuccess});

  @override
  ConsumerState<_ChangePasswordSheet> createState() => _ChangePasswordSheetState();
}

class _ChangePasswordSheetState extends ConsumerState<_ChangePasswordSheet> {
  final _formKey = GlobalKey<FormState>();
  final _oldPassController = TextEditingController();
  final _newPassController = TextEditingController();
  bool _isSubmitting = false;
  String? _modalError;

  @override
  void dispose() {
    _oldPassController.dispose();
    _newPassController.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (!_formKey.currentState!.validate()) return;
    setState(() {
      _isSubmitting = true;
      _modalError = null;
    });
    try {
      final dio = ref.read(dioClientProvider);
      final res = await dio.post('/auth/change-password', data: {
        'old_password': _oldPassController.text.trim(),
        'new_password': _newPassController.text.trim(),
      });
      final freshToken = res.data is Map ? res.data['access_token']?.toString() : null;
      if (freshToken != null && freshToken.isNotEmpty) {
        await SessionManager.saveSession(token: freshToken);
        try {
          ref.read(realtimeServiceProvider).reconnectAll();
        } catch (_) {}
      }
      if (!mounted) return;
      Navigator.pop(context);
      widget.onSuccess();
    } on DioException catch (e) {
      final detail = e.response?.data is Map ? e.response?.data['detail']?.toString() : null;
      if (!mounted) return;
      setState(() {
        _isSubmitting = false;
        _modalError = detail ?? 'Failed to change password. Please try again.';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _isSubmitting = false;
        _modalError = 'Failed to change password. Please try again.';
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.only(
        left: 24,
        right: 24,
        top: 24,
        bottom: MediaQuery.of(context).viewInsets.bottom + 24,
      ),
      child: Form(
        key: _formKey,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'Change Password',
              style: GoogleFonts.poppins(
                fontSize: 18,
                fontWeight: FontWeight.bold,
                color: Colors.white,
              ),
            ),
            const SizedBox(height: 16),
            TextFormField(
              controller: _oldPassController,
              obscureText: true,
              style: GoogleFonts.poppins(color: Colors.white),
              decoration: const InputDecoration(
                labelText: 'Current Password',
                prefixIcon: Icon(Icons.lock_outline, color: AppTheme.primaryGreen),
              ),
              validator: (v) => (v == null || v.trim().isEmpty) ? 'Enter current password' : null,
            ),
            const SizedBox(height: 12),
            TextFormField(
              controller: _newPassController,
              obscureText: true,
              style: GoogleFonts.poppins(color: Colors.white),
              decoration: const InputDecoration(
                labelText: 'New Password',
                prefixIcon: Icon(Icons.lock, color: AppTheme.primaryGreen),
              ),
              validator: (v) => (v == null || v.trim().length < 6) ? 'Password must be at least 6 characters' : null,
            ),
            if (_modalError != null) ...[
              const SizedBox(height: 12),
              Text(
                _modalError!,
                style: GoogleFonts.poppins(color: AppTheme.errorRed, fontSize: 12),
              ),
            ],
            const SizedBox(height: 20),
            SizedBox(
              width: double.infinity,
              child: ElevatedButton(
                onPressed: _isSubmitting ? null : _submit,
                child: _isSubmitting
                    ? const CircularProgressIndicator(color: Colors.white)
                    : const Text('Update Password'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
