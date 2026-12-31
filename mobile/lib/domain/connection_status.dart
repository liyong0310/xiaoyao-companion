/// 与 Jetson 端的连接状态。
enum ConnectionStatus {
  offline('离线'),
  connecting('连接中'),
  online('在线'),
  unauthorized('令牌错误');

  const ConnectionStatus(this.label);

  final String label;

  bool get isOnline => this == ConnectionStatus.online;
  bool get isConnecting => this == ConnectionStatus.connecting;
  bool get isUnauthorized => this == ConnectionStatus.unauthorized;
}

/// 测试连接结果。
class ConnectionResult {
  const ConnectionResult({required this.success, required this.message});

  final bool success;
  final String message;
}
