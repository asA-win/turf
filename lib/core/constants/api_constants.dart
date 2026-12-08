class ApiConstants {
  static const String _envApiUrl = String.fromEnvironment('API_URL');
  static const String _envWsUrl = String.fromEnvironment('WS_URL');

  // Single source of truth for REST API base URL
  static String get baseUrl {
    if (_envApiUrl.isNotEmpty) return _envApiUrl;
    return 'https://turf-backend-rltw.onrender.com/api/v1';
  }

  // Single source of truth for WebSocket base URL
  static String get baseWsUrl {
    if (_envWsUrl.isNotEmpty) return _envWsUrl;
    return 'wss://turf-backend-rltw.onrender.com/api/v1/ws';
  }

  static String get loginUrl => '$baseUrl/auth/login';
  static String get registerUrl => '$baseUrl/auth/register';
  static String get turfsUrl => '$baseUrl/turfs';
  static String get bookingsUrl => '$baseUrl/bookings';
  
  // Timeout values (60s to accommodate Render free-tier cold starts)
  static const int connectTimeout = 60000;
  static const int receiveTimeout = 60000;
}
