import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:intl/intl.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/booking/data/repositories/payment_repository.dart';
import 'package:turf_app/features/turf_details/data/repositories/turf_repository.dart';
import 'package:turf_app/features/turf_details/domain/models/slot.dart';
import 'package:turf_app/features/turf_details/domain/models/turf.dart';
import 'package:turf_app/features/wallet/presentation/controllers/wallet_provider.dart';

class CheckoutScreen extends ConsumerStatefulWidget {
  final Map<String, dynamic>? data;
  const CheckoutScreen({super.key, this.data});

  @override
  ConsumerState<CheckoutScreen> createState() => _CheckoutScreenState();
}

class _CheckoutScreenState extends ConsumerState<CheckoutScreen> {
  bool useWallet = false;
  bool _proceededToPayment = false;
  bool _isValidatingCoupon = false;
  double _discountAmount = 0.0;
  String? _appliedCouponCode;
  late int _playerCount;
  late int _durationMinutes;
  final TextEditingController _couponController = TextEditingController();

  @override
  void initState() {
    super.initState();
    _playerCount = (widget.data?['playerCount'] as int?) ?? 10;
    _durationMinutes = (widget.data?['durationMinutes'] as int?) ?? 60;
    Future.microtask(() => ref.read(walletProvider.notifier).loadWallet());
  }

  Future<void> _applyCoupon(int turfId, double basePrice) async {
    final code = _couponController.text.trim();
    if (code.isEmpty) {
      setState(() {
        _appliedCouponCode = null;
        _discountAmount = 0.0;
      });
      return;
    }
    setState(() => _isValidatingCoupon = true);
    try {
      final res = await ref.read(paymentRepositoryProvider).validateCoupon(
            code: code,
            turfId: turfId,
            baseAmount: basePrice,
          );
      if (!mounted) return;
      final disc = (res['discount_amount'] as num?)?.toDouble() ?? 0.0;
      setState(() {
        _appliedCouponCode = res['code'] as String? ?? code.toUpperCase();
        _discountAmount = disc;
        _isValidatingCoupon = false;
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Coupon $_appliedCouponCode applied! Saved ₹${disc.toStringAsFixed(0)}'),
          backgroundColor: AppTheme.primaryGreen,
        ),
      );
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _appliedCouponCode = null;
        _discountAmount = 0.0;
        _isValidatingCoupon = false;
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Invalid coupon: ${e.toString()}'),
          backgroundColor: Colors.redAccent,
        ),
      );
    }
  }

  Future<void> _releaseLockIfNeeded() async {
    if (_proceededToPayment) return;
    final slot = widget.data?['slot'] as Slot?;
    if (slot == null) return;
    try {
      await ref.read(turfRepositoryProvider).unlockSlot(slot.id);
    } catch (_) {}
  }

  @override
  Widget build(BuildContext context) {
    final isTournament = widget.data?['isTournamentBooking'] == true || widget.data?['tournament'] != null;
    final tournament = widget.data?['tournament'] as Map<String, dynamic>?;
    final turf = widget.data?['turf'] as Turf?;
    final slot = widget.data?['slot'] as Slot?;
    final selectedDate = widget.data?['selectedDate'] as DateTime?;
    final extras = widget.data?['extras'] as String?;

    final turfName = isTournament
        ? (tournament?['name'] as String? ?? 'Tournament Registration')
        : (turf?.name ?? 'Turf Arena');
    final location = isTournament
        ? (tournament?['venue'] as String? ?? 'Bengaluru')
        : (turf?.location ?? 'Bengaluru');
    final price = (widget.data?['price'] as num?)?.toDouble() ?? ((turf?.pricePerHour ?? 1200.0) * (_durationMinutes / 60.0));
    final walletState = ref.watch(walletProvider);
    final walletBalance = walletState.balance;

    final displayDate = selectedDate ?? slot?.startTime.toLocal();
    final timeStr = isTournament
        ? (tournament?['dates'] as String? ?? 'Scheduled Tournament Fixture')
        : (slot != null
            ? '${DateFormat('EEE, dd MMM yyyy').format(displayDate ?? slot.startTime.toLocal())} • ${DateFormat('hh:mm a').format(slot.startTime.toLocal())} - ${DateFormat('hh:mm a').format(slot.endTime.toLocal())}'
            : 'No slot selected');

    final afterCoupon = (price - _discountAmount).clamp(0.0, price);
    final walletDeduction = useWallet ? walletBalance.clamp(0.0, afterCoupon) : 0.0;
    final total = (afterCoupon - walletDeduction).clamp(0.0, afterCoupon);

    return PopScope(
      onPopInvokedWithResult: (didPop, _) {
        if (didPop) {
          _releaseLockIfNeeded();
        }
      },
      child: Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      appBar: AppBar(
        title: Text(
          'Checkout',
          style: GoogleFonts.poppins(fontWeight: FontWeight.bold),
        ),
      ),
      body: SafeArea(
        child: Column(
          children: [
            Expanded(
              child: SingleChildScrollView(
                padding: const EdgeInsets.all(20.0),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // Turf Booking Summary Card
                    Container(
                      padding: const EdgeInsets.all(16),
                      decoration: BoxDecoration(
                        color: AppTheme.cardDark,
                        borderRadius: BorderRadius.circular(16),
                        border: Border.all(color: AppTheme.cardBorder),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            turfName,
                            style: GoogleFonts.poppins(
                              fontSize: 16,
                              fontWeight: FontWeight.bold,
                              color: AppTheme.textWhite,
                            ),
                          ),
                          Text(
                            location,
                            style: GoogleFonts.poppins(fontSize: 12, color: AppTheme.textGrey),
                          ),
                          const Divider(color: AppTheme.cardBorder, height: 24),
                          Row(
                            children: [
                              const Icon(Icons.calendar_today, color: AppTheme.primaryGreen, size: 16),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  timeStr,
                                  style: GoogleFonts.poppins(fontSize: 12, color: AppTheme.textWhite),
                                ),
                              ),
                            ],
                          ),
                          const SizedBox(height: 8),
                          Row(
                            children: [
                              const Icon(Icons.sports_soccer, color: AppTheme.primaryGreen, size: 16),
                              const SizedBox(width: 8),
                              Text(
                                isTournament
                                    ? '${tournament?['sport'] ?? 'Tournament'} • ${widget.data?['teamName'] ?? 'Team'}'
                                    : (turf?.sportTypes ?? 'Football'),
                                style: GoogleFonts.poppins(fontSize: 12, color: AppTheme.textWhite),
                              ),
                            ],
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 24),

                    // Coupon Row
                    Text(
                      'Offers & Coupons',
                      style: GoogleFonts.poppins(fontSize: 14, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                    ),
                    const SizedBox(height: 8),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
                      decoration: BoxDecoration(
                        color: AppTheme.cardDark,
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: AppTheme.cardBorder),
                      ),
                      child: Row(
                        children: [
                          const Icon(Icons.local_offer_outlined, color: AppTheme.primaryGreen, size: 20),
                          const SizedBox(width: 12),
                          Expanded(
                            child: TextField(
                              controller: _couponController,
                              style: GoogleFonts.poppins(color: AppTheme.textWhite, fontWeight: FontWeight.bold),
                              decoration: const InputDecoration(
                                border: InputBorder.none,
                                enabledBorder: InputBorder.none,
                                focusedBorder: InputBorder.none,
                                hintText: 'Enter coupon code',
                              ),
                            ),
                          ),
                          TextButton(
                            onPressed: _isValidatingCoupon || turf == null
                                ? null
                                : () => _applyCoupon(turf.id, price),
                            child: _isValidatingCoupon
                                ? const SizedBox(
                                    width: 14,
                                    height: 14,
                                    child: CircularProgressIndicator(strokeWidth: 2),
                                  )
                                : Text(
                                    'APPLY',
                                    style: GoogleFonts.poppins(color: AppTheme.primaryGreen, fontWeight: FontWeight.bold),
                                  ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 24),

                    // Wallet Toggle Option
                    Container(
                      padding: const EdgeInsets.all(16),
                      decoration: BoxDecoration(
                        color: AppTheme.cardDark,
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: AppTheme.cardBorder),
                      ),
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          Row(
                            children: [
                              const Icon(Icons.account_balance_wallet_outlined, color: AppTheme.primaryGreen, size: 20),
                              const SizedBox(width: 12),
                              Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    'Use Wallet Balance',
                                    style: GoogleFonts.poppins(fontSize: 13, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                                  ),
                                  Text(
                                    'Available: ₹${walletBalance.toStringAsFixed(2)}',
                                    style: GoogleFonts.poppins(fontSize: 11, color: AppTheme.textGrey),
                                  ),
                                ],
                              ),
                            ],
                          ),
                          Switch(
                            value: useWallet && walletBalance > 0,
                            activeColor: AppTheme.primaryGreen,
                            onChanged: walletBalance > 0
                                ? (val) => setState(() => useWallet = val)
                                : null,
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 24),

                    // Price Breakdown Details
                    Text(
                      'Price Details',
                      style: GoogleFonts.poppins(fontSize: 14, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                    ),
                    const SizedBox(height: 12),
                    _priceRow('Slot Price', '₹${price.toStringAsFixed(2)}'),
                    if (_discountAmount > 0)
                      _priceRow('Coupon (${_appliedCouponCode ?? ''})', '-₹${_discountAmount.toStringAsFixed(2)}', isDiscount: true),
                    if (walletDeduction > 0)
                      _priceRow('Wallet Balance Used', '-₹${walletDeduction.toStringAsFixed(2)}', isDiscount: true),
                    const Divider(color: AppTheme.cardBorder, height: 24),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        Text(
                          'Total Amount',
                          style: GoogleFonts.poppins(fontSize: 16, fontWeight: FontWeight.bold, color: AppTheme.textWhite),
                        ),
                        Text(
                          '₹${total.toInt()}',
                          style: GoogleFonts.poppins(fontSize: 20, fontWeight: FontWeight.bold, color: AppTheme.primaryGreen),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            ),

            // Bottom Proceed Button
            Padding(
              padding: const EdgeInsets.all(20.0),
              child: SizedBox(
                width: double.infinity,
                height: 52,
                child: ElevatedButton(
                  onPressed: () {
                    _proceededToPayment = true;
                    context.push('/payment', extra: {
                      ...?widget.data,
                      'turf': turf,
                      'slot': slot,
                      'selectedDate': displayDate,
                      'durationMinutes': _durationMinutes,
                      'playerCount': _playerCount,
                      if (extras != null) 'extras': extras,
                      if (_appliedCouponCode != null) 'couponCode': _appliedCouponCode,
                      'useWallet': useWallet && walletBalance > 0,
                      'discountAmount': _discountAmount,
                      'totalPrice': total,
                      'isTournamentBooking': isTournament,
                      'tournament': tournament,
                    }).then((_) {
                      _proceededToPayment = false;
                    });
                  },
                  style: ElevatedButton.styleFrom(
                    backgroundColor: AppTheme.primaryGreen,
                    foregroundColor: Colors.black,
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                  ),
                  child: Text(
                    'Proceed to Pay',
                    style: GoogleFonts.poppins(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
            ),
          ],
        ),
      ),
      ),
    );
  }

  Widget _priceRow(String label, String amount, {bool isDiscount = false}) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8.0),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(
            label,
            style: GoogleFonts.poppins(fontSize: 13, color: AppTheme.textGrey),
          ),
          Text(
            amount,
            style: GoogleFonts.poppins(
              fontSize: 13,
              fontWeight: FontWeight.w600,
              color: isDiscount ? AppTheme.primaryGreen : AppTheme.textWhite,
            ),
          ),
        ],
      ),
    );
  }
}
