/// 连接配置输入校验。
class ConfigValidator {
  const ConfigValidator._();

  static final RegExp _ipv4Pattern = RegExp(
    r'^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$',
  );
  static final RegExp _numericOrDotPattern = RegExp(r'^[\d.]+$');
  static final RegExp _hostnameLabelPattern = RegExp(
    r'^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$',
  );
  static final RegExp _digitsOnlyPattern = RegExp(r'^\d+$');

  /// 校验 Jetson 地址：支持 IPv4 或主机名，不允许携带协议前缀、端口或路径。
  static String? validateHost(String? value) {
    final host = (value ?? '').trim();
    if (host.isEmpty) return '请输入 Jetson 地址（IP 或主机名）';
    if (host.length > 253) return '地址长度不能超过 253 个字符';
    if (host.contains('://')) return '只需填写主机地址，不要包含 http:// 等协议前缀';
    if (host.contains('/') ||
        host.contains(':') ||
        host.contains('?') ||
        host.contains('#') ||
        host.contains('@') ||
        RegExp(r'\s').hasMatch(host)) {
      return '地址格式不正确，请只填写 IP 或主机名（不含端口与路径）';
    }
    if (_numericOrDotPattern.hasMatch(host)) {
      final match = _ipv4Pattern.firstMatch(host);
      if (match == null) return 'IPv4 地址格式不正确';
      for (var i = 1; i <= 4; i++) {
        final part = match.group(i)!;
        if (part.length > 1 && part.startsWith('0')) {
          return 'IPv4 地址各段不能以 0 开头';
        }
        final number = int.parse(part);
        if (number < 0 || number > 255) return 'IPv4 地址每段需在 0-255 之间';
      }
      return null;
    }
    if (host.startsWith('.') || host.endsWith('.') || host.contains('..')) {
      return '主机名格式不正确';
    }
    for (final label in host.split('.')) {
      if (!_hostnameLabelPattern.hasMatch(label)) {
        return '主机名只能包含字母、数字、连字符和点，且不能以连字符开头或结尾';
      }
    }
    return null;
  }

  /// 校验端口：必须是 1-65535 的整数。
  static String? validatePort(String? value) {
    final raw = (value ?? '').trim();
    if (raw.isEmpty) return '请输入端口';
    if (!_digitsOnlyPattern.hasMatch(raw)) return '端口必须是 1-65535 的整数';
    final port = int.tryParse(raw);
    if (port == null || port < 1 || port > 65535) {
      return '端口必须在 1-65535 之间';
    }
    return null;
  }

  /// 校验视频流路径：可留空；填写时需以 `/` 开头且不含空格、查询串或片段。
  static String? validateStreamPath(String? value) {
    final path = (value ?? '').trim();
    if (path.isEmpty) return null;
    if (!path.startsWith('/')) return '视频流路径需以 / 开头，例如 /stream';
    if (RegExp(r'\s').hasMatch(path) ||
        path.contains('?') ||
        path.contains('#')) {
      return '视频流路径不能包含空格、? 或 #';
    }
    return null;
  }

  /// 校验访问令牌：可留空；填写时不能包含空格且长度不超过 512。
  static String? validateAuthToken(String? value) {
    final token = (value ?? '').trim();
    if (token.isEmpty) return null;
    if (token.length > 512) return '访问令牌过长（最多 512 个字符）';
    if (RegExp(r'\s').hasMatch(token)) return '访问令牌不能包含空白字符';
    return null;
  }
}
