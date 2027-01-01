import 'dart:io';

import 'package:flutter/services.dart';

import 'update_exceptions.dart';

/// Android 工程约定的 applicationId（与 android/app/build.gradle.kts 一致）。
const String androidApplicationId = 'com.xiaoyao.xiaoyao_mobile';

/// 与 AndroidManifest 中 FileProvider 的 `android:authorities` 保持一致。
const String androidFileProviderAuthority =
    '$androidApplicationId.fileprovider';

/// 系统安装器要求的 APK MIME 类型。
const String apkMimeType = 'application/vnd.android.package-archive';

const String installFlagGrantReadUriPermission =
    'FLAG_GRANT_READ_URI_PERMISSION';
const String installFlagActivityNewTask = 'FLAG_ACTIVITY_NEW_TASK';
const List<String> androidInstallIntentFlags = <String>[
  installFlagGrantReadUriPermission,
  installFlagActivityNewTask,
];

/// 缓存目录下专用于存放更新 APK 的子目录名（与 res/xml/file_paths.xml 一致）。
const String apkDownloadDirectoryName = 'update_apks';

const String _updateChannelName = 'com.xiaoyao.xiaoyao_mobile/app_update';

/// 当前安装包版本信息。
class AppVersionInfo {
  const AppVersionInfo({required this.versionName, required this.versionCode});

  final String versionName;
  final int versionCode;

  @override
  String toString() => 'AppVersionInfo($versionName+$versionCode)';
}

/// 拉起系统安装器所需参数（由 Dart 侧构造，便于单元测试断言）。
class ApkInstallSpec {
  const ApkInstallSpec({
    required this.apkPath,
    required this.uri,
    required this.authority,
    required this.mimeType,
    required this.flags,
  });

  final String apkPath;
  final String uri;
  final String authority;
  final String mimeType;
  final List<String> flags;

  @override
  String toString() => 'ApkInstallSpec($uri, $mimeType, $flags)';
}

/// 根据本地 APK 路径生成 FileProvider content uri。
///
/// 与 `res/xml/file_paths.xml` 中 `<cache-path name="update_apks" path="update_apks/"/>`
/// 及 [apkDownloadDirectoryName] 对应：`content://<authority>/update_apks/<filename>`。
String buildApkInstallUri(String apkPath) {
  final normalized = apkPath.replaceAll('\\', '/');
  final slashIndex = normalized.lastIndexOf('/');
  final fileName = slashIndex >= 0
      ? normalized.substring(slashIndex + 1)
      : normalized;
  if (fileName.isEmpty || fileName == '.' || fileName == '..') {
    throw const UpdatePlatformException('安装包文件名无效');
  }
  return 'content://$androidFileProviderAuthority/$apkDownloadDirectoryName/$fileName';
}

/// 构造安装 Intent 参数：FileProvider uri + APK MIME 类型 + 读权限/新任务 flags。
ApkInstallSpec buildApkInstallSpec(String apkPath) {
  return ApkInstallSpec(
    apkPath: apkPath,
    uri: buildApkInstallUri(apkPath),
    authority: androidFileProviderAuthority,
    mimeType: apkMimeType,
    flags: androidInstallIntentFlags,
  );
}

/// 应用更新所需的平台能力抽象，便于测试注入假实现。
abstract class AppUpdatePlatform {
  /// 是否支持应用内更新（仅 Android；iOS/Web/桌面不支持）。
  bool get isSupported;

  Future<AppVersionInfo> getAppVersion();

  Future<bool> isOnWifi();

  Future<bool> canRequestPackageInstalls();

  Future<bool> openInstallPermissionSettings();

  Future<bool> launchInstaller(ApkInstallSpec spec);
}

/// 正式实现：通过 MethodChannel 调用 Android 原生（MainActivity.kt）。
class MethodChannelAppUpdatePlatform implements AppUpdatePlatform {
  MethodChannelAppUpdatePlatform({MethodChannel? channel})
    : _channel = channel ?? const MethodChannel(_updateChannelName);

  final MethodChannel _channel;

  @override
  bool get isSupported => Platform.isAndroid;

  @override
  Future<AppVersionInfo> getAppVersion() async {
    try {
      final map = await _channel.invokeMapMethod<String, dynamic>(
        'getAppVersion',
      );
      final versionName = map?['versionName'];
      final versionCode = map?['versionCode'];
      if (versionName is! String || versionCode is! int || versionCode <= 0) {
        throw const UpdatePlatformException('无法读取当前应用版本');
      }
      return AppVersionInfo(versionName: versionName, versionCode: versionCode);
    } on UpdatePlatformException {
      rethrow;
    } on PlatformException {
      throw const UpdatePlatformException('无法读取当前应用版本');
    } on MissingPluginException {
      throw const UpdatePlatformException('无法读取当前应用版本');
    }
  }

  @override
  Future<bool> isOnWifi() async {
    try {
      return await _channel.invokeMethod<bool>('isOnWifi') ?? false;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }

  @override
  Future<bool> canRequestPackageInstalls() async {
    try {
      return await _channel.invokeMethod<bool>('canRequestPackageInstalls') ??
          false;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }

  @override
  Future<bool> openInstallPermissionSettings() async {
    try {
      return await _channel.invokeMethod<bool>(
            'openInstallPermissionSettings',
          ) ??
          false;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }

  @override
  Future<bool> launchInstaller(ApkInstallSpec spec) async {
    try {
      return await _channel.invokeMethod<bool>('installApk', <String, Object?>{
            'path': spec.apkPath,
            'authority': spec.authority,
            'mimeType': spec.mimeType,
            'flags': spec.flags,
          }) ??
          false;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }
}
