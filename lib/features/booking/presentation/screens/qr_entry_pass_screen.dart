import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:intl/intl.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/booking/data/repositories/booking_repository.dart';
import 'package:turf_app/features/booking/domain/models/booking.dart';

class QrEntryPassScreen extends ConsumerWidget {
  final Booking? booking;
  const QrEntryPassScreen({super.key, this.booking});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    Booking? resolved = booking;
    if (resolved == null) {
      final list = ref.watch(fetchMyBookingsProvider).valueOrNull ?? [];
      final active = list.where((b) => b.status.toLowerCase() == 'confirmed').toList();
      if (active.isNotEmpty) {
        resolved = active.first;
      } else if (list.isNotEmpty) {
        resolved = list.first;
      }
    }

    if (resolved == null) {
      return Scaffold(
        backgroundColor: AppTheme.backgroundBlack,
        appBar: AppBar(
          title: const Text('Your Entry Pass'),
          leading: IconButton(
            icon: const Icon(Icons.arrow_back),
            onPressed: () => context.pop(),
          ),
        ),
        body: Center(
          child: Text(
            'No active booking pass found.',
            style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 14),
          ),
        ),
      );
    }

    final passCode = resolved.passCode ?? 'BYS-${resolved.id.toString().padLeft(6, '0')}';
    final slotStart = (resolved.slotStartTime ?? resolved.slot?.startTime ?? resolved.bookingDate).toLocal();
    final slotEnd = (resolved.slotEndTime ?? resolved.slot?.endTime)?.toLocal();
    final dateStr = DateFormat('dd MMM yyyy').format(slotStart);
    final timeStr = slotEnd != null
        ? '${DateFormat('hh:mm a').format(slotStart)} - ${DateFormat('hh:mm a').format(slotEnd)}'
        : DateFormat('hh:mm a').format(slotStart);
    final turfName = resolved.turf?.name ?? resolved.turfName ?? 'Turf #${resolved.turfId}';

    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      appBar: AppBar(
        title: const Text('Your Entry Pass'),
        leading: IconButton(
          icon: const Icon(Icons.arrow_back),
          onPressed: () => context.pop(),
        ),
      ),
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24),
          child: Column(
            children: [
              Text(
                'Show this pass at $turfName',
                style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13),
              ),
              const SizedBox(height: 20),
              Container(
                padding: const EdgeInsets.all(24),
                decoration: BoxDecoration(
                  color: Colors.white,
                  borderRadius: BorderRadius.circular(20),
                ),
                child: Column(
                  children: [
                    const Icon(Icons.qr_code_2, size: 200, color: Colors.black),
                    const SizedBox(height: 12),
                    SelectableText(
                      passCode,
                      style: GoogleFonts.poppins(color: Colors.black, fontWeight: FontWeight.bold, fontSize: 18, letterSpacing: 1.2),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 24),
              Container(
                padding: const EdgeInsets.all(16),
                decoration: BoxDecoration(
                  color: AppTheme.cardDark,
                  borderRadius: BorderRadius.circular(12),
                  border: Border.all(color: AppTheme.cardBorder),
                ),
                child: Column(
                  children: [
                    _info('Booking ID', '#${resolved.id}'),
                    _info('Pass Code', passCode),
                    _info('Venue', turfName),
                    _info('Date', dateStr),
                    _info('Time', timeStr),
                    _info('Status', resolved.checkedInAt != null ? 'CHECKED IN' : resolved.status.toUpperCase()),
                  ],
                ),
              ),
              const SizedBox(height: 12),
              Text(
                'Please arrive 15 mins before your slot.',
                style: GoogleFonts.poppins(color: AppTheme.primaryGreen, fontSize: 12),
              ),
              const SizedBox(height: 24),
              ElevatedButton.icon(
                onPressed: () {
                  Clipboard.setData(ClipboardData(text: passCode));
                  ScaffoldMessenger.of(context).showSnackBar(
                    SnackBar(content: Text('Pass code $passCode copied to clipboard')),
                  );
                },
                icon: const Icon(Icons.copy, color: Colors.black),
                label: const Text('Copy Pass Code'),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _info(String k, String v) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6.0),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(k, style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13)),
          Text(v, style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 13)),
        ],
      ),
    );
  }
}
