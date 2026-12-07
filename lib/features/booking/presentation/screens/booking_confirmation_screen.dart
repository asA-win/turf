import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:intl/intl.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/booking/data/repositories/booking_repository.dart';
import 'package:turf_app/features/booking/domain/models/booking.dart';

class BookingConfirmationScreen extends ConsumerWidget {
  final Booking? booking;
  const BookingConfirmationScreen({super.key, this.booking});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    Booking? resolved = booking;
    if (resolved == null) {
      final list = ref.watch(fetchMyBookingsProvider).valueOrNull ?? [];
      if (list.isNotEmpty) resolved = list.first;
    }

    final turfName = resolved?.turf?.name ?? resolved?.turfName ?? 'Turf Arena';
    final location = resolved?.turf?.location ?? resolved?.turfLocation ?? 'Venue Location';
    final slotStart = (resolved?.slotStartTime ?? resolved?.slot?.startTime ?? resolved?.bookingDate)?.toLocal();
    final slotEnd = (resolved?.slotEndTime ?? resolved?.slot?.endTime)?.toLocal();
    final dateStr = slotStart != null ? DateFormat('dd MMM yyyy').format(slotStart) : '—';
    final timeStr = (slotStart != null && slotEnd != null)
        ? '${DateFormat('hh:mm a').format(slotStart)} - ${DateFormat('hh:mm a').format(slotEnd)}'
        : (slotStart != null ? DateFormat('hh:mm a').format(slotStart) : '—');
    final durationStr = resolved != null ? '${resolved.durationMinutes} mins' : '—';
    final playersStr = resolved != null ? '${resolved.playerCount} Players' : '—';
    final idStr = resolved != null ? (resolved.passCode ?? '#${resolved.id}') : '—';
    final totalStr = resolved != null ? '₹${resolved.totalPrice.toInt()}' : '—';

    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              const SizedBox(height: 20),
              Text(
                'Booking Confirmed! 🎉',
                style: GoogleFonts.poppins(
                  fontSize: 22,
                  fontWeight: FontWeight.bold,
                  color: Colors.white,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                "We're excited to see you play.",
                style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13),
              ),
              const SizedBox(height: 24),
              Container(
                decoration: BoxDecoration(
                  color: AppTheme.cardDark,
                  borderRadius: BorderRadius.circular(16),
                  border: Border.all(color: AppTheme.cardBorder),
                ),
                padding: const EdgeInsets.all(16),
                child: Column(
                  children: [
                    Row(
                      children: [
                        Container(
                          width: 50,
                          height: 50,
                          decoration: BoxDecoration(
                            color: AppTheme.surfaceDark,
                            borderRadius: BorderRadius.circular(8),
                          ),
                          child: const Icon(Icons.sports_soccer, color: AppTheme.primaryGreen),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(turfName, style: GoogleFonts.poppins(fontWeight: FontWeight.bold, color: Colors.white, fontSize: 15)),
                              Text(location, style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 12)),
                            ],
                          ),
                        ),
                      ],
                    ),
                    const Divider(color: AppTheme.cardBorder, height: 24),
                    _infoRow('Date', dateStr),
                    _infoRow('Time', timeStr),
                    _infoRow('Duration', durationStr),
                    _infoRow('Players', playersStr),
                    _infoRow('Booking Pass', idStr),
                    _infoRow('Total Paid', totalStr, isBold: true),
                  ],
                ),
              ),
              const SizedBox(height: 32),
              ElevatedButton(
                onPressed: () => context.push('/qr-entry-pass', extra: resolved),
                child: const Text('View Entry Pass'),
              ),
              const SizedBox(height: 12),
              OutlinedButton(
                onPressed: () => context.push('/invite-players'),
                style: OutlinedButton.styleFrom(
                  side: const BorderSide(color: AppTheme.primaryGreen),
                  minimumSize: const Size(double.infinity, 50),
                ),
                child: Text('Share Booking', style: GoogleFonts.poppins(color: AppTheme.primaryGreen, fontWeight: FontWeight.bold)),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _infoRow(String label, String val, {bool isBold = false}) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10.0),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(label, style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13)),
          Text(val, style: GoogleFonts.poppins(color: isBold ? AppTheme.primaryGreen : Colors.white, fontWeight: isBold ? FontWeight.bold : FontWeight.w600, fontSize: 13)),
        ],
      ),
    );
  }
}
