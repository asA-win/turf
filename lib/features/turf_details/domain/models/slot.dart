import 'package:json_annotation/json_annotation.dart';

part 'slot.g.dart';

@JsonSerializable()
class Slot {
  final int id;
  @JsonKey(name: 'turf_id')
  final int turfId;
  @JsonKey(name: 'start_time')
  final DateTime startTime;
  @JsonKey(name: 'end_time')
  final DateTime endTime;
  @JsonKey(name: 'is_booked')
  final bool isBooked;
  final int capacity;
  @JsonKey(name: 'current_bookings')
  final int currentBookings;
  @JsonKey(name: 'locked_until', fromJson: _parseUtcNullable, toJson: _toIsoNullable)
  final DateTime? lockedUntil;
  @JsonKey(name: 'locked_by')
  final int? lockedBy;

  Slot({
    required this.id,
    required this.turfId,
    required this.startTime,
    required this.endTime,
    required this.isBooked,
    this.capacity = 1,
    this.currentBookings = 0,
    this.lockedUntil,
    this.lockedBy,
  });

  static DateTime? _parseUtcNullable(dynamic value) {
    if (value == null) return null;
    final raw = value.toString().trim();
    if (raw.isEmpty) return null;
    if (raw.endsWith('Z') || raw.contains('+') || RegExp(r'-\d{2}:\d{2}$').hasMatch(raw)) {
      return DateTime.parse(raw).toUtc();
    }
    return DateTime.parse('${raw}Z').toUtc();
  }

  static String? _toIsoNullable(DateTime? dt) => dt?.toUtc().toIso8601String();

  factory Slot.fromJson(Map<String, dynamic> json) => _$SlotFromJson(json);
  Map<String, dynamic> json() => _$SlotToJson(this);

  Slot copyWith({
    int? id,
    int? turfId,
    DateTime? startTime,
    DateTime? endTime,
    bool? isBooked,
    int? capacity,
    int? currentBookings,
    DateTime? lockedUntil,
    int? lockedBy,
    bool clearLock = false,
  }) {
    return Slot(
      id: id ?? this.id,
      turfId: turfId ?? this.turfId,
      startTime: startTime ?? this.startTime,
      endTime: endTime ?? this.endTime,
      isBooked: isBooked ?? this.isBooked,
      capacity: capacity ?? this.capacity,
      currentBookings: currentBookings ?? this.currentBookings,
      lockedUntil: clearLock ? null : (lockedUntil ?? this.lockedUntil),
      lockedBy: clearLock ? null : (lockedBy ?? this.lockedBy),
    );
  }
}
