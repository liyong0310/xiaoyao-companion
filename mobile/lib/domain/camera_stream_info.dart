/// 摄像头页面显示的连接状态。
enum CameraConnectionStatus {
  connecting('连接中'),
  connected('已连接'),
  disconnected('已断开'),
  unavailable('摄像头不可用');

  const CameraConnectionStatus(this.label);

  final String label;
}

/// 摄像头视频流连接信息占位。
///
/// [endpoint] 与 [authToken] 均从本地配置读取，不包含任何硬编码地址或密钥。
class CameraStreamInfo {
  const CameraStreamInfo({
    required this.endpoint,
    required this.protocol,
    this.authToken,
  });

  /// 视频流地址（不含鉴权参数）。
  final Uri endpoint;

  /// 协议占位，待与 Jetson 端确认（如 MJPEG / WebRTC / HLS）。
  final String protocol;

  /// 鉴权令牌占位，仅用于后续对接，不在界面展示明文。
  final String? authToken;

  bool get hasAuthToken => (authToken ?? '').trim().isNotEmpty;

  @override
  String toString() {
    return 'CameraStreamInfo(endpoint: $endpoint, protocol: $protocol, '
        'hasAuthToken: $hasAuthToken)';
  }
}
