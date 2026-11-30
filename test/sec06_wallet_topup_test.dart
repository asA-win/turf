import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/features/wallet/presentation/controllers/wallet_provider.dart';
import 'package:turf_app/features/wallet/presentation/screens/wallet_screen.dart';

void main() {
  testWidgets(
    'WalletScreen keeps Add Money feature visible and does not credit fake balance when backend returns 403',
    (tester) async {
      final dio = Dio(BaseOptions(baseUrl: 'http://localhost'));
      dio.interceptors.add(
        InterceptorsWrapper(
          onRequest: (options, handler) {
            if (options.path == '/users/wallet') {
              return handler.resolve(
                Response(
                  requestOptions: options,
                  statusCode: 200,
                  data: {'balance': 500.0, 'coins': 120},
                ),
              );
            }
            if (options.path == '/users/wallet/transactions') {
              return handler.resolve(
                Response(requestOptions: options, statusCode: 200, data: []),
              );
            }
            if (options.path == '/users/wallet/add-money') {
              return handler.reject(
                DioException(
                  requestOptions: options,
                  response: Response(
                    requestOptions: options,
                    statusCode: 403,
                    data: {
                      'detail':
                          'Direct wallet top-up is disabled until verified payment gateway checkout is active.',
                    },
                  ),
                  type: DioExceptionType.badResponse,
                ),
              );
            }
            return handler.next(options);
          },
        ),
      );

      final container = ProviderContainer(
        overrides: [
          dioClientProvider.overrideWithValue(dio),
        ],
      );
      addTearDown(container.dispose);

      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: const MaterialApp(home: WalletScreen()),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('₹500.00'), findsOneWidget);
      expect(find.text('Add Money'), findsOneWidget);

      await tester.tap(find.text('Add Money'));
      await tester.pumpAndSettle();

      expect(find.text('Add Money to Wallet'), findsOneWidget);
      expect(find.text('Add ₹1000 via UPI'), findsOneWidget);

      await tester.tap(find.text('Add ₹1000 via UPI'));
      await tester.pumpAndSettle();

      // Balance must remain ₹500.00 and server message is displayed honestly
      expect(container.read(walletProvider).balance, 500.0);
      expect(find.text('₹500.00'), findsOneWidget);
      expect(
        find.text(
          'Direct wallet top-up is disabled until verified payment gateway checkout is active.',
        ),
        findsOneWidget,
      );
      expect(
        find.text('₹1000 added to BYS Wallet successfully!'),
        findsNothing,
      );
    },
  );
}
