import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:intl/intl.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/booking/data/repositories/booking_repository.dart';
import 'package:turf_app/features/booking/domain/models/booking.dart';

class CheckInQrScreen extends ConsumerStatefulWidget {
  final Booking? booking;
  const CheckInQrScreen({super.key, this.booking});

  @override
  ConsumerState<CheckInQrScreen> createState() => _CheckInQrScreenState();
}

class _CheckInQrScreenState extends ConsumerState<CheckInQrScreen> with SingleTickerProviderStateMixin {
  late TabController _tabController;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 2, vsync: this);
  }

  Booking? _resolveBooking() {
    if (widget.booking != null) return widget.booking;
    final list = ref.watch(fetchMyBookingsProvider).valueOrNull ?? [];
    final confirmed = list.where((b) => b.status.toLowerCase() == 'confirmed').toList();
    if (confirmed.isNotEmpty) return confirmed.first;
    return list.isNotEmpty ? list.first : null;
  }

  @override
  Widget build(BuildContext context) {
    final resolved = _resolveBooking();

    return Scaffold(
      backgroundColor: AppTheme.backgroundBlack,
      appBar: AppBar(
        title: const Text('Check-In'),
        leading: IconButton(
          icon: const Icon(Icons.arrow_back),
          onPressed: () => context.pop(),
        ),
        bottom: TabBar(
          controller: _tabController,
          indicatorColor: AppTheme.primaryGreen,
          labelColor: AppTheme.primaryGreen,
          unselectedLabelColor: AppTheme.textGrey,
          tabs: const [
            Tab(text: 'QR Code'),
            Tab(text: 'Manual Code'),
          ],
        ),
      ),
      body: SafeArea(
        child: resolved == null
            ? Center(
                child: Text(
                  'No active booking available for check-in.',
                  style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 14),
                ),
              )
            : TabBarView(
                controller: _tabController,
                children: [
                  _buildQrView(resolved),
                  _buildManualView(resolved),
                ],
              ),
      ),
    );
  }

  Widget _buildQrView(Booking booking) {
    final passCode = booking.passCode ?? 'BYS-${booking.id.toString().padLeft(6, '0')}';
    final turfName = booking.turf?.name ?? booking.turfName ?? 'Turf #${booking.turfId}';
    final start = (booking.slotStartTime ?? booking.slot?.startTime ?? booking.bookingDate).toLocal();
    final dateTimeLabel = DateFormat('dd MMM yyyy, hh:mm a').format(start);

    return SingleChildScrollView(
      padding: const EdgeInsets.all(24),
      child: Column(
        children: [
          Text('Show this QR code to the turf staff to check-in', textAlign: TextAlign.center, style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 13)),
          const SizedBox(height: 24),
          Container(
            padding: const EdgeInsets.all(24),
            decoration: BoxDecoration(
              color: Colors.white,
              borderRadius: BorderRadius.circular(20),
            ),
            child: Column(
              children: [
                const Icon(Icons.qr_code_2, size: 220, color: Colors.black),
                Text(passCode, style: GoogleFonts.poppins(color: Colors.black, fontWeight: FontWeight.bold, fontSize: 16)),
              ],
            ),
          ),
          const SizedBox(height: 24),
          Text('Booking ID: #${booking.id}', style: GoogleFonts.poppins(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 14)),
          Text('$turfName • $dateTimeLabel', style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 12)),
          const SizedBox(height: 16),
          Text(
            booking.checkedInAt != null
                ? 'Checked in at ${DateFormat('hh:mm a').format(booking.checkedInAt!.toLocal())}'
                : 'Check-in available 15 mins before your slot.',
            style: GoogleFonts.poppins(color: AppTheme.primaryGreen, fontSize: 12),
          ),
          const SizedBox(height: 24),
          TextButton.icon(
            onPressed: () => context.push('/support-center'),
            icon: const Icon(Icons.help_outline, color: AppTheme.textGrey),
            label: Text('Facing issues? Contact Support', style: GoogleFonts.poppins(color: AppTheme.textGrey)),
          ),
        ],
      ),
    );
  }

  Widget _buildManualView(Booking booking) {
    final passCode = booking.passCode ?? 'BYS-${booking.id.toString().padLeft(6, '0')}';
    return Padding(
      padding: const EdgeInsets.all(24),
      child: Column(
        children: [
          Text('Tell this pass code to the venue staff', style: GoogleFonts.poppins(color: AppTheme.textGrey, fontSize: 14)),
          const SizedBox(height: 40),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 20),
            decoration: BoxDecoration(
              color: AppTheme.cardDark,
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: AppTheme.primaryGreen, width: 2),
            ),
            child: SelectableText(
              passCode,
              style: GoogleFonts.poppins(fontSize: 24, fontWeight: FontWeight.bold, letterSpacing: 2, color: AppTheme.primaryGreen),
            ),
          ),
        ],
      ),
    );
  }
}
