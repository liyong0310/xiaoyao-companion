import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/services/http_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';

import 'mjpeg_test_helpers.dart';

HttpRemoteControlService _buildService(
  int port, {
  String? token = 'test-token',
  String streamPath = '',
  Duration cameraTimeout = const Duration(seconds: 3),
}) {
  final service = buildCameraTestService(
    port: port,
    token: token,
    streamPath: streamPath,
    cameraTimeout: cameraTimeout,
  );
  addTearDown(service.dispose);
  return service;
}

void main() {
  group('摄像头 MJPEG 连接（契约 v1.2）', () {
    test('解析多帧（跨 chunk 拆帧），Authorization 头且无查询参数', () async {
      final all = (BytesBuilder(copy: false)
            ..add(buildMjpegPart(testJpegRed))
            ..add(buildMjpegPart(testJpegGreen))
            ..add(buildMjpegPart(testJpegBlue)))
          .takeBytes();
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        // 以 7 字节小块写入，分隔符/头部/帧体均跨 chunk。
        for (var i = 0; i < all.length; i += 7) {
          final end = i + 7 > all.length ? all.length : i + 7;
          if (!await conn.sendRaw(all.sublist(i, end))) return;
          await Future<void>.delayed(const Duration(milliseconds: 1));
        }
        await Future<void>.delayed(const Duration(milliseconds: 200));
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: '  stream-token  ');

      final info = await service.connectCamera();
      expect(info.protocol, 'MJPEG');
      expect(info.endpoint.path, '/api/v1/camera/stream');
      expect(info.hasAuthToken, isTrue);
      final frames = <Uint8List>[];
      final done = Completer<void>();
      final sub = info.frameStream!.listen(
        frames.add,
        onDone: done.complete,
        onError: (Object _) {},
      );
      addTearDown(sub.cancel);

      await waitUntil(
        () => frames.length >= 3,
        timeout: const Duration(seconds: 8),
        reason: '未收到 3 帧',
      );
      expect(frames[0], testJpegRed);
      expect(frames[1], testJpegGreen);
      expect(frames[2], testJpegBlue);

      final recorded = server.requests.single;
      expect(recorded.method, 'GET');
      expect(recorded.uri.path, '/api/v1/camera/stream');
      expect(recorded.uri.query, isEmpty);
      expect(
        recorded.header(HttpHeaders.authorizationHeader),
        'Bearer stream-token',
      );
      expect(recorded.uri.toString(), isNot(contains('stream-token')));
      recorded.headers.forEach((name, value) {
        if (name != HttpHeaders.authorizationHeader) {
          expect(value, isNot(contains('stream-token')));
        }
      });
    });

    test('自定义 streamPath 生效，未配置令牌时不发 Authorization 头', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        await conn.sendRaw(buildMjpegPart(testJpegRed));
        await Future<void>.delayed(const Duration(milliseconds: 100));
      });
      addTearDown(server.close);
      final service = _buildService(
        server.port,
        token: null,
        streamPath: '/custom/stream',
      );
      final info = await service.connectCamera();
      expect(info.endpoint.path, '/custom/stream');
      expect(info.authToken, isNull);
      expect(info.hasAuthToken, isFalse);
      final recorded = server.requests.single;
      expect(recorded.uri.path, '/custom/stream');
      expect(recorded.uri.query, isEmpty);
      expect(recorded.header(HttpHeaders.authorizationHeader), isNull);
      await service.disconnectCamera();
      await server.clientGone.timeout(const Duration(seconds: 2));
    });

    test('503 → 摄像头不可用（展示服务端 message，不泄露令牌/地址）', () async {
      final server = await FakeCameraServer.start((request, s) async {
        sendJsonError(request.response, 503, 'unavailable', '摄像头未接入');
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: 'secret-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unavailable')
              .having((e) => e.message, 'message', '摄像头不可用：摄像头未接入')
              .having((e) => e.message, 'message', isNot(contains('secret-token')))
              .having((e) => e.message, 'message', isNot(contains('127.0.0.1'))),
        ),
      );
    });

    test('503 无 JSON 错误体时回退为「摄像头不可用」', () async {
      final server = await FakeCameraServer.start((request, s) async {
        request.response.statusCode = 503;
        request.response.write('no camera');
      });
      addTearDown(server.close);
      final service = _buildService(server.port);

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unavailable')
              .having((e) => e.message, 'message', '摄像头不可用'),
        ),
      );
    });

    test('409 → busy / 摄像头正被占用', () async {
      var mode = 0;
      final server = await FakeCameraServer.start((request, s) async {
        if (mode == 0) {
          sendJsonError(request.response, 409, 'busy', '摄像头正被占用');
        } else {
          request.response.statusCode = 409;
          request.response.write(
            jsonEncode(<String, Object?>{
              'error': <String, Object?>{'code': 'busy'},
            }),
          );
        }
        mode++;
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: 'busy-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'busy')
              .having((e) => e.message, 'message', '摄像头正被占用')
              .having((e) => e.message, 'message', isNot(contains('busy-token'))),
        ),
      );
      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'busy')
              .having((e) => e.message, 'message', '摄像头正被占用'),
        ),
      );
    });

    test('401 → unauthorized / 令牌错误', () async {
      final server = await FakeCameraServer.start((request, s) async {
        sendJsonError(request.response, 401, 'unauthorized', '令牌无效');
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: 'bad-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unauthorized')
              .having((e) => e.message, 'message', '令牌无效')
              .having((e) => e.message, 'message', isNot(contains('bad-token'))),
        ),
      );
    });

    test('401 无 JSON 错误体时回退为默认令牌错误提示', () async {
      final server = await FakeCameraServer.start((request, s) async {
        request.response.statusCode = 401;
        request.response.write('denied');
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: 'bad-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unauthorized')
              .having(
                (e) => e.message,
                'message',
                '访问令牌错误，请检查访问令牌配置',
              ),
        ),
      );
    });

    test('其他 5xx 使用脱敏 message / 默认提示，不泄露响应体与地址', () async {
      final server = await FakeCameraServer.start((request, s) async {
        request.response.statusCode = 500;
        request.response.write('<html>secret-token 127.0.0.1</html>');
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: 'secret-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'internal')
              .having((e) => e.message, 'message', '设备内部错误，请稍后重试')
              .having((e) => e.message, 'message', isNot(contains('secret-token'))),
        ),
      );
    });

    test('200 但 Content-Type 非 multipart/x-mixed-replace 视为格式异常', () async {
      final server = await FakeCameraServer.start((request, s) async {
        request.response.statusCode = 200;
        request.response.headers.contentType = ContentType.json;
        request.response.write('{"ok":true}');
      });
      addTearDown(server.close);
      final service = _buildService(server.port);

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '设备返回的数据格式异常，请稍后重试',
          ),
        ),
      );
    });

    test('首帧超时：仅对建立连接 + 首帧限时，超时后按连接失败处理并关闭连接', () async {
      var writes = 0;
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        final header = utf8.encode(
          '--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 632\r\n\r\n',
        );
        if (!await conn.sendRaw(header)) return;
        // 只发送不完整帧（永不收齐 Content-Length），持续写直到客户端断开。
        while (!conn.closed) {
          if (!await conn.sendRaw(testJpegRed.sublist(0, 10))) break;
          writes++;
          await Future<void>.delayed(const Duration(milliseconds: 20));
        }
      });
      addTearDown(server.close);
      final service = _buildService(
        server.port,
        token: 'timeout-token',
        cameraTimeout: const Duration(milliseconds: 200),
      );

      final stopwatch = Stopwatch()..start();
      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '请求超时，请检查设备连接',
          ),
        ),
      );
      stopwatch.stop();
      expect(stopwatch.elapsed, lessThan(const Duration(seconds: 2)));
      await server.clientGone.timeout(const Duration(seconds: 2));
      expect(writes, greaterThanOrEqualTo(1));
    });

    test('首帧前 EOF（服务端关闭连接）按连接失败处理', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        await conn.sendRaw(utf8.encode('--frame\r\n'));
      });
      addTearDown(server.close);
      final service = _buildService(server.port, token: 'eof-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having(
                (e) => e.message,
                'message',
                '无法连接设备，请检查网络与设备状态',
              )
              .having((e) => e.message, 'message', isNot(contains('eof-token'))),
        ),
      );
    });

    test('流中途 EOF：已收到帧后帧流以 done 结束（页面视为已断开）', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        await conn.sendRaw(buildMjpegPart(testJpegRed));
        await Future<void>.delayed(const Duration(milliseconds: 80));
        // handler 返回后关闭 socket → 客户端读到 EOF。
      });
      addTearDown(server.close);
      final service = _buildService(server.port);

      final info = await service.connectCamera();
      final frames = <Uint8List>[];
      final done = Completer<void>();
      final sub = info.frameStream!.listen(
        frames.add,
        onDone: done.complete,
        onError: (Object _) {},
      );
      addTearDown(sub.cancel);
      await done.future.timeout(const Duration(seconds: 3));
      expect(frames, hasLength(1));
      expect(frames.single, testJpegRed);
    });

    test('流中途收到非法帧：关闭帧流并断开连接（不再推送后续数据）', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        await conn.sendRaw(buildMjpegPart(testJpegRed));
        await Future<void>.delayed(const Duration(milliseconds: 30));
        final bad = Uint8List.fromList(<int>[0xFF, 0xD8, 0x00, 0x01]);
        await conn.sendRaw(buildMjpegPart(bad));
        await conn.sendRaw(buildMjpegPart(testJpegGreen));
        await Future<void>.delayed(const Duration(milliseconds: 200));
      });
      addTearDown(server.close);
      final service = _buildService(server.port);

      final info = await service.connectCamera();
      final frames = <Uint8List>[];
      final done = Completer<void>();
      final sub = info.frameStream!.listen(
        frames.add,
        onDone: done.complete,
        onError: (Object _) {},
      );
      addTearDown(sub.cancel);
      await done.future.timeout(const Duration(seconds: 3));
      await server.clientGone.timeout(const Duration(seconds: 2));
      // 只推送了首帧，非法帧后流终止，非法帧之后的绿色帧不会到达。
      expect(frames, hasLength(1));
      expect(frames.single, testJpegRed);
    });

    test('disconnectCamera 关闭流请求与连接，帧流结束', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        while (!conn.closed) {
          if (!await conn.sendRaw(buildMjpegPart(testJpegRed))) break;
          await Future<void>.delayed(const Duration(milliseconds: 25));
        }
      });
      addTearDown(server.close);
      final service = _buildService(server.port);

      final info = await service.connectCamera();
      final frames = <Uint8List>[];
      final done = Completer<void>();
      final sub = info.frameStream!.listen(
        frames.add,
        onDone: done.complete,
        onError: (Object _) {},
      );
      addTearDown(sub.cancel);
      await waitUntil(() => frames.isNotEmpty, reason: '未收到首帧');

      await service.disconnectCamera();
      await done.future.timeout(const Duration(seconds: 2));
      await server.clientGone.timeout(const Duration(seconds: 2));
      expect(server.clientDisconnected, isTrue);
      // 重复调用幂等。
      await expectLater(service.disconnectCamera(), completes);
    });

    test('服务 dispose 会关闭摄像头流连接', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        while (!conn.closed) {
          if (!await conn.sendRaw(buildMjpegPart(testJpegRed))) break;
          await Future<void>.delayed(const Duration(milliseconds: 25));
        }
      });
      addTearDown(server.close);
      final service = _buildService(server.port);
      final info = await service.connectCamera();
      final done = Completer<void>();
      final sub = info.frameStream!.listen(
        (_) {},
        onDone: done.complete,
        onError: (Object _) {},
      );
      addTearDown(sub.cancel);

      service.dispose();
      await done.future.timeout(const Duration(seconds: 2));
      await server.clientGone.timeout(const Duration(seconds: 2));
      expect(server.clientDisconnected, isTrue);
    });

    test('连接尚未收到首帧时 disconnectCamera 会中止请求并关闭连接', () async {
      final server = await RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        while (!conn.closed) {
          if (!await conn.sendRaw(utf8.encode('--frame\r\n'))) break;
          await Future<void>.delayed(const Duration(milliseconds: 25));
        }
      });
      addTearDown(server.close);
      final service = _buildService(
        server.port,
        cameraTimeout: const Duration(seconds: 5),
      );

      final connect = service.connectCamera();
      await waitUntil(
        () => server.requestCount == 1,
        reason: '未收到连接请求',
      );
      await Future<void>.delayed(const Duration(milliseconds: 50));
      await service.disconnectCamera();
      await expectLater(
        connect,
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.code,
            'code',
            'cancelled',
          ),
        ),
      );
      await server.clientGone.timeout(const Duration(seconds: 2));
    });
  });
}
