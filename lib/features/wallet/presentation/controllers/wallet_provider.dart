import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/booking/data/repositories/payment_repository.dart';

class WalletTopUpResult {
  final bool success;
  final String message;

  const WalletTopUpResult({
    required this.success,
    required this.message,
  });
}

class WalletTransaction {
  final String title;
  final String date;
  final String amount;
  final bool isCredit;

  const WalletTransaction({
    required this.title,
    required this.date,
    required this.amount,
    required this.isCredit,
  });
}

class WalletState {
  final double balance;
  final int coins;
  final int gems;
  final List<WalletTransaction> transactions;

  const WalletState({
    this.balance = 0.0,
    this.coins = 0,
    this.gems = 0,
    this.transactions = const [],
  });

  WalletState copyWith({
    double? balance,
    int? coins,
    int? gems,
    List<WalletTransaction>? transactions,
  }) {
    return WalletState(
      balance: balance ?? this.balance,
      coins: coins ?? this.coins,
      gems: gems ?? this.gems,
      transactions: transactions ?? this.transactions,
    );
  }
}

class WalletNotifier extends StateNotifier<WalletState> {
  final Ref ref;

  WalletNotifier(this.ref) : super(const WalletState()) {
    loadWallet();
  }

  Future<void> loadWallet() async {
    try {
      final dio = ref.read(dioClientProvider);
      final walletResp = await dio.get('/users/wallet');
      final txResp = await dio.get('/users/wallet/transactions');

      final balance = (walletResp.data['balance'] as num?)?.toDouble() ?? 0.0;
      final coins = (walletResp.data['coins'] as num?)?.toInt() ?? 50;

      final txList = (txResp.data as List? ?? []).map((t) {
        final amountVal = (t['amount'] as num?)?.toDouble() ?? 0.0;
        final isCredit = t['transaction_type'] == 'credit';
        final title = t['title']?.toString() ?? (isCredit ? 'Wallet Top-Up' : 'Wallet Payment');
        final createdAtStr = t['created_at']?.toString() ?? '';
        return WalletTransaction(
          title: title,
          date: createdAtStr.isNotEmpty ? createdAtStr.split('T').first : 'Recent',
          amount: '${isCredit ? "+" : "-"}₹${amountVal.toInt()}',
          isCredit: isCredit,
        );
      }).toList();

      if (!mounted) return;
      state = state.copyWith(
        balance: balance,
        coins: coins,
        transactions: txList,
      );
    } catch (e) {
      debugPrint('[LOAD WALLET ERROR] $e');
    }
  }

  void updateFromRealtime(double balance, int? coins) {
    state = state.copyWith(
      balance: balance,
      coins: coins ?? state.coins,
    );
  }

  Future<WalletTopUpResult> topUp(double amount) async {
    if (amount <= 0) {
      return const WalletTopUpResult(
        success: false,
        message: 'Enter a valid top-up amount.',
      );
    }

    try {
      await SessionManager.ensureBackendToken();
      final payRepo = ref.read(paymentRepositoryProvider);
      final initRes = await payRepo.initiateWalletTopup(amount: amount);
      final provider = initRes['provider']?.toString() ?? '';
      final paymentId = (initRes['payment_id'] as num?)?.toInt();

      if (provider == 'test_simulation' && paymentId != null) {
        await payRepo.simulatePayment(
          paymentId: paymentId,
          outcome: 'success',
        );
        await loadWallet();
        return WalletTopUpResult(
          success: true,
          message: '₹${amount.toInt()} added to BYS Wallet (Test Mode)!',
        );
      }

      if (initRes['status']?.toString() == 'captured') {
        await loadWallet();
        return WalletTopUpResult(
          success: true,
          message: '₹${amount.toInt()} added to BYS Wallet successfully!',
        );
      }

      return const WalletTopUpResult(
        success: false,
        message: 'Complete payment gateway verification to credit your wallet.',
      );
    } on DioException catch (e) {
      debugPrint('[TOPUP WALLET ERROR] $e');
      final data = e.response?.data;
      final detail = data is Map ? data['detail']?.toString() : null;
      return WalletTopUpResult(
        success: false,
        message: (detail != null && detail.isNotEmpty)
            ? detail
            : 'Unable to initiate wallet top-up right now.',
      );
    } catch (e) {
      debugPrint('[TOPUP WALLET ERROR] $e');
      return const WalletTopUpResult(
        success: false,
        message: 'Unable to complete wallet top-up right now.',
      );
    }
  }

  void reset() {
    state = const WalletState();
  }
}

final walletProvider = StateNotifierProvider<WalletNotifier, WalletState>((ref) {
  return WalletNotifier(ref);
});
