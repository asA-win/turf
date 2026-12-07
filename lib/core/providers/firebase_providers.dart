import 'package:firebase_auth/firebase_auth.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:google_sign_in/google_sign_in.dart';
import 'package:riverpod_annotation/riverpod_annotation.dart';

part 'firebase_providers.g.dart';

@riverpod
FirebaseAuth firebaseAuth(Ref ref) {
  return FirebaseAuth.instance;
}

@riverpod
GoogleSignIn googleSignIn(Ref ref) {
  // Web Client ID (client_type: 3) from Firebase project turf-d190a / google-services.json.
  // Override at build time via --dart-define=GOOGLE_CLIENT_ID=...
  const webClientId = String.fromEnvironment('GOOGLE_CLIENT_ID',
    defaultValue: '600790618967-ukm8emm23umrb7obp8s0vpo1lp7tn8hb.apps.googleusercontent.com');

  return GoogleSignIn(
    clientId: kIsWeb ? webClientId : null,
  );
}
