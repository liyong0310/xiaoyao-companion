import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/domain/connection_status.dart';
import 'package:xiaoyao_mobile/domain/device_status.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/domain/remote_command.dart';
import 'package:xiaoyao_mobile/services/http_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';
import 'package:xiaoyao_mobile/state/app_controller.dart';

typedef _FakeHandler = Future<void> Function(HttpRequest request, String body);

class _RecordedRequest {
  _RecordedRequest({
    required this.method,
    required this.uri,
    required this.headers,
    required this.body,
  });

  final String method;
  final Uri uri;
  final Map<String, String> headers;
  final String body;

  String? header(String name) => headers[name.toLowerCase()];

  Map<String, Object?> get jsonBody =>
      jsonDecode(body) as Map<String, Object?>;
}

class _FakeJetsonServer {
  _FakeJetsonServer._(this._server, this._handler);

  final HttpServer _server;
  _FakeHandler _handler;
  final List<_RecordedRequest> requests = [];
  final Completer<void> _hang = Completer<void>();

  int get port => _server.port;

  int get requestCount => requests.length;

  /// 让挂起型 handler 在测试结束时释放，避免 teardown 卡住。
  Future<void> get hang => _hang.future;

  set handler(_FakeHandler value) => _handler = value;

  static Future<_FakeJetsonServer> start(_FakeHandler handler) async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final fake = _FakeJetsonServer._(server, handler);
    server.listen((request) async {
      final body = await utf8.decoder.bind(request).join();
      final headers = <String, String>{};
      request.headers.forEach((name, values) {
        headers[name.toLowerCase()] = values.join(',');
      });
      fake.requests.add(
        _RecordedRequest(
          method: request.method,
          uri: request.uri,
          headers: headers,
          body: body,
        ),
      );
      try {
        await fake._handler(request, body);
      } catch (_) {
        // 客户端超时中止连接时写响应可能失败，忽略。
      }
      try {
        await request.response.close();
      } catch (_) {
        // 连接已被客户端中止。
      }
    });
    return fake;
  }

  Future<void> close() async {
    if (!_hang.isCompleted) _hang.complete();
    await _server.close(force: true);
  }
}

Future<void> _sendJson(
  HttpRequest request,
  int statusCode,
  Object body, {
  Map<String, String>? headers,
}) async {
  request.response.statusCode = statusCode;
  request.response.headers.contentType = ContentType(
    'application',
    'json',
    charset: 'utf-8',
  );
  request.response.headers.set(HttpHeaders.cacheControlHeader, 'no-store');
  headers?.forEach(request.response.headers.set);
  request.response.write(jsonEncode(body));
}

Future<void> _sendRaw(
  HttpRequest request,
  int statusCode,
  String body, {
  ContentType? contentType,
}) async {
  request.response.statusCode = statusCode;
  request.response.headers.contentType =
      contentType ?? ContentType('text', 'html', charset: 'utf-8');
  request.response.write(body);
}

Map<String, Object?> _statusPayload({
  bool online = true,
  String mode = 'idle',
  bool microphoneReady = true,
  bool cameraReady = false,
  bool speakerReady = true,
  String firmwareVersion = '0.1.0',
  String updatedAt = '2026-12-31T09:00:00Z',
}) {
  return <String, Object?>{
    'online': online,
    'mode': mode,
    'microphoneReady': microphoneReady,
    'cameraReady': cameraReady,
    'speakerReady': speakerReady,
    'firmwareVersion': firmwareVersion,
    'updatedAt': updatedAt,
  };
}

Map<String, Object?> _errorPayload(
  String code,
  String message, {
  String? topMessage,
}) {
  return <String, Object?>{
    'success': false,
    'message': topMessage ?? message,
    'error': <String, Object?>{'code': code, 'message': message},
  };
}

HttpRemoteControlService _buildService(
  _FakeJetsonServer server, {
  String? token = 'test-token',
  String streamPath = '',
  bool useTls = false,
  Duration healthTimeout = const Duration(seconds: 1),
  Duration commandTimeout = const Duration(seconds: 1),
  Duration statusTimeout = const Duration(seconds: 1),
  Duration cameraTimeout = const Duration(seconds: 1),
  Duration pollInterval = const Duration(hours: 1),
}) {
  final service = HttpRemoteControlService(
    config: JetsonConfig(
      host: '127.0.0.1',
      port: server.port,
      streamPath: streamPath,
      authToken: token,
      useTls: useTls,
    ),
    healthTimeout: healthTimeout,
    commandTimeout: commandTimeout,
    statusTimeout: statusTimeout,
    cameraTimeout: cameraTimeout,
    pollInterval: pollInterval,
  );
  addTearDown(service.dispose);
  return service;
}

Future<void> _waitUntil(
  bool Function() condition, {
  Duration timeout = const Duration(seconds: 3),
  String reason = 'condition not met in time',
}) async {
  final deadline = DateTime.now().add(timeout);
  while (!condition()) {
    if (DateTime.now().isAfter(deadline)) {
      fail(reason);
    }
    await Future<void>.delayed(const Duration(milliseconds: 10));
  }
}

void main() {
  group('HttpRemoteControlService 契约默认值', () {
    test('默认超时（health 3s / 指令 5s）与 5 秒轮询间隔符合契约', () {
      final service = HttpRemoteControlService(
        config: const JetsonConfig(
          host: '127.0.0.1',
          port: 1,
          authToken: 'demo-token',
        ),
      );
      addTearDown(service.dispose);
      expect(service.healthTimeout, const Duration(seconds: 3));
      expect(service.commandTimeout, const Duration(seconds: 5));
      expect(service.statusTimeout, const Duration(seconds: 5));
      expect(service.pollInterval, const Duration(seconds: 5));
      expect(
        HttpRemoteControlService.defaultCameraStreamPath,
        '/api/v1/camera/stream',
      );
    });
  });

  group('testConnection → GET /api/v1/health', () {
    test('200 在线，读取版本；token trim 后仅出现在 Authorization 头', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 200, <String, Object?>{
          'status': 'ok',
          'version': '0.1.0',
          'uptimeSeconds': 123,
        });
      });
      addTearDown(server.close);
      final service = _buildService(server, token: '  tok-abc  ');

      final result = await service.testConnection();
      expect(result.success, isTrue);
      expect(result.message, contains('连接成功'));
      expect(result.message, contains('0.1.0'));
      expect(server.requestCount, 1);
      final recorded = server.requests.single;
      expect(recorded.method, 'GET');
      expect(recorded.uri.path, '/api/v1/health');
      expect(recorded.uri.query, isEmpty);
      expect(recorded.header(HttpHeaders.authorizationHeader), 'Bearer tok-abc');
      expect(recorded.uri.toString(), isNot(contains('tok-abc')));
      expect(recorded.headers.values.any((v) => v.contains('tok-abc')), isTrue);
      // 令牌只允许出现在 Authorization 头中。
      recorded.headers.forEach((name, value) {
        if (name != HttpHeaders.authorizationHeader) {
          expect(value, isNot(contains('tok-abc')));
        }
      });
    });

    test('401 视为在线但令牌错误并给出明确提示，不泄露令牌与地址', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(
          request,
          401,
          _errorPayload('unauthorized', '未授权'),
        );
      });
      addTearDown(server.close);
      final service = _buildService(server, token: 'wrong-token');

      final result = await service.testConnection();
      expect(result.success, isFalse);
      expect(result.message, contains('在线'));
      expect(result.message, contains('令牌'));
      expect(result.message, isNot(contains('wrong-token')));
      expect(result.message, isNot(contains('http://')));
      expect(result.message, isNot(contains('127.0.0.1')));
    });

    test('503 等非 2xx 视为离线，展示服务端 error.message', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(
          request,
          503,
          _errorPayload('unavailable', '设备维护中'),
        );
      });
      addTearDown(server.close);
      final service = _buildService(server);

      final result = await service.testConnection();
      expect(result.success, isFalse);
      expect(result.message, '设备维护中');
    });

    test('超时视为离线并返回通用脱敏提示', () async {
      late _FakeJetsonServer server;
      server = await _FakeJetsonServer.start((request, body) async {
        await server.hang;
      });
      addTearDown(server.close);
      final service = _buildService(
        server,
        token: 'timeout-token',
        healthTimeout: const Duration(milliseconds: 150),
      );

      final stopwatch = Stopwatch()..start();
      final result = await service.testConnection();
      stopwatch.stop();
      expect(result.success, isFalse);
      expect(result.message, '请求超时，请检查设备连接');
      expect(result.message, isNot(contains('timeout-token')));
      expect(result.message, isNot(contains('127.0.0.1')));
      expect(stopwatch.elapsed, lessThan(const Duration(seconds: 2)));
    });

    test('2xx 即视为在线；响应体非法 JSON 仍判定在线', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendRaw(request, 200, 'not-json');
      });
      addTearDown(server.close);
      final service = _buildService(server);

      final result = await service.testConnection();
      expect(result.success, isTrue);
      expect(result.message, '连接成功：设备在线');
    });

    test('非 JSON 的 500 响应使用通用脱敏提示且不泄露响应体', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendRaw(
          request,
          500,
          '<html><body>secret-token 127.0.0.1:8080</body></html>',
        );
      });
      addTearDown(server.close);
      final service = _buildService(server, token: 'secret-token');

      final result = await service.testConnection();
      expect(result.success, isFalse);
      expect(result.message, '设备内部错误，请稍后重试');
      expect(result.message, isNot(contains('secret-token')));
      expect(result.message, isNot(contains('127.0.0.1')));
      expect(result.message, isNot(contains('html')));
    });

    test('连接被对端断开视为离线并返回脱敏提示', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        final socket = await request.response.detachSocket(
          writeHeaders: false,
        );
        socket.destroy();
      });
      addTearDown(server.close);
      final service = _buildService(
        server,
        token: 'demo-token',
        healthTimeout: const Duration(seconds: 1),
      );

      final result = await service.testConnection();
      expect(result.success, isFalse);
      expect(result.message, '无法连接设备，请检查网络与设备状态');
      expect(result.message, isNot(contains('demo-token')));
      expect(result.message, isNot(contains('127.0.0.1')));
    });
  });

  group('fetchDeviceStatus → GET /api/v1/status', () {
    test('字段映射完整，mode 按契约枚举解析，未知值兜底 idle', () async {
      var payload = _statusPayload(mode: 'idle');
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 200, payload);
      });
      addTearDown(server.close);
      final service = _buildService(server);

      final idle = await service.fetchDeviceStatus();
      expect(idle.online, isTrue);
      expect(idle.mode, DeviceMode.idle);
      expect(idle.microphoneReady, isTrue);
      expect(idle.cameraReady, isFalse);
      expect(idle.speakerReady, isTrue);
      expect(idle.firmwareVersion, '0.1.0');
      expect(idle.updatedAt, DateTime.utc(2026, 12, 31, 9));

      const expectedModes = <String, DeviceMode>{
        'listening': DeviceMode.listening,
        'chatting': DeviceMode.chatting,
        'reminder': DeviceMode.reminder,
        'idle': DeviceMode.idle,
        'unknown-mode': DeviceMode.idle,
      };
      for (final entry in expectedModes.entries) {
        payload = _statusPayload(
          mode: entry.key,
          online: false,
          microphoneReady: false,
          cameraReady: false,
          speakerReady: false,
          firmwareVersion: '0.9.9',
        );
        final status = await service.fetchDeviceStatus();
        expect(status.mode, entry.value, reason: 'mode=${entry.key}');
        expect(status.online, isFalse);
        expect(status.speakerReady, isFalse);
        expect(status.firmwareVersion, '0.9.9');
      }
      expect(server.requestCount, 1 + expectedModes.length);
      expect(
        server.requests.every(
          (r) =>
              r.method == 'GET' &&
              r.uri.path == '/api/v1/status' &&
              r.header(HttpHeaders.authorizationHeader) == 'Bearer test-token',
        ),
        isTrue,
      );
    });

    test('缺失字段 / 非法 updatedAt / 畸形 JSON 映射为通用格式异常提示', () async {
      final payloads = <String>[
        jsonEncode(<String, Object?>{'online': true, 'mode': 'idle'}),
        jsonEncode(_statusPayload(updatedAt: 'not-a-date')),
        jsonEncode(
          _statusPayload(firmwareVersion: 'secret-token', updatedAt: 'bad'),
        ),
        '<html>secret-token</html>',
      ];
      var index = 0;
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendRaw(request, 200, payloads[index++]);
      });
      addTearDown(server.close);
      final service = _buildService(server, token: 'secret-token');

      for (var i = 0; i < payloads.length; i++) {
        await expectLater(
          service.fetchDeviceStatus(),
          throwsA(
            isA<RemoteServiceException>().having(
              (e) => e.message,
              'message',
              '设备返回的数据格式异常，请稍后重试',
            ),
          ),
        );
      }
    });

    test('4xx/5xx 使用服务端 error.message（不暴露异常对象、URL 与令牌）', () async {
      var mode = 0;
      final server = await _FakeJetsonServer.start((request, body) async {
        if (mode == 0) {
          await _sendJson(
            request,
            401,
            _errorPayload('unauthorized', '令牌无效', topMessage: 'top-message'),
          );
        } else {
          await _sendJson(
            request,
            500,
            _errorPayload('internal', '设备内部错误，请稍后重试'),
          );
        }
        mode++;
      });
      addTearDown(server.close);
      final service = _buildService(server, token: 'my-secret-token');

      await expectLater(
        service.fetchDeviceStatus(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.message, 'message', '令牌无效')
              .having((e) => e.code, 'code', 'unauthorized'),
        ),
      );
      await expectLater(
        service.fetchDeviceStatus(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.message, 'message', '设备内部错误，请稍后重试')
              .having((e) => e.code, 'code', 'internal'),
        ),
      );
    });

    test('非 JSON 500 错误体使用脱敏默认提示', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendRaw(request, 500, '<html>secret-token 127.0.0.1</html>');
      });
      addTearDown(server.close);
      final service = _buildService(server, token: 'secret-token');

      await expectLater(
        service.fetchDeviceStatus(),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            isNot(anyOf(contains('secret-token'), contains('127.0.0.1'))),
          ),
        ),
      );
    });
  });

  group('executeCommand → POST /api/v1/commands', () {
    test('四条指令映射与 params 序列化符合契约', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 200, <String, Object?>{
          'success': true,
          'message': '已开始',
        });
      });
      addTearDown(server.close);
      final service = _buildService(server);

      final wake = await service.executeCommand(
        RemoteCommand.wakeConversation,
      );
      expect(wake.success, isTrue);
      expect(wake.message, '已开始');

      final stop = await service.executeCommand(
        RemoteCommand.stopConversation,
      );
      expect(stop.success, isTrue);

      final testAnnouncement = await service.executeCommand(
        RemoteCommand.testAnnouncement,
        params: const <String, Object?>{'ignored': 'value'},
      );
      expect(testAnnouncement.success, isTrue);

      final reminder = await service.executeCommand(
        RemoteCommand.playReminder,
        params: const <String, Object?>{
          'text': '  该吃药了  ',
          'reminderId': '  reminder-1  ',
          'ignored': 123,
        },
      );
      expect(reminder.success, isTrue);

      expect(server.requestCount, 4);
      expect(server.requests[0].jsonBody, <String, Object?>{
        'command': 'wake_conversation',
      });
      expect(server.requests[1].jsonBody, <String, Object?>{
        'command': 'stop_conversation',
      });
      expect(server.requests[2].jsonBody, <String, Object?>{
        'command': 'test_announcement',
      });
      expect(server.requests[3].jsonBody, <String, Object?>{
        'command': 'play_reminder',
        'params': <String, Object?>{
          'text': '该吃药了',
          'reminderId': 'reminder-1',
        },
      });
      for (final recorded in server.requests) {
        expect(recorded.method, 'POST');
        expect(recorded.uri.path, '/api/v1/commands');
        expect(recorded.header(HttpHeaders.contentTypeHeader), 'application/json');
        expect(
          recorded.header(HttpHeaders.authorizationHeader),
          'Bearer test-token',
        );
        expect(recorded.uri.query, isEmpty);
        expect(recorded.uri.toString(), isNot(contains('test-token')));
      }
    });

    test('play_reminder 本地校验 text（trim 后 1~200 字符）与 reminderId（≤64）', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 200, <String, Object?>{
          'success': true,
          'message': '已开始',
        });
      });
      addTearDown(server.close);
      final service = _buildService(server);

      for (final params in <Map<String, Object?>?>[
        null,
        const <String, Object?>{},
        const <String, Object?>{'text': '   '},
        const <String, Object?>{'text': 123},
      ]) {
        await expectLater(
          service.executeCommand(RemoteCommand.playReminder, params: params),
          throwsA(
            isA<RemoteServiceException>().having(
              (e) => e.message,
              'message',
              '提醒内容不能为空',
            ),
          ),
        );
      }
      await expectLater(
        service.executeCommand(
          RemoteCommand.playReminder,
          params: <String, Object?>{'text': 'a' * 201},
        ),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '提醒内容不能超过 200 个字符',
          ),
        ),
      );
      await expectLater(
        service.executeCommand(
          RemoteCommand.playReminder,
          params: <String, Object?>{
            'text': '吃药',
            'reminderId': 'r' * 65,
          },
        ),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '提醒 ID 不能超过 64 个字符',
          ),
        ),
      );
      await expectLater(
        service.executeCommand(
          RemoteCommand.playReminder,
          params: const <String, Object?>{'text': '吃药', 'reminderId': 123},
        ),
        throwsA(isA<RemoteServiceException>()),
      );
      // 本地校验失败时不应发出网络请求。
      expect(server.requestCount, 0);

      final ok = await service.executeCommand(
        RemoteCommand.playReminder,
        params: <String, Object?>{'text': '  ${'提' * 200}  '},
      );
      expect(ok.success, isTrue);
      expect(server.requestCount, 1);
      final sent = server.requests.single.jsonBody;
      expect((sent['params'] as Map)['text'], '提' * 200);

      // 空白 reminderId 不发送。
      await service.executeCommand(
        RemoteCommand.playReminder,
        params: const <String, Object?>{'text': '吃药', 'reminderId': '   '},
      );
      final sentNoId = server.requests.last.jsonBody;
      expect((sentNoId['params'] as Map).containsKey('reminderId'), isFalse);
    });

    test('409 busy 使用服务端 error.message（对话中 / 监听中）', () async {
      var message = '设备正在对话中';
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 409, _errorPayload('busy', message));
      });
      addTearDown(server.close);
      final service = _buildService(server);

      await expectLater(
        service.executeCommand(RemoteCommand.wakeConversation),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.message, 'message', '设备正在对话中')
              .having((e) => e.code, 'code', 'busy'),
        ),
      );

      message = '设备正在监听中';
      await expectLater(
        service.executeCommand(RemoteCommand.testAnnouncement),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.message, 'message', '设备正在监听中')
              .having((e) => e.code, 'code', 'busy'),
        ),
      );
    });

    test('AppController 展示 409 busy 的服务端 message', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        if (request.uri.path == '/api/v1/health') {
          await _sendJson(request, 200, <String, Object?>{
            'status': 'ok',
            'version': '0.1.0',
            'uptimeSeconds': 1,
          });
          return;
        }
        if (request.uri.path == '/api/v1/status') {
          await _sendJson(request, 200, _statusPayload(mode: 'listening'));
          return;
        }
        if (request.uri.path == '/api/v1/commands') {
          await _sendJson(
            request,
            409,
            _errorPayload('busy', '设备正在监听中'),
          );
          return;
        }
        await _sendJson(request, 404, _errorPayload('not_found', '不存在'));
      });
      addTearDown(server.close);
      final controller = AppController(
        configStore: InMemoryConfigStore(
          JetsonConfig(
            host: '127.0.0.1',
            port: server.port,
            authToken: 'demo-token',
          ),
        ),
        serviceFactory: (config) => HttpRemoteControlService(
          config: config,
          pollInterval: const Duration(hours: 1),
          commandTimeout: const Duration(seconds: 1),
          statusTimeout: const Duration(seconds: 1),
        ),
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final result = await controller.executeCommand(
        RemoteCommand.testAnnouncement,
      );
      expect(result.success, isFalse);
      expect(result.message, '设备正在监听中');
      expect(controller.lastError, '设备正在监听中');
      expect(result.message, isNot(contains('demo-token')));
    });

    test('指令 5 秒级超时：超时后返回脱敏提示且不自动重试', () async {
      late _FakeJetsonServer server;
      server = await _FakeJetsonServer.start((request, body) async {
        await server.hang;
      });
      addTearDown(server.close);
      final service = _buildService(
        server,
        token: 'cmd-token',
        commandTimeout: const Duration(milliseconds: 150),
      );

      final stopwatch = Stopwatch()..start();
      await expectLater(
        service.executeCommand(RemoteCommand.wakeConversation),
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
      expect(server.requestCount, 1);
      await Future<void>.delayed(const Duration(milliseconds: 250));
      expect(server.requestCount, 1);
    });

    test('2xx 响应缺少 success 字段视为格式异常', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 200, <String, Object?>{'message': 'ok'});
      });
      addTearDown(server.close);
      final service = _buildService(server);

      await expectLater(
        service.executeCommand(RemoteCommand.stopConversation),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '设备返回的数据格式异常，请稍后重试',
          ),
        ),
      );
    });

    test('200 仅表示已受理，不自行改写设备模式；以随后 GET /status 为准（v1.1）', () async {
      var statusMode = 'idle';
      final server = await _FakeJetsonServer.start((request, body) async {
        if (request.uri.path == '/api/v1/health') {
          await _sendJson(request, 200, <String, Object?>{
            'status': 'ok',
            'version': '0.1.0',
            'uptimeSeconds': 1,
          });
          return;
        }
        if (request.uri.path == '/api/v1/status') {
          await _sendJson(request, 200, _statusPayload(mode: statusMode));
          return;
        }
        if (request.uri.path == '/api/v1/commands') {
          await _sendJson(request, 200, <String, Object?>{
            'success': true,
            'message': '已开始',
          });
          return;
        }
        await _sendJson(request, 404, _errorPayload('not_found', '不存在'));
      });
      addTearDown(server.close);
      final controller = AppController(
        configStore: InMemoryConfigStore(
          JetsonConfig(
            host: '127.0.0.1',
            port: server.port,
            authToken: 'demo-token',
          ),
        ),
        serviceFactory: (config) => HttpRemoteControlService(
          config: config,
          pollInterval: const Duration(hours: 1),
          commandTimeout: const Duration(seconds: 1),
          statusTimeout: const Duration(seconds: 1),
        ),
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final result = await controller.executeCommand(
        RemoteCommand.wakeConversation,
      );
      expect(result.success, isTrue);
      expect(result.message, '已开始');
      // 服务端尚未切换状态时，手机端不伪造「对话中」。
      expect(controller.deviceStatus?.mode, DeviceMode.idle);

      statusMode = 'chatting';
      final refreshed = await controller.refreshDeviceStatus();
      expect(refreshed?.mode, DeviceMode.chatting);
    });
  });

  group('摄像头（一期无摄像头模式）', () {
    test('503 unavailable → 摄像头不可用状态；streamPath 留空默认 /api/v1/camera/stream', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(
          request,
          503,
          _errorPayload('unavailable', '摄像头未接入'),
        );
      });
      addTearDown(server.close);
      final service = _buildService(server, streamPath: '');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unavailable')
              .having((e) => e.message, 'message', contains('摄像头不可用'))
              .having((e) => e.message, 'message', contains('摄像头未接入')),
        ),
      );
      final recorded = server.requests.single;
      expect(recorded.method, 'GET');
      expect(recorded.uri.path, '/api/v1/camera/stream');
      expect(recorded.uri.query, isEmpty);
      expect(recorded.header(HttpHeaders.authorizationHeader), 'Bearer test-token');
      expect(recorded.uri.toString(), isNot(contains('test-token')));
      await expectLater(service.disconnectCamera(), completes);
    });

    test('本地配置 streamPath 非空时使用配置路径', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(
          request,
          503,
          _errorPayload('unavailable', '摄像头未接入'),
        );
      });
      addTearDown(server.close);
      final service = _buildService(server, streamPath: '/custom/stream');

      await expectLater(
        service.connectCamera(),
        throwsA(isA<RemoteServiceException>()),
      );
      expect(server.requests.single.uri.path, '/custom/stream');
    });

    test('503 无 JSON 错误体时仍映射为摄像头不可用', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendRaw(request, 503, 'no camera');
      });
      addTearDown(server.close);
      final service = _buildService(server, streamPath: '/api/v1/camera/stream');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unavailable')
              .having((e) => e.message, 'message', '摄像头不可用'),
        ),
      );
    });

    test('401 时返回服务端错误消息，不泄露令牌与地址', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 401, _errorPayload('unauthorized', '未授权'));
      });
      addTearDown(server.close);
      final service = _buildService(server, token: 'camera-token');

      await expectLater(
        service.connectCamera(),
        throwsA(
          isA<RemoteServiceException>()
              .having((e) => e.code, 'code', 'unauthorized')
              .having((e) => e.message, 'message', isNot(contains('camera-token'))),
        ),
      );
    });

    test('2xx 时返回视频流信息并释放响应流（预留二期 MJPEG）', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        request.response.statusCode = 200;
        request.response.headers.contentType = ContentType(
          'multipart',
          'x-mixed-replace',
          parameters: <String, String>{'boundary': 'frame'},
        );
        request.response.write('--frame\r\n');
        await request.response.flush();
      });
      addTearDown(server.close);
      final service = _buildService(server, token: '  stream-token  ');

      final info = await service.connectCamera();
      expect(info.endpoint.toString(), 'http://127.0.0.1:${server.port}/api/v1/camera/stream');
      expect(info.protocol, 'MJPEG');
      expect(info.authToken, 'stream-token');
      expect(info.hasAuthToken, isTrue);
    });
  });

  group('轮询、状态流与释放', () {
    test('轮询驱动 deviceStatusStream / connectionStatusStream，dispose 后停止轮询并关闭流', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 200, _statusPayload(mode: 'listening'));
      });
      addTearDown(server.close);
      final service = _buildService(
        server,
        pollInterval: const Duration(milliseconds: 50),
        statusTimeout: const Duration(milliseconds: 500),
      );
      final devices = <DeviceStatus>[];
      final connections = <ConnectionStatus>[];
      var deviceDone = false;
      var connectionDone = false;
      final deviceSub = service.deviceStatusStream.listen(
        devices.add,
        onDone: () => deviceDone = true,
      );
      final connectionSub = service.connectionStatusStream.listen(
        connections.add,
        onDone: () => connectionDone = true,
      );
      addTearDown(deviceSub.cancel);
      addTearDown(connectionSub.cancel);

      await _waitUntil(
        () => devices.isNotEmpty && connections.contains(ConnectionStatus.online),
        reason: '轮询未产生设备状态/在线事件',
      );
      expect(devices.last.mode, DeviceMode.listening);
      expect(devices.last.cameraReady, isFalse);
      expect(server.requestCount, greaterThanOrEqualTo(1));
      expect(
        server.requests.every(
          (r) =>
              r.method == 'GET' &&
              r.uri.path == '/api/v1/status' &&
              r.header(HttpHeaders.authorizationHeader) == 'Bearer test-token',
        ),
        isTrue,
      );

      service.dispose();
      final countAtDispose = server.requestCount;
      await Future<void>.delayed(const Duration(milliseconds: 250));
      expect(server.requestCount, countAtDispose);
      await _waitUntil(() => deviceDone && connectionDone);
      await expectLater(
        service.fetchDeviceStatus(),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '服务已关闭，请重新连接',
          ),
        ),
      );
    });

    test('轮询失败推送离线状态', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        await _sendJson(request, 500, _errorPayload('internal', '内部错误'));
      });
      addTearDown(server.close);
      final service = _buildService(
        server,
        pollInterval: const Duration(milliseconds: 50),
        statusTimeout: const Duration(milliseconds: 500),
      );
      final connections = <ConnectionStatus>[];
      final sub = service.connectionStatusStream.listen(connections.add);
      addTearDown(sub.cancel);

      await _waitUntil(
        () => connections.contains(ConnectionStatus.offline),
        reason: '轮询失败未推送离线状态',
      );
    });

    test('切换配置后旧服务停止轮询（AppController 释放旧服务）', () async {
      final serverA = await _FakeJetsonServer.start((request, body) async {
        if (request.uri.path == '/api/v1/health') {
          await _sendJson(request, 200, <String, Object?>{
            'status': 'ok',
            'version': 'A',
            'uptimeSeconds': 1,
          });
          return;
        }
        await _sendJson(request, 200, _statusPayload(mode: 'idle'));
      });
      addTearDown(serverA.close);
      final serverB = await _FakeJetsonServer.start((request, body) async {
        if (request.uri.path == '/api/v1/health') {
          await _sendJson(request, 200, <String, Object?>{
            'status': 'ok',
            'version': 'B',
            'uptimeSeconds': 1,
          });
          return;
        }
        await _sendJson(request, 200, _statusPayload(mode: 'chatting'));
      });
      addTearDown(serverB.close);
      final created = <HttpRemoteControlService>[];
      final controller = AppController(
        configStore: InMemoryConfigStore(
          JetsonConfig(host: '127.0.0.1', port: serverA.port, authToken: 'token-a'),
        ),
        serviceFactory: (config) {
          final service = HttpRemoteControlService(
            config: config,
            pollInterval: const Duration(milliseconds: 50),
            statusTimeout: const Duration(milliseconds: 500),
          );
          created.add(service);
          return service;
        },
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      await _waitUntil(
        () => serverA.requestCount >= 1 && controller.deviceStatus?.mode == DeviceMode.idle,
        reason: '配置 A 未完成首次状态轮询',
      );

      final saved = await controller.saveConfig(
        JetsonConfig(host: '127.0.0.1', port: serverB.port, authToken: 'token-b'),
      );
      expect(saved, isTrue);
      expect(created, hasLength(2));
      await _waitUntil(
        () => serverB.requestCount >= 1 && controller.deviceStatus?.mode == DeviceMode.chatting,
        reason: '配置 B 未完成首次状态轮询',
      );

      await Future<void>.delayed(const Duration(milliseconds: 80));
      final countA = serverA.requestCount;
      await Future<void>.delayed(const Duration(milliseconds: 250));
      expect(serverA.requestCount, countA, reason: '旧配置 A 的轮询应已停止');
      expect(serverB.requestCount, greaterThanOrEqualTo(1));

      controller.dispose();
      final countB = serverB.requestCount;
      await Future<void>.delayed(const Duration(milliseconds: 250));
      expect(serverB.requestCount, countB, reason: 'controller.dispose 后轮询应停止');
    });
  });

  group('令牌与请求头安全检查', () {
    test('所有接口的令牌只出现在 Authorization 头，不出现在 URL/查询参数', () async {
      final server = await _FakeJetsonServer.start((request, body) async {
        switch (request.uri.path) {
          case '/api/v1/health':
            await _sendJson(request, 200, <String, Object?>{
              'status': 'ok',
              'version': '0.1.0',
              'uptimeSeconds': 1,
            });
          case '/api/v1/status':
            await _sendJson(request, 200, _statusPayload());
          case '/api/v1/commands':
            await _sendJson(request, 200, <String, Object?>{
              'success': true,
              'message': '已开始',
            });
          case '/api/v1/camera/stream':
            await _sendJson(
              request,
              503,
              _errorPayload('unavailable', '摄像头未接入'),
            );
          default:
            await _sendJson(request, 404, _errorPayload('not_found', '不存在'));
        }
      });
      addTearDown(server.close);
      const token = 'SecretToken_123-ABC';
      final service = _buildService(server, token: '  $token  ');

      expect((await service.testConnection()).success, isTrue);
      await service.fetchDeviceStatus();
      await service.executeCommand(RemoteCommand.wakeConversation);
      await expectLater(
        service.connectCamera(),
        throwsA(isA<RemoteServiceException>()),
      );

      expect(server.requestCount, 4);
      for (final recorded in server.requests) {
        expect(recorded.header(HttpHeaders.authorizationHeader), 'Bearer $token');
        expect(recorded.uri.toString(), isNot(contains(token)));
        expect(recorded.uri.queryParameters.values, isNot(contains(token)));
        expect(recorded.headers.toString(), isNot(contains('127.0.0.1:$token')));
        recorded.headers.forEach((name, value) {
          if (name != HttpHeaders.authorizationHeader) {
            expect(value, isNot(contains(token)));
          }
        });
      }
      // 没有任何 CORS 相关请求头要求；客户端不主动发送。
      expect(
        server.requests.every(
          (r) => r.header('origin') == null &&
              r.header('access-control-request-method') == null,
        ),
        isTrue,
      );
    });
  });
}
