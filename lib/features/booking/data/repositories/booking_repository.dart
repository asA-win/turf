import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';
import 'package:turf_app/features/booking/domain/models/booking.dart';

part 'booking_repository.g.dart';

class BookingRepository {
  final Dio _dio;

  BookingRepository(this._dio);

  Future<List<Booking>> getMyBookings() async {
    final response = await _dio.get('/bookings/my-bookings');
    return (response.data as List).map((e) => Booking.fromJson(e)).toList();
  }

  Future<Booking> createBooking(
    int turfId,
    int slotId, {
    String bookingType = 'full',
    int durationMinutes = 60,
    int playerCount = 1,
    String? extras,
  }) async {
    final response = await _dio.post('/bookings/', data: {
      'turf_id': turfId,
      'slot_id': slotId,
      'booking_type': bookingType,
      'duration_minutes': durationMinutes,
      'player_count': playerCount,
      if (extras != null && extras.isNotEmpty) 'extras': extras,
    });
    return Booking.fromJson(response.data);
  }

  Future<Map<String, dynamic>> cancelBooking(int bookingId, {String? reason}) async {
    final response = await _dio.post(
      '/bookings/$bookingId/cancel',
      queryParameters: (reason != null && reason.trim().isNotEmpty)
          ? {'reason': reason.trim()}
          : null,
    );
    if (response.data is Map) {
      return Map<String, dynamic>.from(response.data as Map);
    }
    return {'message': 'Booking cancelled'};
  }
}

@riverpod
BookingRepository bookingRepository(Ref ref) {
  return BookingRepository(ref.watch(dioClientProvider));
}

@riverpod
Future<List<Booking>> fetchMyBookings(Ref ref) async {
  final userProfile = await ref.watch(fetchUserProfileProvider.future);
  if (userProfile == null) return [];
  return ref.watch(bookingRepositoryProvider).getMyBookings();
}
