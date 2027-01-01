import 'update_exceptions.dart';

/// 更新源与下载链接的协议策略：只允许 https。
///
/// [allowInsecureLoopback] 仅用于本地自动化测试（127.0.0.1 / localhost / ::1 的
/// http 假更新源），生产代码始终使用默认的严格策略。
class UpdateUrlPolicy {
  const UpdateUrlPolicy({this.allowInsecureLoopback = false});

  final bool allowInsecureLoopback;

  static const UpdateUrlPolicy strict = UpdateUrlPolicy();

  static bool isLoopbackHost(String host) {
    final normalized = host.toLowerCase();
    return normalized == '127.0.0.1' ||
        normalized == 'localhost' ||
        normalized == '::1' ||
        normalized == '[::1]';
  }

  /// 校验链接，通过时返回解析后的 [Uri]，否则抛出 [UpdateFormatException]。
  Uri validate(String raw, {required String field}) {
    final trimmed = raw.trim();
    if (trimmed.isEmpty) {
      throw UpdateFormatException('$field 不能为空');
    }
    final uri = Uri.tryParse(trimmed);
    if (uri == null || !uri.hasScheme || uri.host.isEmpty) {
      throw UpdateFormatException('$field 不是有效的 URL');
    }
    if (uri.scheme == 'https') return uri;
    if (allowInsecureLoopback &&
        uri.scheme == 'http' &&
        isLoopbackHost(uri.host)) {
      return uri;
    }
    throw UpdateFormatException('$field 必须为 https 链接');
  }

  bool isValid(String raw, {required String field}) {
    try {
      validate(raw, field: field);
      return true;
    } on UpdateFormatException {
      return false;
    }
  }
}
