import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/update/apk_downloader.dart';
import 'package:xiaoyao_mobile/update/app_update_controller.dart';
import 'package:xiaoyao_mobile/update/update_exceptions.dart';
import 'package:xiaoyao_mobile/update/update_http_client.dart';
import 'package:xiaoyao_mobile/update/update_manifest.dart';
import 'package:xiaoyao_mobile/update/update_platform.dart';
import 'package:xiaoyao_mobile/update/update_settings.dart';
import 'package:xiaoyao_mobile/update/update_url_policy.dart';

/// 不支持应用内更新的平台（模拟 iOS/桌面/测试默认装配）。
class UnsupportedUpdatePlatform implements AppUpdatePlatform {
  const UnsupportedUpdatePlatform();

  @override
  bool get isSupported => false;

  @override
  Future<AppVersionInfo> getAppVersion() async =>
      const AppVersionInfo(versionName: '1.0.0', versionCode: 1);

  @override
  Future<bool> isOnWifi() async => false;

  @override
  Future<bool> canRequestPackageInstalls() async => false;

  @override
  Future<bool> openInstallPermissionSettings() async => false;

  @override
  Future<bool> launchInstaller(ApkInstallSpec spec) async => false;
}

/// 可编程的 Android 平台假实现：记录安装 Intent 参数、权限与网络状态。
class FakeAppUpdatePlatform implements AppUpdatePlatform {
  FakeAppUpdatePlatform({
    this.supported = true,
    this.versionName = '1.0.0',
    this.versionCode = 1,
    this.onWifi = true,
    this.canInstall = true,
    this.permissionSettingsOpenedResult = true,
    this.launchResult = true,
  });

  bool supported;

  String versionName;
  int versionCode;
  bool onWifi;
  bool canInstall;
  bool permissionSettingsOpenedResult;
  bool launchResult;

  bool versionReadFails = false;
  int permissionSettingsOpenCount = 0;
  int launchAttempts = 0;
  final List<ApkInstallSpec> launchedSpecs = <ApkInstallSpec>[];

  @override
  bool get isSupported => supported;

  @override
  Future<AppVersionInfo> getAppVersion() async {
    if (versionReadFails) {
      throw const UpdatePlatformException('无法读取当前应用版本');
    }
    return AppVersionInfo(versionName: versionName, versionCode: versionCode);
  }

  @override
  Future<bool> isOnWifi() async => onWifi;

  @override
  Future<bool> canRequestPackageInstalls() async => canInstall;

  @override
  Future<bool> openInstallPermissionSettings() async {
    permissionSettingsOpenCount++;
    return permissionSettingsOpenedResult;
  }

  @override
  Future<bool> launchInstaller(ApkInstallSpec spec) async {
    launchAttempts++;
    if (!launchResult) return false;
    launchedSpecs.add(spec);
    return true;
  }
}

/// 可编程的清单拉取假实现（控制器/UI 测试使用；HTTP 细节由本地 HttpServer 测试覆盖）。
class FakeManifestFetcher implements UpdateManifestFetcher {
  FakeManifestFetcher({this.manifest, this.error});

  UpdateManifest? manifest;
  Object? error;
  final List<String> requestedUrls = <String>[];
  Completer<void>? gate;
  int fetchCount = 0;

  @override
  Future<UpdateManifest> fetchManifest(String manifestUrl) async {
    fetchCount++;
    requestedUrls.add(manifestUrl);
    final pending = gate;
    if (pending != null) await pending.future;
    final failure = error;
    if (failure != null) throw failure;
    final result = manifest;
    if (result == null) {
      throw const UpdateNetworkException('无法连接更新服务器');
    }
    return result;
  }
}

enum FakeDownloadBehavior { success, checksumMismatch, networkError, hang }

/// 可编程的下载假实现：按块回报进度、支持取消与失败重试，并真实落盘文件。
class FakeApkDownloader implements UpdateApkDownloader {
  FakeApkDownloader({
    this.behavior = FakeDownloadBehavior.success,
    this.chunks = 4,
    this.chunkDelay = Duration.zero,
    this.persistFiles = true,
  });

  FakeDownloadBehavior behavior;
  int chunks;
  Duration chunkDelay;

  /// widget 测试中设为 false：不进行真实文件 IO，只模拟进度/取消/失败。
  bool persistFiles;
  final List<String> fileNames = <String>[];
  final List<UpdateManifest> manifests = <UpdateManifest>[];
  final List<String> receivedProgress = <String>[];
  int downloadCount = 0;

  @override
  Future<File> downloadAndVerify({
    required UpdateManifest manifest,
    required Directory directory,
    required String fileName,
    required void Function(int received, int total) onProgress,
    required UpdateCancelToken cancelToken,
    void Function()? onVerifying,
  }) async {
    downloadCount++;
    fileNames.add(fileName);
    manifests.add(manifest);
    final separator = Platform.pathSeparator;
    final finalFile = File('${directory.path}$separator$fileName');
    final partFile = File('${finalFile.path}.part');
    if (!persistFiles) {
      return _simulateWithoutIo(
        manifest: manifest,
        fileName: fileName,
        finalFile: finalFile,
        onProgress: onProgress,
        cancelToken: cancelToken,
        onVerifying: onVerifying,
      );
    }
    await directory.create(recursive: true);
    final sink = partFile.openWrite();
    final total = manifest.size > 0 ? manifest.size : chunks;
    final chunkSize = (total / chunks).ceil();
    var received = 0;
    try {
      for (var i = 0; i < chunks; i++) {
        if (cancelToken.isCancelled) {
          throw const UpdateCancelledException();
        }
        if (chunkDelay > Duration.zero) {
          await Future<void>.delayed(chunkDelay);
        }
        if (cancelToken.isCancelled) {
          throw const UpdateCancelledException();
        }
        final bytes = List<int>.filled(chunkSize, 0x41);
        received += bytes.length;
        sink.add(bytes);
        onProgress(received, total);
        receivedProgress.add('$received/$total');
      }
      if (behavior == FakeDownloadBehavior.hang) {
        await Future<void>.delayed(const Duration(minutes: 1));
      }
      await sink.close();
      onVerifying?.call();
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      switch (behavior) {
        case FakeDownloadBehavior.success:
          await partFile.rename(finalFile.path);
          return finalFile;
        case FakeDownloadBehavior.checksumMismatch:
          throw const UpdateChecksumException();
        case FakeDownloadBehavior.networkError:
          throw const UpdateDownloadException('下载失败：网络连接中断');
        case FakeDownloadBehavior.hang:
          throw const UpdateDownloadException('下载失败，请重试');
      }
    } catch (_) {
      try {
        await sink.close();
      } catch (_) {}
      try {
        if (await partFile.exists()) {
          await partFile.delete();
        }
      } catch (_) {}
      rethrow;
    }
  }
}

extension on FakeApkDownloader {
  Future<File> _simulateWithoutIo({
    required UpdateManifest manifest,
    required String fileName,
    required File finalFile,
    required void Function(int received, int total) onProgress,
    required UpdateCancelToken cancelToken,
    void Function()? onVerifying,
  }) async {
    final total = manifest.size > 0 ? manifest.size : chunks;
    final chunkSize = (total / chunks).ceil();
    var received = 0;
    for (var i = 0; i < chunks; i++) {
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      if (chunkDelay > Duration.zero) {
        await Future<void>.delayed(chunkDelay);
      }
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      received += chunkSize;
      onProgress(received, total);
      receivedProgressFor(fileName, received, total);
    }
    if (behavior == FakeDownloadBehavior.hang) {
      await Future<void>.delayed(const Duration(minutes: 1));
    }
    onVerifying?.call();
    if (cancelToken.isCancelled) {
      throw const UpdateCancelledException();
    }
    switch (behavior) {
      case FakeDownloadBehavior.success:
        return finalFile;
      case FakeDownloadBehavior.checksumMismatch:
        throw const UpdateChecksumException();
      case FakeDownloadBehavior.networkError:
        throw const UpdateDownloadException('下载失败：网络连接中断');
      case FakeDownloadBehavior.hang:
        throw const UpdateDownloadException('下载失败，请重试');
    }
  }

  void receivedProgressFor(String fileName, int received, int total) {
    receivedProgress.add('$received/$total');
  }
}

/// 生成测试用合法清单对象。
UpdateManifest sampleManifest({
  String versionName = '1.0.1',
  int versionCode = 2,
  String apkUrl = 'https://example.com/xiaoyao-mobile-v1.0.1.apk',
  String? sha256,
  int size = 1024,
  String releaseNotes = '修复若干问题，优化连接稳定性。',
  String publishedAt = '2027-01-02T00:00:00Z',
}) {
  return UpdateManifest(
    versionName: versionName,
    versionCode: versionCode,
    apkUrl: apkUrl,
    sha256: sha256 ?? List<String>.filled(64, 'a').join(),
    size: size,
    releaseNotes: releaseNotes,
    publishedAt: publishedAt,
  );
}

/// 返回稳定的惰性临时目录提供器（首次调用创建目录并注册 teardown 清理）。
Future<Directory> Function() lazyTempBaseDirectory() {
  Future<Directory>? cached;
  return () => cached ??= Directory.systemTemp
      .createTemp('xiaoyao_update_base_')
      .then((directory) {
        addTearDown(() async {
          try {
            if (await directory.exists()) {
              await directory.delete(recursive: true);
            }
          } catch (_) {}
        });
        return directory;
      });
}

/// 创建真实临时目录用于下载，测试结束自动清理。
Future<Directory> createTempUpdateDir() async {
  final directory = await Directory.systemTemp.createTemp(
    'xiaoyao_update_test_',
  );
  addTearDown(() async {
    try {
      if (await directory.exists()) {
        await directory.delete(recursive: true);
      }
    } catch (_) {}
  });
  return directory;
}

/// 组装使用假平台/假下载器的控制器，便于单元与 widget 测试。
AppUpdateController buildUpdateController({
  AppUpdatePlatform? platform,
  UpdateSettingsStore? settingsStore,
  UpdateManifestFetcher? fetcher,
  UpdateApkDownloader? downloader,
  Future<Directory> Function()? baseDirectoryProvider,
  UpdateClock? clock,
  bool cleanupOnInitialize = true,
}) {
  return AppUpdateController(
    platform: platform ?? FakeAppUpdatePlatform(),
    settingsStore: settingsStore ?? InMemoryUpdateSettingsStore(),
    httpClient: fetcher ?? FakeManifestFetcher(),
    downloader: downloader ?? FakeApkDownloader(),
    baseDirectoryProvider: baseDirectoryProvider ?? lazyTempBaseDirectory(),
    clock: clock,
    cleanupOnInitialize: cleanupOnInitialize,
  );
}

/// 真实 HttpClient 工厂：绕过 flutter_test 默认把网络请求拦截为 400 的 HttpOverrides。
HttpClient createRealHttpClient() {
  return HttpOverrides.runZoned(
    () => HttpClient(),
    createHttpClient: (context) =>
        _RealHttpOverrides().createHttpClient(context),
  );
}

class _RealHttpOverrides extends HttpOverrides {}

/// 本地假更新源（127.0.0.1 随机端口），用于真实 HTTP 集成测试。
class FakeUpdateServer {
  FakeUpdateServer._(this._server);

  final HttpServer _server;

  int get port => _server.port;
  String get baseUrl => 'http://127.0.0.1:$port';
  String get manifestUrl => '$baseUrl/latest.json';
  String get apkUrl => '$baseUrl/xiaoyao-mobile-v1.0.1.apk';

  String manifestBody = '';
  int manifestStatus = 200;
  int? manifestRedirectStatus;
  String? manifestRedirectLocation;
  bool delayManifestResponse = false;
  Completer<void>? manifestGate;

  List<int> apkBytes = <int>[];
  int? apkRedirectStatus;
  String? apkRedirectLocation;
  int apkStatus = 200;
  int? apkContentLengthOverride;
  Duration apkChunkDelay = Duration.zero;
  int apkChunkSize = 4096;

  /// 发送到该字节数后挂起（不继续发送/不关闭响应），用于测试下载读取空闲超时。
  int? apkHangAfterBytes;
  Completer<void>? apkHangGate;

  int manifestRequestCount = 0;
  int apkRequestCount = 0;
  final List<String> requestedPaths = <String>[];

  static Future<FakeUpdateServer> start() async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final fake = FakeUpdateServer._(server);
    server.listen(fake._handle);
    addTearDown(fake.close);
    return fake;
  }

  Future<void> _handle(HttpRequest request) async {
    requestedPaths.add(request.uri.path);
    try {
      if (request.uri.path == '/latest.json' ||
          request.uri.path == '/redirected.json') {
        manifestRequestCount++;
        if (delayManifestResponse) {
          final gate = manifestGate;
          if (gate != null) await gate.future;
        }
        if (request.uri.path == '/latest.json' &&
            manifestRedirectStatus != null) {
          request.response.statusCode = manifestRedirectStatus!;
          request.response.headers.set(
            HttpHeaders.locationHeader,
            manifestRedirectLocation ?? '',
          );
          await request.response.close();
          return;
        }
        request.response.statusCode = manifestStatus;
        request.response.headers.set(
          HttpHeaders.contentTypeHeader,
          'application/json; charset=utf-8',
        );
        request.response.write(manifestBody);
        await request.response.close();
        return;
      }
      if (request.uri.path == '/xiaoyao-mobile-v1.0.1.apk' ||
          request.uri.path == '/redirected.apk') {
        apkRequestCount++;
        if (request.uri.path == '/xiaoyao-mobile-v1.0.1.apk' &&
            apkRedirectStatus != null) {
          request.response.statusCode = apkRedirectStatus!;
          request.response.headers.set(
            HttpHeaders.locationHeader,
            apkRedirectLocation ?? '',
          );
          await request.response.close();
          return;
        }
        request.response.statusCode = apkStatus;
        request.response.headers.set(
          HttpHeaders.contentTypeHeader,
          'application/vnd.android.package-archive',
        );
        if (apkStatus != 200) {
          await request.response.close();
          return;
        }
        request.response.contentLength =
            apkContentLengthOverride ?? apkBytes.length;
        var offset = 0;
        while (offset < apkBytes.length) {
          final end = (offset + apkChunkSize).clamp(0, apkBytes.length);
          request.response.add(apkBytes.sublist(offset, end));
          offset = end;
          await request.response.flush();
          if (apkChunkDelay > Duration.zero) {
            await Future<void>.delayed(apkChunkDelay);
          }
          final hangAfter = apkHangAfterBytes;
          if (hangAfter != null && offset >= hangAfter) {
            final gate = apkHangGate;
            if (gate != null) await gate.future;
            return;
          }
        }
        await request.response.close();
        return;
      }
      request.response.statusCode = 404;
      await request.response.close();
    } catch (_) {
      // 客户端取消/中止连接时写响应可能失败，忽略。
    }
  }

  Future<void> close() async {
    try {
      await _server.close(force: true);
    } catch (_) {}
  }
}

/// 生成一份与 apkBytes 匹配的 latest.json 内容（sha256/size 自动计算）。
String buildManifestJson({
  required List<int> apkBytes,
  required String apkUrl,
  String versionName = '1.0.1',
  int versionCode = 2,
  String releaseNotes = '修复若干问题，优化连接稳定性。',
  String? sha256Override,
  int? sizeOverride,
}) {
  final digest = sha256.convert(apkBytes).toString();
  return jsonEncode(<String, Object?>{
    'versionName': versionName,
    'versionCode': versionCode,
    'apkUrl': apkUrl,
    'sha256': sha256Override ?? digest,
    'size': sizeOverride ?? apkBytes.length,
    'releaseNotes': releaseNotes,
    'publishedAt': '2027-01-02T00:00:00Z',
  });
}

/// 测试用宽松策略：只对 127.0.0.1 本地假更新源放行 http。
const UpdateUrlPolicy testLoopbackPolicy = UpdateUrlPolicy(
  allowInsecureLoopback: true,
);
