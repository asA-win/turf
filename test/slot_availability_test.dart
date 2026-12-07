import 'package:flutter_test/flutter_test.dart';
import 'package:turf_app/features/turf_details/domain/models/slot.dart';
import 'package:turf_app/features/turf_details/presentation/screens/slot_selection_screen.dart';

void main() {
  final baseTime = DateTime.utc(2026, 12, 5, 14, 0, 0);

  Slot makeSlot({
    bool isBooked = false,
    DateTime? lockedUntil,
    int? lockedBy,
  }) {
    return Slot(
      id: 42,
      turfId: 1,
      startTime: baseTime,
      endTime: baseTime.add(const Duration(hours: 1)),
      isBooked: isBooked,
      capacity: 10,
      currentBookings: isBooked ? 10 : 0,
      lockedUntil: lockedUntil,
      lockedBy: lockedBy,
    );
  }

  group('Slot availability and WebSocket updates', () {
    test('slot_toggled blocked marks slot unavailable and unblocked restores availability', () {
      final now = DateTime.utc(2026, 12, 5, 10, 0, 0);
      final openSlot = makeSlot();
      expect(isSlotUnavailable(openSlot, currentUserId: 7, nowUtc: now), isFalse);

      final blocked = applySlotWsEventToSlot(
        openSlot,
        {
          'type': 'slot_toggled',
          'slot_id': 42,
          'turf_id': 1,
          'is_blocked': true,
          'is_booked': false,
          'locked_until': now.add(const Duration(days: 30)).toIso8601String(),
        },
        nowUtc: now,
      );
      expect(isSlotOwnerBlocked(blocked, nowUtc: now), isTrue);
      expect(isSlotUnavailable(blocked, currentUserId: 7, nowUtc: now), isTrue);

      final unblocked = applySlotWsEventToSlot(
        blocked,
        {
          'type': 'slot_toggled',
          'slot_id': 42,
          'turf_id': 1,
          'is_blocked': false,
          'is_booked': false,
          'locked_until': null,
        },
        nowUtc: now,
      );
      expect(isSlotOwnerBlocked(unblocked, nowUtc: now), isFalse);
      expect(isSlotUnavailable(unblocked, currentUserId: 7, nowUtc: now), isFalse);
    });

    test('slot_toggled unblocked keeps booked slot unavailable', () {
      final now = DateTime.utc(2026, 12, 5, 10, 0, 0);
      final bookedSlot = makeSlot(isBooked: true);
      final result = applySlotWsEventToSlot(
        bookedSlot,
        {
          'type': 'slot_toggled',
          'slot_id': 42,
          'is_blocked': false,
          'is_booked': true,
        },
        nowUtc: now,
      );
      expect(isSlotUnavailable(result, currentUserId: 7, nowUtc: now), isTrue);
    });

    test('active temporary lock is unavailable to other customers but expires cleanly', () {
      final now = DateTime.utc(2026, 12, 5, 10, 0, 0);
      final openSlot = makeSlot();

      final locked = applySlotWsEventToSlot(
        openSlot,
        {
          'type': 'slot_locked',
          'slot_id': 42,
          'locked_by': 99,
          'locked_until': now.add(const Duration(minutes: 10)).toIso8601String(),
        },
        nowUtc: now,
      );

      // Unavailable to user 7, available to locking user 99
      expect(isSlotUnavailable(locked, currentUserId: 7, nowUtc: now), isTrue);
      expect(isSlotUnavailable(locked, currentUserId: 99, nowUtc: now), isFalse);

      // After 11 minutes, lock is expired and slot is available again
      final afterExpiry = now.add(const Duration(minutes: 11));
      expect(isSlotUnavailable(locked, currentUserId: 7, nowUtc: afterExpiry), isFalse);
    });

    test('slot_released clears temporary lock and slot_booked marks slot booked', () {
      final now = DateTime.utc(2026, 12, 5, 10, 0, 0);
      final lockedSlot = makeSlot(
        lockedBy: 99,
        lockedUntil: now.add(const Duration(minutes: 10)),
      );

      final released = applySlotWsEventToSlot(
        lockedSlot,
        {'type': 'slot_released', 'slot_id': 42, 'is_booked': false},
        nowUtc: now,
      );
      expect(isSlotUnavailable(released, currentUserId: 7, nowUtc: now), isFalse);

      final booked = applySlotWsEventToSlot(
        released,
        {'type': 'slot_booked', 'slot_id': 42, 'is_booked': true, 'current_bookings': 10},
        nowUtc: now,
      );
      expect(booked.isBooked, isTrue);
      expect(isSlotUnavailable(booked, currentUserId: 7, nowUtc: now), isTrue);
    });
  });
}
