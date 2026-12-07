// GENERATED CODE - DO NOT MODIFY BY HAND

part of 'booking.dart';

// **************************************************************************
// JsonSerializableGenerator
// **************************************************************************

Booking _$BookingFromJson(Map<String, dynamic> json) => Booking(
  id: (json['id'] as num).toInt(),
  userId: (json['user_id'] as num).toInt(),
  turfId: (json['turf_id'] as num).toInt(),
  slotId: (json['slot_id'] as num).toInt(),
  bookingDate: DateTime.parse(json['booking_date'] as String),
  totalPrice: (json['total_price'] as num).toDouble(),
  status: json['status'] as String,
  bookingType: json['booking_type'] as String? ?? 'full',
  durationMinutes: (json['duration_minutes'] as num?)?.toInt() ?? 60,
  playerCount: (json['player_count'] as num?)?.toInt() ?? 1,
  extras: json['extras'] as String?,
  passCode: json['pass_code'] as String?,
  checkedInAt:
      json['checked_in_at'] == null
          ? null
          : DateTime.parse(json['checked_in_at'] as String),
  turfName: json['turf_name'] as String?,
  turfLocation: json['turf_location'] as String?,
  turfImageUrl: json['turf_image_url'] as String?,
  slotStartTime:
      json['slot_start_time'] == null
          ? null
          : DateTime.parse(json['slot_start_time'] as String),
  slotEndTime:
      json['slot_end_time'] == null
          ? null
          : DateTime.parse(json['slot_end_time'] as String),
  turf:
      json['turf'] == null
          ? null
          : Turf.fromJson(json['turf'] as Map<String, dynamic>),
  slot:
      json['slot'] == null
          ? null
          : Slot.fromJson(json['slot'] as Map<String, dynamic>),
);

Map<String, dynamic> _$BookingToJson(Booking instance) => <String, dynamic>{
  'id': instance.id,
  'user_id': instance.userId,
  'turf_id': instance.turfId,
  'slot_id': instance.slotId,
  'booking_date': instance.bookingDate.toIso8601String(),
  'total_price': instance.totalPrice,
  'status': instance.status,
  'booking_type': instance.bookingType,
  'duration_minutes': instance.durationMinutes,
  'player_count': instance.playerCount,
  'extras': instance.extras,
  'pass_code': instance.passCode,
  'checked_in_at': instance.checkedInAt?.toIso8601String(),
  'turf_name': instance.turfName,
  'turf_location': instance.turfLocation,
  'turf_image_url': instance.turfImageUrl,
  'slot_start_time': instance.slotStartTime?.toIso8601String(),
  'slot_end_time': instance.slotEndTime?.toIso8601String(),
  'turf': instance.turf,
  'slot': instance.slot,
};
