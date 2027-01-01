import 'dart:typed_data';

/// 摄像头页面显示的连接状态。
enum CameraConnectionStatus {
  connecting('连接中'),
  connected('已连接'),
  disconnected('已断开'),
  unavailable('摄像头不可用'),
  busy('摄像头正被占用'),
  unauthorized('令牌错误');

  const CameraConnectionStatus(this.label);

  final String label;
}

/// 摄像头视频流连接信息。
///
/// [endpoint] 与 [authToken] 均从本地配置读取，不包含任何硬编码地址或密钥。
///
/// 二期 MJPEG（契约 v1.2）：真实服务在收到 200 与首帧后返回本对象，并附带
/// [frameStream]——每帧一个完整 JPEG 字节数组（`Uint8List`）的流，页面按最新帧
/// 用 `Image.memory(..., gaplessPlayback: true)` 渲染。流在服务端关闭/网络中断或
/// 调用 `disconnectCamera()` 时结束（`done`），页面据此进入「已断开」。
/// Mock 服务的 [frameStream] 为 null，页面继续显示占位画面。
class CameraStreamInfo {
  const CameraStreamInfo({
    required this.endpoint,
    required this.protocol,
    this.authToken,
    this.frameStream,
  });

  /// 视频流地址（不含鉴权参数）。
  final Uri endpoint;

  /// 协议（MJPEG）。
  final String protocol;

  /// 鉴权令牌，仅用于后续对接，不在界面展示明文。
  final String? authToken;

  /// 真实现场的 JPEG 帧流（每帧为完整 JPEG 字节）；Mock/占位模式为 null。
  final Stream<Uint8List>? frameStream;

  bool get hasAuthToken => (authToken ?? '').trim().isNotEmpty;

  @override
  String toString() {
    return 'CameraStreamInfo(endpoint: $endpoint, protocol: $protocol, '
        'hasAuthToken: $hasAuthToken, live: ${frameStream != null})';
  }
}
