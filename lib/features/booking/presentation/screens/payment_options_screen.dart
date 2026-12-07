import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/booking/data/repositories/booking_repository.dart';
import 'package:turf_app/features/booking/data/repositories/payment_repository.dart';
import 'package:turf_app/features/turf_details/data/repositories/turf_repository.dart';
import 'package:turf_app/features/turf_details/domain/models/slot.dart';
import 'package:turf_app/features/turf_details/domain/models/turf.dart';
import 'package:turf_app/features/wallet/presentation/controllers/wallet_provider.dart';

class PaymentOptionsScreen extends ConsumerStatefulWidget {
  final Map<String, dynamic>? data;
  const PaymentOptionsScreen({super.key, this.data});

  @override
  ConsumerState<PaymentOptionsScreen> createState() => _PaymentOptionsScreenState();
}

class _PaymentOptionsScreenState extends ConsumerState<PaymentOptionsScreen> {
  String selectedMethod = 'Google Pay';
  bool isSplitPayment = false;
  bool isProcessing = false;

  Future<void> _processPayment(BuildContext context) async {
    final isTournament = widget.data?['isTournamentBooking'] == true || widget.data?['tournament'] != null;
    final router = GoRouter.of(context);
    final payRepo = ref.read(paymentRepositoryProvider);

    await SessionManager.ensureBackendToken();

    if (isTournament) {
      final tournament = widget.data?['tournament'] as Map<String, dynamic>? ?? {};
      final dynamic rawId = tournament['backendId'] ?? tournament['id'] ?? tournament['dbId'];
      final tournId = int.tryParse(rawId?.toString() ?? '') ?? 0;
      if (tournId <= 0) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Invalid tournament ID.'), backgroundColor: Colors.redAccent),
        );
        return;
      }
      final tournName = tournament['name'] ?? tournament['title'] ?? 'Tournament Championship';
      final teamName = widget.data?['teamName']?.toString() ?? 'My Squad FC';

      setState(() => isProcessing = true);
      try {
        final initRes = await payRepo.initiateTournamentPayment(
          tournamentId: tournId,
          teamName: teamName,
          teamTag: widget.data?['teamTag']?.toString(),
          captainName: widget.data?['captainName']?.toString() ?? 'Captain',
          contactPhone: widget.data?['contactPhone']?.toString() ?? '',
          contactEmail: widget.data?['contactEmail']?.toString(),
          emergencyContact: widget.data?['emergencyContact']?.toString(),
          jerseyColor: widget.data?['jerseyColor']?.toString() ?? 'Neon Green',
          skillLevel: widget.data?['skillLevel']?.toString() ?? 'Intermediate / Club',
          playersJson: widget.data?['playersJson']?.toString(),
          playersCount: (widget.data?['playersCount'] as int?) ?? 1,
          specialRequests: widget.data?['specialRequests']?.toString(),
        );
        if (!mounted) return;
        setState(() => isProcessing = false);

        final status = initRes['status']?.toString() ?? '';
        if (status == 'not_required' || status == 'captured') {
          _showTournamentConfirmedDialog(context, router, tournament, tournId.toString(), tournName, teamName);
          return;
        }
        final paymentId = (initRes['payment_id'] as num).toInt();
        final orderId = initRes['order_id']?.toString() ?? '';
        final amount = (initRes['amount'] as num?)?.toDouble() ?? 0.0;
        final provider = initRes['provider']?.toString() ?? 'razorpay';
        if (!mounted) return;
        await _showGatewayCheckoutPendingDialog(
          context,
          paymentId: paymentId,
          orderId: orderId,
          amount: amount,
          provider: provider,
          onVerified: () async {
            if (!mounted) return;
            _showTournamentConfirmedDialog(context, router, tournament, tournId.toString(), tournName, teamName);
          },
        );
      } catch (e) {
        if (!mounted) return;
        setState(() => isProcessing = false);
        _showPaymentErrorDialog(context, _extractErrorMessage(e));
      }
      return;
    }

    final turf = widget.data?['turf'] as Turf?;
    final slot = widget.data?['slot'] as Slot?;
    final selectedDate = widget.data?['selectedDate'] as DateTime?;
    final durationMinutes = (widget.data?['durationMinutes'] as int?) ?? 60;
    final playerCount = (widget.data?['playerCount'] as int?) ?? 1;
    final extras = widget.data?['extras'] as String?;
    final couponCode = widget.data?['couponCode'] as String?;
    final useWallet = (widget.data?['useWallet'] as bool?) ?? (selectedMethod == 'BYS Wallet');

    if (turf == null || slot == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Missing turf or slot selection. Please select a slot again.'),
          backgroundColor: Colors.redAccent,
        ),
      );
      return;
    }

    setState(() => isProcessing = true);
    try {
      final initRes = await payRepo.initiateBookingPayment(
        turfId: turf.id,
        slotId: slot.id,
        durationMinutes: durationMinutes,
        playerCount: playerCount,
        extras: extras,
        couponCode: couponCode,
        useWallet: useWallet,
      );

      if (!mounted) return;
      setState(() => isProcessing = false);

      final status = initRes['status']?.toString() ?? '';
      if (status == 'captured' && initRes['booking_status'] == 'confirmed') {
        ref.invalidate(fetchMyBookingsProvider);
        ref.read(walletProvider.notifier).loadWallet();
        final bookings = await ref.read(bookingRepositoryProvider).getMyBookings();
        final bookingId = (initRes['booking_id'] as num?)?.toInt();
        final confirmedBooking = bookings.where((b) => b.id == bookingId).firstOrNull;
        if (!mounted) return;
        router.push('/booking-success', extra: {
          if (confirmedBooking != null) 'booking': confirmedBooking,
          'turf': turf,
          'slot': slot,
          'selectedDate': selectedDate,
          'paymentMethod': initRes['provider']?.toString() ?? selectedMethod,
        });
        return;
      }

      final paymentId = (initRes['payment_id'] as num).toInt();
      final orderId = initRes['order_id']?.toString() ?? '';
      final amount = (initRes['gateway_amount'] as num?)?.toDouble() ?? 0.0;
      final provider = initRes['provider']?.toString() ?? 'razorpay';
      if (!mounted) return;
      await _showGatewayCheckoutPendingDialog(
        context,
        paymentId: paymentId,
        orderId: orderId,
        amount: amount,
        provider: provider,
        onVerified: () async {
          ref.invalidate(fetchMyBookingsProvider);
          ref.read(walletProvider.notifier).loadWallet();
          final bookings = await ref.read(bookingRepositoryProvider).getMyBookings();
          final bookingId = (initRes['booking_id'] as num?)?.toInt();
          final confirmedBooking = bookings.where((b) => b.id == bookingId).firstOrNull;
          if (!mounted) return;
          router.push('/booking-success', extra: {
            if (confirmedBooking != null) 'booking': confirmedBooking,
            'turf': turf,
            'slot': slot,
            'selectedDate': selectedDate,
            'paymentMethod': selectedMethod,
          });
        },
      );
    } catch (e) {
      try {
        await ref.read(turfRepositoryProvider).unlockSlot(slot.id);
      } catch (_) {}
      if (!mounted) return;
      setState(() => isProcessing = false);
      _showPaymentErrorDialog(context, _extractErrorMessage(e));
    }
  }

  String _extractErrorMessage(Object e) {
    if (e is DioException) {
      final data = e.response?.data;
      if (data is Map && data['detail'] != null) {
        return data['detail'].toString();
      } else if (e.response?.statusCode == 409) {
        return 'This slot has already been booked or is locked by another player.';
      } else if (e.response?.statusCode == 401) {
        return 'Session expired. Please log in again.';
      } else if (e.response?.statusCode == 503) {
        return 'Payment gateway is not yet configured on the server.';
      }
    }
    return 'Payment could not be initiated. Please try again.';
  }

  void _showTournamentConfirmedDialog(
    BuildContext context,
    GoRouter router,
    Map<String, dynamic> tournament,
    String tournId,
    String tournName,
    String teamName,
  ) {
    showDialog(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        backgroundColor: const Color(0xFF0F1B13),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
        title: Row(
          children: [
            const Icon(Icons.check_circle_rounded, color: AppTheme.primaryGreen, size: 28),
            const SizedBox(width: 10),
            Text('Payment Verified', style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
          ],
        ),
        content: Text(
          'Your entry fee payment is verified! Team "$teamName" is officially registered for $tournName.',
          style: GoogleFonts.poppins(color: const Color(0xFFC0D2C6), fontSize: 13),
        ),
        actions: [
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: AppTheme.primaryGreen,
              foregroundColor: Colors.black,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
            ),
            onPressed: () {
              Navigator.pop(ctx);
              router.go('/tournament-hub', extra: {
                ...tournament,
                'id': tournId,
                'initialTab': 0,
                'justRegistered': true,
              });
            },
            child: const Text('View in Tournament Hub', style: TextStyle(fontWeight: FontWeight.bold)),
          ),
        ],
      ),
    );
  }

  Future<void> _showGatewayCheckoutPendingDialog(
    BuildContext context, {
    required int paymentId,
    required String orderId,
    required double amount,
    required String provider,
    required Future<void> Function() onVerified,
  }) async {
    final isSimulated = provider == 'test_simulation';
    final paymentIdCtrl = TextEditingController();
    final sigCtrl = TextEditingController();
    await showDialog(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        backgroundColor: AppTheme.cardDark,
        title: Text(
          isSimulated ? 'Client Test Mode (Simulated Payment)' : 'Complete Gateway Payment',
          style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16),
        ),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                isSimulated
                    ? 'Order: $orderId\nAmount: ₹${amount.toStringAsFixed(2)}\n\nRazorpay live credentials are not configured yet. Use this non-production test dialog to verify server-side payment confirmation or failure.'
                    : 'Order: $orderId\nAmount: ₹${amount.toStringAsFixed(2)}\n\nComplete checkout with Razorpay and verify the payment reference.',
                style: GoogleFonts.poppins(color: Colors.white70, fontSize: 12),
              ),
              if (!isSimulated) ...[
                const SizedBox(height: 12),
                TextField(
                  controller: paymentIdCtrl,
                  style: const TextStyle(color: Colors.white, fontSize: 13),
                  decoration: const InputDecoration(labelText: 'Gateway Payment ID (pay_...)', labelStyle: TextStyle(color: Colors.white54)),
                ),
                TextField(
                  controller: sigCtrl,
                  style: const TextStyle(color: Colors.white, fontSize: 13),
                  decoration: const InputDecoration(labelText: 'Gateway Signature', labelStyle: TextStyle(color: Colors.white54)),
                ),
              ],
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () async {
              if (isSimulated) {
                await ref.read(paymentRepositoryProvider).simulatePayment(
                      paymentId: paymentId,
                      outcome: 'failure',
                      reason: 'Simulated cancellation/failure',
                    );
              } else {
                await ref.read(paymentRepositoryProvider).failPayment(paymentId, reason: 'Cancelled during checkout');
              }
              if (ctx.mounted) Navigator.pop(ctx);
            },
            child: Text(isSimulated ? 'Simulate Failure' : 'Cancel', style: const TextStyle(color: Colors.redAccent)),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(backgroundColor: AppTheme.primaryGreen, foregroundColor: Colors.black),
            onPressed: () async {
              try {
                if (isSimulated) {
                  await ref.read(paymentRepositoryProvider).simulatePayment(
                        paymentId: paymentId,
                        outcome: 'success',
                      );
                } else {
                  final pid = paymentIdCtrl.text.trim();
                  final sig = sigCtrl.text.trim();
                  if (pid.isEmpty || sig.isEmpty) return;
                  await ref.read(paymentRepositoryProvider).verifyPayment(
                        paymentId: paymentId,
                        orderId: orderId,
                        providerPaymentId: pid,
                        signature: sig,
                      );
                }
                if (ctx.mounted) Navigator.pop(ctx);
                await onVerified();
              } catch (e) {
                if (ctx.mounted) {
                  ScaffoldMessenger.of(ctx).showSnackBar(
                    SnackBar(content: Text(_extractErrorMessage(e)), backgroundColor: Colors.redAccent),
                  );
                }
              }
            },
            child: Text(
              isSimulated ? 'Simulate Success' : 'Verify Payment',
              style: const TextStyle(fontWeight: FontWeight.bold),
            ),
          ),
        ],
      ),
    );
  }

  void _showPaymentErrorDialog(BuildContext context, String errorMsg) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: AppTheme.cardDark,
        title: Row(
          children: [
            const Icon(Icons.error_outline, color: Colors.redAccent),
            const SizedBox(width: 8),
            Text(
              'Payment Failed',
              style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.bold),
            ),
          ],
        ),
        content: Text(
          errorMsg,
          style: GoogleFonts.poppins(color: Colors.white70),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: Text(
              'OK',
              style: GoogleFonts.poppins(color: AppTheme.primaryGreen, fontWeight: FontWeight.bold),
            ),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final totalPrice = (widget.data?['totalPrice'] as double?) ?? 1200.0;
    final displayAmount = isSplitPayment ? (totalPrice / 10).toInt() : totalPrice.toInt();

    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      appBar: AppBar(
        title: Text(
          'Select Payment Method',
          style: GoogleFonts.poppins(fontWeight: FontWeight.bold),
        ),
      ),
      body: SafeArea(
        child: Stack(
          children: [
            Column(
              children: [
                Expanded(
                  child: SingleChildScrollView(
                    padding: const EdgeInsets.all(20.0),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        // Sandbox Mode Banner
                        Container(
                          width: double.infinity,
                          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                          decoration: BoxDecoration(
                            color: AppTheme.primaryGreen.withValues(alpha: 0.15),
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: AppTheme.primaryGreen.withValues(alpha: 0.4)),
                          ),
                          child: Row(
                            children: [
                              const Icon(Icons.shield_outlined, color: AppTheme.primaryGreen, size: 20),
                              const SizedBox(width: 10),
                              Expanded(
                                child: Text(
                                  'Secure Server-Verified Payment (Razorpay)',
                                  style: GoogleFonts.poppins(
                                    fontSize: 12,
                                    fontWeight: FontWeight.bold,
                                    color: AppTheme.primaryGreen,
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 20),

                        Text(
                          'UPI Options',
                          style: GoogleFonts.poppins(fontSize: 14, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                        ),
                        const SizedBox(height: 10),
                        _paymentOptionTile('Google Pay', Icons.account_balance_wallet, Colors.blue),
                        _paymentOptionTile('PhonePe', Icons.account_balance_wallet, Colors.purple),
                        _paymentOptionTile('Paytm', Icons.account_balance_wallet, Colors.lightBlue),
                        const SizedBox(height: 24),

                        Text(
                          'Cards & Banking',
                          style: GoogleFonts.poppins(fontSize: 14, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                        ),
                        const SizedBox(height: 10),
                        _paymentOptionTile('Credit / Debit Card', Icons.credit_card, Colors.amber),
                        _paymentOptionTile('Net Banking', Icons.account_balance, Colors.orange),
                        _paymentOptionTile('BYS Wallet', Icons.wallet, AppTheme.primaryGreen),
                        const SizedBox(height: 24),

                        // Split Payment Toggle
                        Container(
                          padding: const EdgeInsets.all(16),
                          decoration: BoxDecoration(
                            color: AppTheme.cardDark,
                            borderRadius: BorderRadius.circular(16),
                            border: Border.all(color: AppTheme.primaryGreen.withValues(alpha: 0.4)),
                          ),
                          child: Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Row(
                                children: [
                                  const Icon(Icons.call_split, color: AppTheme.primaryGreen, size: 22),
                                  const SizedBox(width: 12),
                                  Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Text(
                                        'Split Payment',
                                        style: GoogleFonts.poppins(fontSize: 14, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                                      ),
                                      Text(
                                        'Pay with team (₹${(totalPrice / 10).toInt()} x 10 players)',
                                        style: GoogleFonts.poppins(fontSize: 11, color: AppTheme.textGrey),
                                      ),
                                    ],
                                  ),
                                ],
                              ),
                              Switch(
                                value: isSplitPayment,
                                activeColor: AppTheme.primaryGreen,
                                onChanged: (val) => setState(() => isSplitPayment = val),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                ),

                // Bottom Pay CTA
                Padding(
                  padding: const EdgeInsets.all(20.0),
                  child: SizedBox(
                    width: double.infinity,
                    height: 52,
                    child: ElevatedButton(
                      onPressed: isProcessing ? null : () => _processPayment(context),
                      style: ElevatedButton.styleFrom(
                        backgroundColor: AppTheme.primaryGreen,
                        foregroundColor: Colors.black,
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                      ),
                      child: Text(
                        isSplitPayment ? 'Pay ₹$displayAmount (Your Share)' : 'Pay ₹$displayAmount',
                        style: GoogleFonts.poppins(fontSize: 16, fontWeight: FontWeight.bold),
                      ),
                    ),
                  ),
                ),
              ],
            ),

            if (isProcessing)
              Container(
                color: Colors.black.withValues(alpha: 0.75),
                child: Center(
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 24),
                    decoration: BoxDecoration(
                      color: AppTheme.cardDark,
                      borderRadius: BorderRadius.circular(20),
                      border: Border.all(color: AppTheme.primaryGreen),
                    ),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const CircularProgressIndicator(color: AppTheme.primaryGreen),
                        const SizedBox(height: 20),
                        Text(
                          'Processing via $selectedMethod...',
                          style: GoogleFonts.poppins(fontSize: 14, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                        ),
                        const SizedBox(height: 6),
                        Text(
                          'Communicating with Turf Backend API',
                          style: GoogleFonts.poppins(fontSize: 11, color: AppTheme.textGrey),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _paymentOptionTile(String title, IconData icon, Color iconColor) {
    final isSelected = selectedMethod == title;
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(
          color: isSelected ? AppTheme.primaryGreen : AppTheme.cardBorder,
          width: isSelected ? 1.5 : 1,
        ),
      ),
      child: ListTile(
        onTap: () => setState(() => selectedMethod = title),
        leading: Icon(icon, color: iconColor),
        title: Text(
          title,
          style: GoogleFonts.poppins(fontSize: 14, color: AppTheme.textWhite, fontWeight: isSelected ? FontWeight.bold : FontWeight.normal),
        ),
        trailing: Radio<String>(
          value: title,
          groupValue: selectedMethod,
          activeColor: AppTheme.primaryGreen,
          onChanged: (val) => setState(() => selectedMethod = val!),
        ),
      ),
    );
  }
}
