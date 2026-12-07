import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:turf_app/core/providers/api_client.dart';

final paymentRepositoryProvider = Provider<PaymentRepository>((ref) {
  return PaymentRepository(ref.watch(dioClientProvider));
});

class PaymentRepository {
  final Dio _dio;

  PaymentRepository(this._dio);

  Future<Map<String, dynamic>> validateCoupon({
    required String code,
    required int turfId,
    required double baseAmount,
  }) async {
    final res = await _dio.post('/payments/coupons/validate', data: {
      'code': code.trim(),
      'turf_id': turfId,
      'base_amount': baseAmount,
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<Map<String, dynamic>> quoteBooking({
    required int turfId,
    String bookingType = 'full',
    int durationMinutes = 60,
    int playerCount = 1,
    String? couponCode,
  }) async {
    final res = await _dio.post('/payments/bookings/quote', data: {
      'turf_id': turfId,
      'booking_type': bookingType,
      'duration_minutes': durationMinutes,
      'player_count': playerCount,
      if (couponCode != null && couponCode.trim().isNotEmpty) 'coupon_code': couponCode.trim(),
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<Map<String, dynamic>> initiateBookingPayment({
    required int turfId,
    required int slotId,
    String bookingType = 'full',
    int durationMinutes = 60,
    int playerCount = 1,
    String? extras,
    String? couponCode,
    bool useWallet = false,
    String? idempotencyKey,
  }) async {
    final res = await _dio.post('/payments/bookings/initiate', data: {
      'turf_id': turfId,
      'slot_id': slotId,
      'booking_type': bookingType,
      'duration_minutes': durationMinutes,
      'player_count': playerCount,
      if (extras != null) 'extras': extras,
      if (couponCode != null && couponCode.trim().isNotEmpty) 'coupon_code': couponCode.trim(),
      'use_wallet': useWallet,
      if (idempotencyKey != null) 'idempotency_key': idempotencyKey,
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<Map<String, dynamic>> initiateTournamentPayment({
    required int tournamentId,
    required String teamName,
    String? teamTag,
    required String captainName,
    required String contactPhone,
    String? contactEmail,
    String? emergencyContact,
    String jerseyColor = 'Neon Green',
    String skillLevel = 'Intermediate / Club',
    String? playersJson,
    int playersCount = 1,
    String? specialRequests,
    String? idempotencyKey,
  }) async {
    final res = await _dio.post('/payments/tournaments/initiate', data: {
      'tournament_id': tournamentId,
      'team_name': teamName,
      if (teamTag != null) 'team_tag': teamTag,
      'captain_name': captainName,
      'contact_phone': contactPhone,
      if (contactEmail != null) 'contact_email': contactEmail,
      if (emergencyContact != null) 'emergency_contact': emergencyContact,
      'jersey_color': jerseyColor,
      'skill_level': skillLevel,
      if (playersJson != null) 'players_json': playersJson,
      'players_count': playersCount,
      if (specialRequests != null) 'special_requests': specialRequests,
      if (idempotencyKey != null) 'idempotency_key': idempotencyKey,
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<Map<String, dynamic>> initiateWalletTopup({
    required double amount,
    String? idempotencyKey,
  }) async {
    final res = await _dio.post('/payments/wallet/topup/initiate', data: {
      'amount': amount,
      if (idempotencyKey != null) 'idempotency_key': idempotencyKey,
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<Map<String, dynamic>> verifyPayment({
    required int paymentId,
    required String orderId,
    required String providerPaymentId,
    required String signature,
  }) async {
    final res = await _dio.post('/payments/verify', data: {
      'payment_id': paymentId,
      'razorpay_order_id': orderId,
      'razorpay_payment_id': providerPaymentId,
      'razorpay_signature': signature,
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<void> failPayment(int paymentId, {String? reason}) async {
    await _dio.post('/payments/$paymentId/fail', data: {
      if (reason != null) 'reason': reason,
    });
  }

  Future<Map<String, dynamic>> simulatePayment({
    required int paymentId,
    required String outcome,
    String? reason,
  }) async {
    final res = await _dio.post('/payments/simulate', data: {
      'payment_id': paymentId,
      'outcome': outcome,
      if (reason != null) 'reason': reason,
    });
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<List<Map<String, dynamic>>> getMyPayments() async {
    final res = await _dio.get('/payments/my');
    return (res.data as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
  }
}
