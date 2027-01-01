import 'dart:async';
import 'dart:io';

import 'package:crypto/crypto.dart';

import 'update_exceptions.dart';
import 'update_manifest.dart';
import 'update_url_policy.dart';

/// 下载取消令牌：取消后立即强制关闭底层 [HttpClient] 中止连接，
/// 下载器会删除未完成的 `.part` 文件并抛出 [UpdateCancelledException]。
class UpdateCancelToken {
  bool _cancelled = false;
  final List<void Function()> _listeners = <void Function()>[];

  bool get isCancelled => _cancelled;

  void cancel() {
    if (_cancelled) return;
    _cancelled = true;
    final listeners = List<void Function()>.of(_listeners);
    _listeners.clear();
    for (final listener in listeners) {
      try {
        listener();
      } catch (_) {
        // 取消回调中的异常不影响取消语义。
      }
    }
  }

  void addListener(void Function() listener) {
    if (_cancelled) {
      listener();
      return;
    }
    _listeners.add(listener);
  }

  void removeListener(void Function() listener) {
    _listeners.remove(listener);
  }
}

/// 更新 APK 文件名：包含 versionCode、时间戳与进程内序号，保证并发/多次下载不冲突。
String buildUniqueApkFileName({
  required int versionCode,
  required String versionName,
  required int timestampMs,
  required int sequence,
}) {
  final safeName = versionName
      .replaceAll(RegExp(r'[^0-9A-Za-z._-]'), '_')
      .replaceAll(RegExp(r'_+'), '_');
  final namePart = safeName.isEmpty ? 'app' : safeName;
  return 'xiaoyao-mobile-v$versionCode-$namePart-$timestampMs-$sequence.apk';
}

/// 清理更新目录下旧的 APK 与未完成 `.part` 文件。
///
/// [keepPath] 指定的文件会被保留（如当前正在使用/待安装的包）。
Future<int> cleanupOldApks(Directory directory, {String? keepPath}) async {
  if (!await directory.exists()) return 0;
  var removed = 0;
  try {
    await for (final entity in directory.list(followLinks: false)) {
      if (entity is! File) continue;
      final path = entity.path;
      if (!path.endsWith('.apk') && !path.endsWith('.part')) continue;
      if (keepPath != null && path == keepPath) continue;
      try {
        await entity.delete();
        removed++;
      } catch (_) {
        // 单个文件删除失败不影响其余清理。
      }
    }
  } catch (_) {
    // 目录不可读时静默放弃清理。
  }
  return removed;
}

class _DigestCapture implements Sink<Digest> {
  Digest? value;

  @override
  void add(Digest data) {
    value = data;
  }

  @override
  void close() {}
}

/// 更新包下载与校验接口，便于测试注入假实现。
abstract class UpdateApkDownloader {
  Future<File> downloadAndVerify({
    required UpdateManifest manifest,
    required Directory directory,
    required String fileName,
    required void Function(int received, int total) onProgress,
    required UpdateCancelToken cancelToken,
    void Function()? onVerifying,
  });
}

/// 下载更新 APK：流式写入 `.part` 文件并同步计算 SHA-256，校验一致后原子重命名为
/// 最终文件名；任何失败/取消/校验不一致都会删除临时文件，不留下损坏的 APK。
///
/// 已知限制：不支持断点续传，下载失败需用户手动重试。
class ApkDownloader implements UpdateApkDownloader {
  ApkDownloader({
    this.policy = UpdateUrlPolicy.strict,
    HttpClient Function()? httpClientFactory,
    this.connectTimeout = const Duration(seconds: 15),
    this.readTimeout = const Duration(seconds: 30),
    this.maxRedirects = 5,
  }) : _httpClientFactory = httpClientFactory ?? HttpClient.new;

  final UpdateUrlPolicy policy;
  final HttpClient Function() _httpClientFactory;
  final Duration connectTimeout;

  /// 读取空闲超时：等待响应头/重定向响应/响应流下一段数据的最大时间。
  /// 建连成功但传输中途卡死时触发超时并清理 `.part` 临时文件。
  final Duration readTimeout;
  final int maxRedirects;

  @override
  Future<File> downloadAndVerify({
    required UpdateManifest manifest,
    required Directory directory,
    required String fileName,
    required void Function(int received, int total) onProgress,
    required UpdateCancelToken cancelToken,
    void Function()? onVerifying,
  }) async {
    final Uri initialUri;
    try {
      initialUri = policy.validate(manifest.apkUrl, field: 'apkUrl');
    } on UpdateFormatException catch (e) {
      throw UpdateDownloadException(e.message);
    }
    if (fileName.isEmpty ||
        fileName.contains('/') ||
        fileName.contains('\\') ||
        fileName.contains('..')) {
      throw const UpdateDownloadException('下载文件名无效');
    }

    await directory.create(recursive: true);
    final separator = Platform.pathSeparator;
    final finalFile = File('${directory.path}$separator$fileName');
    final partFile = File('${finalFile.path}.part');

    final client = _httpClientFactory();
    client.connectionTimeout = connectTimeout;
    void handleCancel() {
      try {
        client.close(force: true);
      } catch (_) {}
    }

    cancelToken.addListener(handleCancel);
    IOSink? sink;
    var completed = false;
    try {
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }

      final response = await _openWithRedirects(client, initialUri);
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      if (response.statusCode != HttpStatus.ok) {
        await response.drain<void>().timeout(readTimeout);
        throw UpdateDownloadException('下载失败：服务器返回状态码 ${response.statusCode}');
      }

      final contentLength = response.contentLength;
      final reportTotal = contentLength > 0
          ? contentLength
          : (manifest.size > 0 ? manifest.size : 0);
      final digestCapture = _DigestCapture();
      final hasher = sha256.startChunkedConversion(digestCapture);
      sink = partFile.openWrite();
      var received = 0;

      // 响应流空闲超时：服务端发送部分数据后卡住时，Stream.timeout 会抛出
      // TimeoutException，由外层统一转换为 UpdateDownloadException 并清理临时文件。
      await for (final chunk in response.timeout(readTimeout)) {
        if (cancelToken.isCancelled) {
          throw const UpdateCancelledException();
        }
        received += chunk.length;
        hasher.add(chunk);
        sink.add(chunk);
        onProgress(received, reportTotal);
      }

      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      if (contentLength > 0 && received != contentLength) {
        throw const UpdateDownloadException('下载中断，文件不完整');
      }
      if (manifest.size > 0 && received != manifest.size) {
        throw const UpdateDownloadException('下载中断，文件不完整');
      }

      await sink.flush();
      await sink.close();
      sink = null;
      hasher.close();

      onVerifying?.call();
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      final digest = digestCapture.value;
      if (digest == null || digest.toString() != manifest.sha256) {
        throw const UpdateChecksumException();
      }
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      await partFile.rename(finalFile.path);
      completed = true;
      if (reportTotal <= 0) {
        onProgress(received, received);
      }
      return finalFile;
    } on UpdateException {
      rethrow;
    } on TimeoutException {
      throw const UpdateDownloadException('下载超时，请重试');
    } on HandshakeException {
      throw const UpdateDownloadException('下载失败：安全连接失败（TLS）');
    } on SocketException {
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      throw const UpdateDownloadException('下载失败：网络连接中断');
    } on HttpException {
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      throw const UpdateDownloadException('下载失败：网络连接中断');
    } catch (_) {
      if (cancelToken.isCancelled) {
        throw const UpdateCancelledException();
      }
      throw const UpdateDownloadException('下载失败，请重试');
    } finally {
      cancelToken.removeListener(handleCancel);
      if (sink != null) {
        try {
          await sink.close();
        } catch (_) {}
      }
      if (!completed) {
        try {
          if (await partFile.exists()) {
            await partFile.delete();
          }
        } catch (_) {}
      }
      client.close(force: true);
    }
  }

  Future<HttpClientResponse> _openWithRedirects(
    HttpClient client,
    Uri initial,
  ) async {
    var current = initial;
    for (
      var redirectCount = 0;
      redirectCount <= maxRedirects;
      redirectCount++
    ) {
      final request = await client.getUrl(current);
      request.followRedirects = false;
      request.headers.set(
        HttpHeaders.userAgentHeader,
        'xiaoyao-mobile-updater',
      );
      final response = await request.close().timeout(readTimeout);
      final status = response.statusCode;
      if (_isRedirect(status)) {
        final location = response.headers.value(HttpHeaders.locationHeader);
        await response.drain<void>().timeout(readTimeout);
        if (location == null || location.trim().isEmpty) {
          throw const UpdateDownloadException('下载地址重定向缺少地址');
        }
        if (redirectCount == maxRedirects) {
          throw const UpdateDownloadException('下载地址重定向次数过多');
        }
        final resolved = current.resolve(location.trim());
        try {
          current = policy.validate(resolved.toString(), field: '下载重定向地址');
        } on UpdateFormatException catch (e) {
          throw UpdateDownloadException(e.message);
        }
        continue;
      }
      return response;
    }
    throw const UpdateDownloadException('下载地址重定向次数过多');
  }

  static bool _isRedirect(int status) =>
      status == HttpStatus.movedPermanently ||
      status == HttpStatus.found ||
      status == HttpStatus.seeOther ||
      status == HttpStatus.temporaryRedirect ||
      status == HttpStatus.permanentRedirect;
}
