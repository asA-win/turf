import 'package:json_annotation/json_annotation.dart';
import 'package:turf_app/features/turf_details/domain/models/slot.dart';
import 'package:turf_app/features/turf_details/domain/models/turf.dart';

part 'booking.g.dart';

@JsonSerializable()
class Booking {
  final int id;
  @JsonKey(name: 'user_id')
  final int userId;
  @JsonKey(name: 'turf_id')
  final int turfId;
  @JsonKey(name: 'slot_id')
  final int slotId;
  @JsonKey(name: 'booking_date')
  final DateTime bookingDate;
  @JsonKey(name: 'total_price')
  final double totalPrice;
  final String status;
  @JsonKey(name: 'booking_type')
  final String bookingType; // 'full' or 'join'
  @JsonKey(name: 'duration_minutes')
  final int durationMinutes;
  @JsonKey(name: 'player_count')
  final int playerCount;
  final String? extras;
  @JsonKey(name: 'pass_code')
  final String? passCode;
  @JsonKey(name: 'checked_in_at')
  final DateTime? checkedInAt;
  @JsonKey(name: 'turf_name')
  final String? turfName;
  @JsonKey(name: 'turf_location')
  final String? turfLocation;
  @JsonKey(name: 'turf_image_url')
  final String? turfImageUrl;
  @JsonKey(name: 'slot_start_time')
  final DateTime? slotStartTime;
  @JsonKey(name: 'slot_end_time')
  final DateTime? slotEndTime;
  final Turf? turf;
  final Slot? slot;

  Booking({
    required this.id,
    required this.userId,
    required this.turfId,
    required this.slotId,
    required this.bookingDate,
    required this.totalPrice,
    required this.status,
    this.bookingType = 'full',
    this.durationMinutes = 60,
    this.playerCount = 1,
    this.extras,
    this.passCode,
    this.checkedInAt,
    this.turfName,
    this.turfLocation,
    this.turfImageUrl,
    this.slotStartTime,
    this.slotEndTime,
    this.turf,
    this.slot,
  });

  factory Booking.fromJson(Map<String, dynamic> json) => _$BookingFromJson(json);
  Map<String, dynamic> toJson() => _$BookingToJson(this);
}
