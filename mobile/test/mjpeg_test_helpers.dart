import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/services/http_remote_control_service.dart';

/// 测试用最小合法 JPEG（8x8 纯色，完整 SOI `FF D8` … EOI `FF D9`）。
final Uint8List testJpegRed = base64Decode(
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDFoooryz7w/9k=',
);

final Uint8List testJpegGreen = base64Decode(
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwC3RRRXy58af//Z',
);

final Uint8List testJpegBlue = base64Decode(
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDjaKKK+8OU/9k=',
);

/// 按契约 v1.2 构造一帧 multipart part（含前后 CRLF 分隔）。
Uint8List buildMjpegPart(Uint8List jpeg, {String boundary = 'frame'}) {
  final header =
      '--$boundary\r\n'
      'Content-Type: image/jpeg\r\n'
      'Content-Length: ${jpeg.length}\r\n'
      '\r\n';
  return (BytesBuilder(copy: false)
        ..add(utf8.encode(header))
        ..add(jpeg)
        ..add(utf8.encode('\r\n')))
      .takeBytes();
}

/// 发送 200 MJPEG 响应头（含 boundary=frame）。
void setMjpegHeaders(HttpResponse response, {String boundary = 'frame'}) {
  response.statusCode = 200;
  response.headers.set(
    HttpHeaders.contentTypeHeader,
    'multipart/x-mixed-replace; boundary=$boundary',
  );
  response.headers.set(HttpHeaders.cacheControlHeader, 'no-store');
  response.headers.set(HttpHeaders.connectionHeader, 'close');
  response.bufferOutput = false;
}

void sendJsonError(
  HttpResponse response,
  int statusCode,
  String code,
  String message,
) {
  response.statusCode = statusCode;
  response.headers.contentType = ContentType(
    'application',
    'json',
    charset: 'utf-8',
  );
  response.headers.set(HttpHeaders.cacheControlHeader, 'no-store');
  response.write(
    jsonEncode(<String, Object?>{
      'success': false,
      'message': message,
      'error': <String, Object?>{'code': code, 'message': message},
    }),
  );
}

class RecordedCameraRequest {
  RecordedCameraRequest({
    required this.method,
    required this.uri,
    required this.headers,
  });

  final String method;
  final Uri uri;
  final Map<String, String> headers;

  String? header(String name) => headers[name.toLowerCase()];
}

/// 本地假 Jetson 摄像头服务（127.0.0.1 随机端口）。
class FakeCameraServer {
  FakeCameraServer._(this._server);

  final HttpServer _server;
  final List<RecordedCameraRequest> requests = [];
  final Completer<void> _clientGone = Completer<void>();
  bool _closed = false;

  int get port => _server.port;

  Uri get baseUri => Uri.parse('http://127.0.0.1:$port');

  int get requestCount => requests.length;

  bool get clientDisconnected => _clientGone.isCompleted;

  Future<void> get clientGone => _clientGone.future;

  void _notifyClientGone() {
    if (!_clientGone.isCompleted) _clientGone.complete();
  }

  /// 向连接写一段字节；客户端已断开时返回 false 并完成 [clientGone]。
  Future<bool> write(HttpResponse response, List<int> bytes) async {
    try {
      response.add(bytes);
      await response.flush();
      return true;
    } catch (_) {
      _notifyClientGone();
      return false;
    }
  }

  static Future<FakeCameraServer> start(
    Future<void> Function(HttpRequest request, FakeCameraServer server) handler,
  ) async {
    final httpServer = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final server = FakeCameraServer._(httpServer);
    httpServer.listen((request) async {
      final headers = <String, String>{};
      request.headers.forEach((name, values) {
        headers[name.toLowerCase()] = values.join(',');
      });
      server.requests.add(
        RecordedCameraRequest(
          method: request.method,
          uri: request.uri,
          headers: headers,
        ),
      );
      try {
        await handler(request, server);
      } catch (_) {
        server._notifyClientGone();
      }
      try {
        await request.response.close();
      } catch (_) {
        server._notifyClientGone();
      }
    });
    return server;
  }

  Future<void> close() async {
    if (_closed) return;
    _closed = true;
    _notifyClientGone();
    await _server.close(force: true);
  }
}

Future<void> waitUntil(
  bool Function() condition, {
  Duration timeout = const Duration(seconds: 3),
  String reason = 'condition not met in time',
}) async {
  final deadline = DateTime.now().add(timeout);
  while (!condition()) {
    if (DateTime.now().isAfter(deadline)) {
      throw TimeoutException(reason);
    }
    await Future<void>.delayed(const Duration(milliseconds: 10));
  }
}

/// 原生 TCP 假 MJPEG 服务：按契约输出 HTTP/1.0 + `Connection: close` 流式响应，
/// 并通过 socket 读方向 EOF 精确检测客户端断开（Dart HttpServer 写缓冲不报错）。
class RawCameraConnection {
  RawCameraConnection._(this._socket, this._server);

  final Socket _socket;
  final RawCameraServer _server;
  bool _closed = false;

  bool get closed => _closed;

  /// 写入原始字节；客户端已断开时返回 false 并标记关闭。
  Future<bool> sendRaw(List<int> bytes) async {
    if (_closed) return false;
    try {
      _socket.add(bytes);
      await _socket.flush();
      return true;
    } catch (_) {
      _markClosed();
      return false;
    }
  }

  /// 发送 200 MJPEG 响应头（HTTP/1.0，无 Content-Length/chunked，连接关闭结束）。
  Future<bool> sendHeaders({String boundary = 'frame'}) {
    return sendRaw(
      latin1.encode(
        'HTTP/1.0 200 OK\r\n'
        'Content-Type: multipart/x-mixed-replace; boundary=$boundary\r\n'
        'Cache-Control: no-store\r\n'
        'Connection: close\r\n'
        '\r\n',
      ),
    );
  }

  void _markClosed() {
    if (_closed) return;
    _closed = true;
    _server._notifyClientGone();
  }
}

class RawCameraServer {
  RawCameraServer._(this._server);

  final ServerSocket _server;
  final List<RecordedCameraRequest> requests = [];
  final List<Socket> _sockets = [];
  final Completer<void> _clientGone = Completer<void>();
  bool _closed = false;

  int get port => _server.port;

  Uri get baseUri => Uri.parse('http://127.0.0.1:$port');

  int get requestCount => requests.length;

  bool get clientDisconnected => _clientGone.isCompleted;

  Future<void> get clientGone => _clientGone.future;

  void _notifyClientGone() {
    if (!_clientGone.isCompleted) _clientGone.complete();
  }

  static Future<RawCameraServer> start(
    Future<void> Function(
      RecordedCameraRequest request,
      RawCameraConnection connection,
    )
    handler,
  ) async {
    final serverSocket = await ServerSocket.bind(
      InternetAddress.loopbackIPv4,
      0,
    );
    final server = RawCameraServer._(serverSocket);
    serverSocket.listen((socket) {
      server._sockets.add(socket);
      final connection = RawCameraConnection._(socket, server);
      final buffer = <int>[];
      var handled = false;
      socket.listen(
        (data) {
          if (handled) return;
          buffer.addAll(data);
          final text = latin1.decode(buffer, allowInvalid: true);
          final end = text.indexOf('\r\n\r\n');
          if (end < 0) return;
          handled = true;
          final lines = text.substring(0, end).split('\r\n');
          final parts = lines.first.split(' ');
          final uri = Uri.parse(parts.length > 1 ? parts[1] : '/');
          final headers = <String, String>{};
          for (final line in lines.skip(1)) {
            final colon = line.indexOf(':');
            if (colon <= 0) continue;
            headers[line.substring(0, colon).trim().toLowerCase()] = line
                .substring(colon + 1)
                .trim();
          }
          final recorded = RecordedCameraRequest(
            method: parts.isNotEmpty ? parts.first : '',
            uri: uri,
            headers: headers,
          );
          server.requests.add(recorded);
          unawaited(() async {
            try {
              await handler(recorded, connection);
            } catch (_) {
              connection._markClosed();
            }
            try {
              await socket.close();
            } catch (_) {
              connection._markClosed();
            }
          }());
        },
        onDone: connection._markClosed,
        onError: (Object _) => connection._markClosed(),
      );
    });
    return server;
  }

  Future<void> close() async {
    if (_closed) return;
    _closed = true;
    for (final socket in List<Socket>.of(_sockets)) {
      try {
        socket.destroy();
      } catch (_) {
        // 已关闭。
      }
    }
    _notifyClientGone();
    await _server.close();
  }
}

/// 给 [HttpRemoteControlService] 构造指向本地假服务的实例（测试用）。
HttpRemoteControlService buildCameraTestService({
  required int port,
  String? token = 'test-token',
  String streamPath = '',
  Duration cameraTimeout = const Duration(seconds: 1),
  Duration pollInterval = const Duration(hours: 1),
}) {
  return HttpRemoteControlService(
    config: JetsonConfig(
      host: '127.0.0.1',
      port: port,
      streamPath: streamPath,
      authToken: token,
    ),
    cameraTimeout: cameraTimeout,
    pollInterval: pollInterval,
  );
}
