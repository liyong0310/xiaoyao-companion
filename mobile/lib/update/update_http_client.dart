import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'update_exceptions.dart';
import 'update_manifest.dart';
import 'update_url_policy.dart';

/// 更新清单拉取接口，便于测试注入假实现。
abstract class UpdateManifestFetcher {
  Future<UpdateManifest> fetchManifest(String manifestUrl);
}

/// 拉取并校验更新清单的 HTTP 客户端（`dart:io HttpClient`，不引入 http 包）。
///
/// - 默认超时 8 秒；
/// - 手动跟随重定向（最多 [maxRedirects] 次），每一跳都经 [policy] 校验
///   （仅允许 https，测试环境可显式放开 loopback http）；
/// - 响应体限制 [maxManifestBytes]，防止异常大响应占用内存；
/// - 无论成功失败都会强制关闭 [HttpClient]，避免连接/文件描述符泄漏。
class UpdateHttpClient implements UpdateManifestFetcher {
  UpdateHttpClient({
    this.policy = UpdateUrlPolicy.strict,
    HttpClient Function()? httpClientFactory,
    this.checkTimeout = const Duration(seconds: 8),
    this.maxManifestBytes = 512 * 1024,
    this.maxRedirects = 5,
  }) : _httpClientFactory = httpClientFactory ?? HttpClient.new;

  final UpdateUrlPolicy policy;
  final HttpClient Function() _httpClientFactory;
  final Duration checkTimeout;
  final int maxManifestBytes;
  final int maxRedirects;

  @override
  Future<UpdateManifest> fetchManifest(String manifestUrl) async {
    final initialUri = policy.validate(manifestUrl, field: '更新源地址');
    final client = _httpClientFactory();
    client.connectionTimeout = checkTimeout;
    try {
      return await _fetchManifest(client, initialUri).timeout(checkTimeout);
    } on UpdateException {
      rethrow;
    } on TimeoutException {
      throw const UpdateNetworkException('检查更新超时，请稍后重试');
    } on HandshakeException {
      throw const UpdateNetworkException('安全连接失败（TLS）');
    } on SocketException {
      throw const UpdateNetworkException('无法连接更新服务器');
    } on HttpException {
      throw const UpdateNetworkException('网络请求失败');
    } catch (_) {
      throw const UpdateNetworkException('检查更新失败');
    } finally {
      client.close(force: true);
    }
  }

  Future<UpdateManifest> _fetchManifest(HttpClient client, Uri initial) async {
    var current = initial;
    for (
      var redirectCount = 0;
      redirectCount <= maxRedirects;
      redirectCount++
    ) {
      final request = await client.getUrl(current);
      request.followRedirects = false;
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      request.headers.set(HttpHeaders.cacheControlHeader, 'no-cache');
      final response = await request.close();
      final status = response.statusCode;

      if (_isRedirect(status)) {
        final location = response.headers.value(HttpHeaders.locationHeader);
        await response.drain<void>();
        if (location == null || location.trim().isEmpty) {
          throw const UpdateNetworkException('更新源重定向缺少地址');
        }
        if (redirectCount == maxRedirects) {
          throw const UpdateNetworkException('更新源重定向次数过多');
        }
        final resolved = current.resolve(location.trim());
        current = policy.validate(resolved.toString(), field: '重定向地址');
        continue;
      }

      if (status != HttpStatus.ok) {
        await response.drain<void>();
        throw UpdateNetworkException('更新服务器返回状态码 $status');
      }

      final bytes = await _readLimited(response);
      final String body;
      try {
        body = utf8.decode(bytes);
      } on FormatException {
        throw const UpdateFormatException('更新清单编码错误');
      }
      return UpdateManifest.parse(body, policy: policy);
    }
    throw const UpdateNetworkException('更新源重定向次数过多');
  }

  Future<Uint8List> _readLimited(HttpClientResponse response) async {
    final builder = BytesBuilder(copy: false);
    await for (final chunk in response) {
      if (builder.length + chunk.length > maxManifestBytes) {
        throw const UpdateFormatException('更新清单过大');
      }
      builder.add(chunk);
    }
    return builder.takeBytes();
  }

  static bool _isRedirect(int status) =>
      status == HttpStatus.movedPermanently ||
      status == HttpStatus.found ||
      status == HttpStatus.seeOther ||
      status == HttpStatus.temporaryRedirect ||
      status == HttpStatus.permanentRedirect;
}
