import 'dart:convert';

import 'update_exceptions.dart';
import 'update_url_policy.dart';

/// 更新清单（Release 资产 latest.json）的解析结果。
///
/// schema 示例：
/// ```json
/// {
///   "versionName": "1.0.1",
///   "versionCode": 2,
///   "apkUrl": "https://github.com/.../xiaoyao-mobile-v1.0.1.apk",
///   "sha256": "<64 位小写 hex>",
///   "size": 12345678,
///   "releaseNotes": "...",
///   "publishedAt": "2027-01-02T00:00:00Z"
/// }
/// ```
class UpdateManifest {
  const UpdateManifest({
    required this.versionName,
    required this.versionCode,
    required this.apkUrl,
    required this.sha256,
    required this.size,
    this.releaseNotes = '',
    this.publishedAt = '',
  });

  final String versionName;
  final int versionCode;
  final String apkUrl;
  final String sha256;
  final int size;
  final String releaseNotes;
  final String publishedAt;

  static final RegExp _sha256Pattern = RegExp(r'^[0-9a-f]{64}$');

  /// 仅当清单 versionCode 严格大于当前 versionCode 时视为有新版本。
  bool isNewerThan(int currentVersionCode) => versionCode > currentVersionCode;

  /// 解析并校验清单；任何字段不合法都会抛出 [UpdateFormatException]。
  static UpdateManifest parse(
    String jsonBody, {
    UpdateUrlPolicy policy = UpdateUrlPolicy.strict,
  }) {
    final Object? decoded;
    try {
      decoded = jsonDecode(jsonBody);
    } on FormatException {
      throw const UpdateFormatException('更新清单不是有效的 JSON');
    }
    if (decoded is! Map<String, dynamic>) {
      throw const UpdateFormatException('更新清单格式错误：顶层必须为 JSON 对象');
    }

    final versionName = decoded['versionName'];
    if (versionName is! String || versionName.trim().isEmpty) {
      throw const UpdateFormatException('versionName 必须为非空字符串');
    }

    final versionCode = decoded['versionCode'];
    if (versionCode is! int || versionCode <= 0) {
      throw const UpdateFormatException('versionCode 必须为正整数');
    }

    final apkUrl = decoded['apkUrl'];
    if (apkUrl is! String || apkUrl.trim().isEmpty) {
      throw const UpdateFormatException('apkUrl 不能为空');
    }
    policy.validate(apkUrl, field: 'apkUrl');

    final sha256 = decoded['sha256'];
    if (sha256 is! String || !_sha256Pattern.hasMatch(sha256)) {
      throw const UpdateFormatException('sha256 必须为 64 位小写十六进制字符串');
    }

    final rawSize = decoded['size'];
    final int size;
    if (rawSize == null) {
      size = 0;
    } else if (rawSize is int && rawSize >= 0) {
      size = rawSize;
    } else {
      throw const UpdateFormatException('size 必须为非负整数');
    }

    final rawNotes = decoded['releaseNotes'];
    if (rawNotes != null && rawNotes is! String) {
      throw const UpdateFormatException('releaseNotes 必须为字符串');
    }

    final rawPublishedAt = decoded['publishedAt'];
    if (rawPublishedAt != null && rawPublishedAt is! String) {
      throw const UpdateFormatException('publishedAt 必须为字符串');
    }

    return UpdateManifest(
      versionName: versionName.trim(),
      versionCode: versionCode,
      apkUrl: apkUrl.trim(),
      sha256: sha256,
      size: size,
      releaseNotes: (rawNotes as String?) ?? '',
      publishedAt: (rawPublishedAt as String?) ?? '',
    );
  }
}
