import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/core/widgets/country_code_picker.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_navigation.dart';

class LoginScreen extends ConsumerStatefulWidget {
  const LoginScreen({super.key});

  @override
  ConsumerState<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends ConsumerState<LoginScreen> {
  int _selectedTab = 0; // 0 for Phone, 1 for Email
  Country _selectedCountry = Countries.defaultCountry;
  final _phoneController = TextEditingController();
  final _emailController = TextEditingController();
  final _passwordController = TextEditingController();
  bool _obscurePassword = true;

  @override
  void dispose() {
    _phoneController.dispose();
    _emailController.dispose();
    _passwordController.dispose();
    super.dispose();
  }

  void _onContinue() async {
    if (_selectedTab == 0) {
      final phone = _phoneController.text.trim();
      if (phone.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Please enter phone number')),
        );
        return;
      }
      final fullPhone = normalizePhoneWithDialCode(
        phone,
        _selectedCountry.dialCode,
      );
      if (fullPhone == null) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Please enter a valid phone number (7–15 digits)'),
            backgroundColor: AppTheme.errorRed,
          ),
        );
        return;
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Row(
            children: [
              const SizedBox(
                width: 14,
                height: 14,
                child: CircularProgressIndicator(strokeWidth: 2, color: Colors.black),
              ),
              const SizedBox(width: 10),
              Expanded(child: Text('Dispatching SMS to $fullPhone...')),
            ],
          ),
          backgroundColor: AppTheme.primaryGreen,
          duration: const Duration(seconds: 2),
        ),
      );

      final result = await ref.read(authControllerProvider.notifier).sendOtpUnified(fullPhone);
      if (!mounted) return;

      if (result['success'] != true) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              result['error']?.toString() ?? 'Failed to send verification code. Please try again.',
            ),
            backgroundColor: AppTheme.errorRed,
            duration: const Duration(seconds: 4),
          ),
        );
        return;
      }

      if (result['autoVerified'] == true) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('✅ Phone verified automatically!'),
            backgroundColor: AppTheme.primaryGreen,
            duration: Duration(seconds: 2),
          ),
        );
        await navigateForAuthenticatedUser(context, ref);
        return;
      }

      final isFirebaseSms = result['method'] == 'firebase_sms';
      final verificationId = result['verificationId']?.toString();
      final devCode = result['otp']?.toString();

      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            isFirebaseSms
                ? '📲 Firebase SMS dispatched to $fullPhone!'
                : (devCode != null && devCode.isNotEmpty
                    ? '⚡ Dev verification code for $fullPhone: $devCode'
                    : '📲 Verification code sent via SMS to $fullPhone!'),
          ),
          backgroundColor: AppTheme.primaryGreen,
          duration: const Duration(seconds: 4),
        ),
      );

      // Navigate to OTP verification with the full international phone
      context.push('/otp-verification', extra: {
        'phone': fullPhone,
        if (devCode != null && devCode.isNotEmpty) 'otp': devCode,
        'verificationId': verificationId,
        'isFirebase': isFirebaseSms,
      });
    } else {
      final email = _emailController.text.trim().toLowerCase();
      final password = _passwordController.text.trim();
      if (email.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Please enter email address')),
        );
        return;
      }

      if (!email.contains('@') || !email.contains('.')) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Please enter a valid email address'),
            backgroundColor: AppTheme.errorRed,
          ),
        );
        return;
      }

      if (password.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Please enter password')),
        );
        return;
      }

      final userRole = await ref.read(authControllerProvider.notifier).login(email, password);
      if (!mounted) return;
      if (userRole != null) {
        final navigated = await navigateForAuthenticatedUser(context, ref);
        if (navigated && mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(
              content: Text('✅ Login successful!'),
              backgroundColor: AppTheme.primaryGreen,
              duration: Duration(seconds: 1),
            ),
          );
        }
      } else {
        final state = ref.read(authControllerProvider);
        final errorText = state.hasError
            ? (state.error is String ? state.error as String : state.error.toString())
            : 'Invalid email or password';
        final isInvalidCredentials =
            errorText.toLowerCase().contains('invalid email or password');
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              isInvalidCredentials
                  ? 'No account found with this email or password incorrect. New user?'
                  : errorText,
            ),
            backgroundColor: AppTheme.errorRed,
            duration: const Duration(seconds: 4),
            action: isInvalidCredentials
                ? SnackBarAction(
                    label: 'Sign Up',
                    textColor: Colors.white,
                    onPressed: () => context.push('/signup', extra: {
                      'email': email,
                      'password': password,
                    }),
                  )
                : null,
          ),
        );
      }
    }
  }

  void _loginWithGoogle() async {
    await ref.read(authControllerProvider.notifier).signInWithGoogle();
    if (!mounted) return;
    final state = ref.read(authControllerProvider);
    state.whenOrNull(
      error: (err, st) {
        final errStr = err.toString();
        if (errStr.contains('cancelled') || errStr.contains('canceled')) {
          return;
        }
        if (errStr.contains('10') || errStr.contains('sign_in_failed') || errStr.contains('ApiException')) {
          showDialog(
            context: context,
            builder: (ctx) => AlertDialog(
              backgroundColor: AppTheme.cardDark,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
              title: Row(
                children: [
                  const Icon(Icons.info_outline_rounded, color: Colors.amber),
                  const SizedBox(width: 8),
                  Text('Google Sign-In Note', style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
                ],
              ),
              content: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'To authenticate with Google OAuth, your Firebase Project requires the Android SHA-1 certificate fingerprint to be added in Firebase Console:\n\nSHA-1:\n32:DF:CB:EC:42:AF:75:28:7D:E2:96:71:44:76:2E:C5:48:FF:85:19\n\nYou can also log in immediately using Phone OTP or Email & Password without any setup!',
                    style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 12.5),
                  ),
                ],
              ),
              actions: [
                ElevatedButton(
                  style: ElevatedButton.styleFrom(backgroundColor: AppTheme.primaryGreen, foregroundColor: Colors.black),
                  onPressed: () => Navigator.pop(ctx),
                  child: const Text('OK, Got it'),
                ),
              ],
            ),
          );
        } else {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text(errStr),
              backgroundColor: AppTheme.errorRed,
            ),
          );
        }
      },
      data: (_) async {
        await navigateForAuthenticatedUser(context, ref);
      },
    );
  }

  void _showForgotPasswordModal() {
    final messenger = ScaffoldMessenger.of(context);
    final emailPhoneCtrl = TextEditingController(text: _emailController.text.trim());
    final codeCtrl = TextEditingController();
    final newPassCtrl = TextEditingController();
    int step = 1; // 1: enter identifier, 2: enter code & new password
    bool isSubmitting = false;

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppTheme.cardDark,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) => Padding(
          padding: EdgeInsets.only(
            left: 24,
            right: 24,
            top: 24,
            bottom: MediaQuery.of(ctx).viewInsets.bottom + 24,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                step == 1 ? 'Forgot Password' : 'Enter Verification Code',
                style: GoogleFonts.poppins(
                  fontSize: 18,
                  fontWeight: FontWeight.bold,
                  color: Colors.white,
                ),
              ),
              const SizedBox(height: 8),
              Text(
                step == 1
                    ? 'Enter your registered email or phone to receive a real-time recovery code.'
                    : 'A verification code was sent to ${emailPhoneCtrl.text.trim()}. Enter it below along with your new password.',
                style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13),
              ),
              const SizedBox(height: 16),
              if (step == 1) ...[
                TextField(
                  controller: emailPhoneCtrl,
                  style: GoogleFonts.poppins(color: Colors.white),
                  decoration: const InputDecoration(
                    labelText: 'Email or Phone',
                    prefixIcon: Icon(Icons.contact_mail_outlined, color: AppTheme.primaryGreen),
                  ),
                ),
                const SizedBox(height: 20),
                SizedBox(
                  width: double.infinity,
                  child: ElevatedButton(
                    onPressed: isSubmitting
                        ? null
                        : () async {
                            final id = emailPhoneCtrl.text.trim();
                            if (id.isEmpty) return;
                            setModalState(() => isSubmitting = true);
                            try {
                              final dio = ref.read(dioClientProvider);
                              await dio.post('/auth/forgot-password', data: {'identifier': id});
                              setModalState(() {
                                isSubmitting = false;
                                step = 2;
                              });
                            } on DioException catch (e) {
                              setModalState(() => isSubmitting = false);
                              final detail = (e.response?.data is Map && e.response?.data['detail'] != null)
                                  ? e.response!.data['detail'].toString()
                                  : 'Unable to send recovery code. Please try again.';
                              messenger.showSnackBar(
                                SnackBar(content: Text(detail), backgroundColor: AppTheme.errorRed),
                              );
                            } catch (_) {
                              setModalState(() => isSubmitting = false);
                              messenger.showSnackBar(
                                const SnackBar(
                                  content: Text('Unable to send recovery code. Please try again.'),
                                  backgroundColor: AppTheme.errorRed,
                                ),
                              );
                            }
                          },
                    child: isSubmitting
                        ? const CircularProgressIndicator(color: Colors.white)
                        : const Text('Send Recovery Code'),
                  ),
                ),
              ] else ...[
                TextField(
                  controller: codeCtrl,
                  keyboardType: TextInputType.number,
                  style: GoogleFonts.poppins(color: Colors.white),
                  decoration: const InputDecoration(
                    labelText: '6-Digit Code',
                    prefixIcon: Icon(Icons.pin, color: AppTheme.primaryGreen),
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: newPassCtrl,
                  obscureText: true,
                  style: GoogleFonts.poppins(color: Colors.white),
                  decoration: const InputDecoration(
                    labelText: 'New Password',
                    prefixIcon: Icon(Icons.lock, color: AppTheme.primaryGreen),
                  ),
                ),
                const SizedBox(height: 20),
                SizedBox(
                  width: double.infinity,
                  child: ElevatedButton(
                    onPressed: isSubmitting
                        ? null
                        : () async {
                            final code = codeCtrl.text.trim();
                            final newPass = newPassCtrl.text.trim();
                            if (code.isEmpty || newPass.isEmpty) return;
                            setModalState(() => isSubmitting = true);
                            try {
                              final dio = ref.read(dioClientProvider);
                              await dio.post('/auth/reset-password', data: {
                                'identifier': emailPhoneCtrl.text.trim(),
                                'code': code,
                                'new_password': newPass,
                              });
                              if (!ctx.mounted) return;
                              Navigator.pop(ctx);
                              messenger.showSnackBar(
                                const SnackBar(
                                  content: Text('Password reset successfully! You can now login.'),
                                  backgroundColor: AppTheme.primaryGreen,
                                ),
                              );
                              _passwordController.text = newPass;
                            } on DioException catch (e) {
                              setModalState(() => isSubmitting = false);
                              final detail = (e.response?.data is Map && e.response?.data['detail'] != null)
                                  ? e.response!.data['detail'].toString()
                                  : 'Password reset failed. Please verify your code.';
                              messenger.showSnackBar(
                                SnackBar(content: Text(detail), backgroundColor: AppTheme.errorRed),
                              );
                            } catch (_) {
                              setModalState(() => isSubmitting = false);
                              messenger.showSnackBar(
                                const SnackBar(
                                  content: Text('Password reset failed. Please try again.'),
                                  backgroundColor: AppTheme.errorRed,
                                ),
                              );
                            }
                          },
                    child: isSubmitting
                        ? const CircularProgressIndicator(color: Colors.white)
                        : const Text('Reset Password'),
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final authState = ref.watch(authControllerProvider);
    final isLoading = authState is AsyncLoading;

    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.symmetric(horizontal: 24.0, vertical: 32.0),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const SizedBox(height: 20),
              Text(
                'Welcome Back! 👋',
                style: GoogleFonts.poppins(
                  fontSize: 28,
                  fontWeight: FontWeight.bold,
                  color: AppTheme.textWhite,
                ),
              ),
              const SizedBox(height: 8),
              Text(
                'Sign in to your account or create a new one',
                style: GoogleFonts.poppins(
                  fontSize: 14,
                  color: AppTheme.textGrey,
                ),
              ),
              const SizedBox(height: 32),

              // Tab Switcher (Phone vs Email)
              Container(
                decoration: BoxDecoration(
                  color: AppTheme.cardDark,
                  borderRadius: BorderRadius.circular(12),
                  border: Border.all(color: AppTheme.cardBorder),
                ),
                padding: const EdgeInsets.all(4),
                child: Row(
                  children: [
                    Expanded(
                      child: GestureDetector(
                        onTap: () => setState(() => _selectedTab = 0),
                        child: Container(
                          padding: const EdgeInsets.symmetric(vertical: 12),
                          decoration: BoxDecoration(
                            color: _selectedTab == 0 ? AppTheme.primaryGreen : Colors.transparent,
                            borderRadius: BorderRadius.circular(10),
                          ),
                          alignment: Alignment.center,
                          child: Text(
                            'Phone Number',
                            style: GoogleFonts.poppins(
                              color: _selectedTab == 0 ? Colors.black : AppTheme.textGrey,
                              fontWeight: FontWeight.bold,
                              fontSize: 14,
                            ),
                          ),
                        ),
                      ),
                    ),
                    Expanded(
                      child: GestureDetector(
                        onTap: () => setState(() => _selectedTab = 1),
                        child: Container(
                          padding: const EdgeInsets.symmetric(vertical: 12),
                          decoration: BoxDecoration(
                            color: _selectedTab == 1 ? AppTheme.primaryGreen : Colors.transparent,
                            borderRadius: BorderRadius.circular(10),
                          ),
                          alignment: Alignment.center,
                          child: Text(
                            'Email & Password',
                            style: GoogleFonts.poppins(
                              color: _selectedTab == 1 ? Colors.black : AppTheme.textGrey,
                              fontWeight: FontWeight.bold,
                              fontSize: 14,
                            ),
                          ),
                        ),
                      ),
                    ),
                  ],
                ),
              ),

              const SizedBox(height: 32),

              if (_selectedTab == 0) ...[
                // Phone Input Field
                Text(
                  'Phone Number',
                  style: GoogleFonts.poppins(
                    fontSize: 14,
                    fontWeight: FontWeight.w600,
                    color: AppTheme.textWhite,
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _phoneController,
                  keyboardType: TextInputType.phone,
                  textInputAction: TextInputAction.done,
                  enableInteractiveSelection: true,
                  onSubmitted: (_) => isLoading ? null : _onContinue(),
                  style: GoogleFonts.poppins(color: AppTheme.textWhite, fontWeight: FontWeight.w600),
                  decoration: InputDecoration(
                    hintText: '98765 43210',
                    hintStyle: GoogleFonts.poppins(color: AppTheme.textMuted),
                    filled: true,
                    fillColor: AppTheme.cardDark,
                    prefixIcon: SizedBox(
                      height: 48,
                      child: CountryCodeButton(
                        selectedCountry: _selectedCountry,
                        onCountryChanged: (c) => setState(() => _selectedCountry = c),
                      ),
                    ),
                    prefixIconConstraints: const BoxConstraints(minWidth: 70, minHeight: 48, maxHeight: 48),
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(12),
                      borderSide: const BorderSide(color: AppTheme.cardBorder),
                    ),
                  ),
                ),
              ] else ...[
                // Email Input Field
                Text(
                  'Email Address',
                  style: GoogleFonts.poppins(
                    fontSize: 14,
                    fontWeight: FontWeight.w600,
                    color: AppTheme.textWhite,
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _emailController,
                  keyboardType: TextInputType.emailAddress,
                  autocorrect: false,
                  enableSuggestions: false,
                  enableInteractiveSelection: true,
                  autofillHints: const [AutofillHints.email],
                  textInputAction: TextInputAction.next,
                  style: GoogleFonts.poppins(color: AppTheme.textWhite),
                  decoration: InputDecoration(
                    hintText: 'user@example.com',
                    hintStyle: GoogleFonts.poppins(color: AppTheme.textMuted),
                    filled: true,
                    fillColor: AppTheme.cardDark,
                    prefixIcon: const Icon(Icons.email_outlined, color: AppTheme.primaryGreen),
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(12),
                      borderSide: const BorderSide(color: AppTheme.cardBorder),
                    ),
                  ),
                ),
                const SizedBox(height: 20),
                // Password Input Field
                Text(
                  'Password',
                  style: GoogleFonts.poppins(
                    fontSize: 14,
                    fontWeight: FontWeight.w600,
                    color: AppTheme.textWhite,
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _passwordController,
                  obscureText: _obscurePassword,
                  autocorrect: false,
                  enableSuggestions: false,
                  enableInteractiveSelection: true,
                  autofillHints: const [AutofillHints.password],
                  textInputAction: TextInputAction.done,
                  onSubmitted: (_) => isLoading ? null : _onContinue(),
                  style: GoogleFonts.poppins(color: AppTheme.textWhite),
                  decoration: InputDecoration(
                    hintText: 'Enter password',
                    hintStyle: GoogleFonts.poppins(color: AppTheme.textMuted),
                    filled: true,
                    fillColor: AppTheme.cardDark,
                    prefixIcon: const Icon(Icons.lock_outline, color: AppTheme.primaryGreen),
                    suffixIcon: IconButton(
                      icon: Icon(
                        _obscurePassword ? Icons.visibility_off_outlined : Icons.visibility_outlined,
                        color: AppTheme.primaryGreen,
                      ),
                      onPressed: () => setState(() => _obscurePassword = !_obscurePassword),
                    ),
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(12),
                      borderSide: const BorderSide(color: AppTheme.cardBorder),
                    ),
                  ),
                ),
                Align(
                  alignment: Alignment.centerRight,
                  child: TextButton(
                    onPressed: _showForgotPasswordModal,
                    child: Text(
                      'Forgot Password?',
                      style: GoogleFonts.poppins(
                        color: AppTheme.primaryGreen,
                        fontSize: 13,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                ),
              ],

              const SizedBox(height: 28),

              // Continue Button
              SizedBox(
                width: double.infinity,
                height: 52,
                child: ElevatedButton(
                  onPressed: isLoading ? null : _onContinue,
                  style: ElevatedButton.styleFrom(
                    backgroundColor: AppTheme.primaryGreen,
                    foregroundColor: Colors.black,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                  child: isLoading
                    ? const CircularProgressIndicator(color: Colors.black)
                    : Text(
                        _selectedTab == 0 ? 'Continue with Phone' : 'Login with Email',
                        style: GoogleFonts.poppins(
                          fontSize: 16,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                ),
              ),

              if (_selectedTab == 1) ...[
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  height: 48,
                  child: OutlinedButton(
                    onPressed: () => context.push('/signup', extra: {
                      'email': _emailController.text.trim(),
                      'password': _passwordController.text.trim(),
                    }),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: AppTheme.primaryGreen,
                      side: const BorderSide(color: AppTheme.primaryGreen, width: 1.5),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                    ),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        const Icon(Icons.person_add_outlined, size: 20),
                        const SizedBox(width: 8),
                        Text(
                          'New User? Sign Up Here',
                          style: GoogleFonts.poppins(
                            fontSize: 15,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ],

              const SizedBox(height: 32),
              // Divider "or continue with"
              Row(
                children: [
                  const Expanded(child: Divider(color: AppTheme.cardBorder)),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 16.0),
                    child: Text(
                      'or continue with',
                      style: GoogleFonts.poppins(
                        fontSize: 12,
                        color: AppTheme.textMuted,
                      ),
                    ),
                  ),
                  const Expanded(child: Divider(color: AppTheme.cardBorder)),
                ],
              ),
              const SizedBox(height: 24),
              // Social Auth Button
              SizedBox(
                width: double.infinity,
                child: OutlinedButton.icon(
                  onPressed: isLoading ? null : _loginWithGoogle,
                  style: OutlinedButton.styleFrom(
                    side: const BorderSide(color: AppTheme.cardBorder),
                    padding: const EdgeInsets.symmetric(vertical: 14),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                  icon: const Icon(Icons.g_mobiledata, color: Colors.white, size: 24),
                  label: Text(
                    'Google',
                    style: GoogleFonts.poppins(
                      color: AppTheme.textWhite,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 40),
              // Footer link
              Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  Text(
                    "Don't have an account? ",
                    style: GoogleFonts.poppins(color: AppTheme.textGrey),
                  ),
                  GestureDetector(
                    onTap: () => context.push('/signup'),
                    child: Text(
                      'Sign up',
                      style: GoogleFonts.poppins(
                        color: AppTheme.primaryGreen,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

