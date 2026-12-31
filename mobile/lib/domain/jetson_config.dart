/// Jetson 端连接配置。
///
/// 所有字段都来自用户在界面上的输入并仅保存在本机，严禁在代码中硬编码生产地址或密钥。
class JetsonConfig {
  const JetsonConfig({
    required this.host,
    required this.port,
    this.streamPath = '',
    this.authToken,
    this.useTls = false,
  });

  /// Jetson 主机地址（IP 或主机名）。
  final String host;

  /// 服务端口（1-65535）。
  final int port;

  /// 摄像头视频流路径占位，可为空（留空表示未配置路径），待与 Jetson 端协议确认。
  final String streamPath;

  /// 接口/视频流鉴权令牌占位，可为空，仅保存在本机（不写入普通配置文件）。
  final String? authToken;

  /// 预留 HTTPS/TLS 开关；默认 false（明文 HTTP），待与 Jetson 端确认后启用。
  final bool useTls;

  bool get hasAuthToken => (authToken ?? '').trim().isNotEmpty;

  String get scheme => useTls ? 'https' : 'http';

  String get displayAddress => '$host:$port';

  /// 基础地址（供后续真实接口拼接使用），协议由 [useTls] 决定。
  String get baseUrl => '$scheme://$host:$port';

  /// 视频流地址占位，由配置拼接而来，不含鉴权参数；路径留空时仅返回基础地址。
  Uri get streamEndpoint {
    final path = streamPath.trim();
    return Uri(
      scheme: scheme,
      host: host,
      port: port,
      path: path.isEmpty ? null : path,
    );
  }

  JetsonConfig copyWith({
    String? host,
    int? port,
    String? streamPath,
    String? authToken,
    bool clearAuthToken = false,
    bool? useTls,
  }) {
    return JetsonConfig(
      host: host ?? this.host,
      port: port ?? this.port,
      streamPath: streamPath ?? this.streamPath,
      authToken: clearAuthToken ? null : (authToken ?? this.authToken),
      useTls: useTls ?? this.useTls,
    );
  }

  /// 序列化配置。
  ///
  /// 默认**不包含** `authToken`（令牌仅存平台安全存储，不得写入普通 JSON）；
  /// 仅在确需完整往返（如内存测试）时显式传入 `includeAuthToken: true`。
  Map<String, dynamic> toJson({bool includeAuthToken = false}) {
    return <String, dynamic>{
      'host': host,
      'port': port,
      'streamPath': streamPath,
      'useTls': useTls,
      if (includeAuthToken && authToken != null && authToken!.isNotEmpty)
        'authToken': authToken,
    };
  }

  /// 从本地存储的 JSON 反序列化；字段缺失或类型不正确时返回 null。
  static JetsonConfig? fromJson(Map<String, dynamic> json) {
    final host = json['host'];
    final port = json['port'];
    if (host is! String || host.trim().isEmpty || port is! int) return null;
    if (port < 1 || port > 65535) return null;
    final rawPath = json['streamPath'];
    final rawToken = json['authToken'];
    final rawTls = json['useTls'];
    return JetsonConfig(
      host: host.trim(),
      port: port,
      streamPath: rawPath is String ? rawPath.trim() : '',
      authToken: rawToken is String && rawToken.trim().isNotEmpty
          ? rawToken.trim()
          : null,
      useTls: rawTls is bool && rawTls,
    );
  }

  @override
  bool operator ==(Object other) {
    if (identical(this, other)) return true;
    return other is JetsonConfig &&
        other.host == host &&
        other.port == port &&
        other.streamPath == streamPath &&
        other.authToken == authToken &&
        other.useTls == useTls;
  }

  @override
  int get hashCode => Object.hash(host, port, streamPath, authToken, useTls);

  @override
  String toString() {
    return 'JetsonConfig(host: $host, port: $port, streamPath: $streamPath, '
        'useTls: $useTls, hasAuthToken: $hasAuthToken)';
  }
}
