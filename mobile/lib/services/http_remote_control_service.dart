import 'dart:async';
import 'dart:convert';
import 'dart:developer' as developer;
import 'dart:io';
import 'dart:typed_data';

import '../domain/camera_stream_info.dart';
import '../domain/connection_status.dart';
import '../domain/device_status.dart';
import '../domain/jetson_config.dart';
import '../domain/remote_command.dart';
import 'remote_control_service.dart';

/// [RemoteControlService] 的真实 HTTP 实现（接口契约 v1.0，基路径 `/api/v1`）。
///
/// 约定：
/// - 使用 [JetsonConfig] 的 `useTls` / `host` / `port` / `authToken` / `streamPath` 构造请求；
/// - 访问令牌仅通过 `Authorization: Bearer <token>` 请求头发送（保存/发送前 trim），
///   不进入 URL、查询参数、日志或错误消息；
/// - 4xx/5xx 优先使用服务端 `error.message`；连接失败、超时与格式异常统一映射为通用脱敏提示；
/// - 单条指令与状态查询默认 5 秒超时，健康检查默认 3 秒超时；不自动重试；
/// - 一期无摄像头模式：`connectCamera` 收到 503 抛出 `code == 'unavailable'` 的
///   [RemoteServiceException]（页面据此展示「摄像头不可用」）；
/// - 状态流由轮询驱动：约每 [pollInterval]（默认 5 秒）拉取一次 `/api/v1/status`，
///   [dispose]（含切换配置时 `AppController` 释放旧服务）会停止轮询并关闭 HTTP 客户端；
///   支持 [PollingControl] 暂停/恢复轮询（应用前后台切换时由 `AppController` 调用）。
class HttpRemoteControlService implements RemoteControlService, PollingControl {
  HttpRemoteControlService({
    required this.config,
    this.healthTimeout = defaultHealthTimeout,
    this.commandTimeout = defaultCommandTimeout,
    this.statusTimeout = defaultStatusTimeout,
    this.cameraTimeout = defaultCameraTimeout,
    this.pollInterval = defaultPollInterval,
    HttpClient? httpClient,
  }) : _client = httpClient ?? HttpClient() {
    _startPollingTimer();
  }

  /// 契约 v1.0 默认超时与轮询间隔。
  static const Duration defaultHealthTimeout = Duration(seconds: 3);
  static const Duration defaultCommandTimeout = Duration(seconds: 5);
  static const Duration defaultStatusTimeout = Duration(seconds: 5);
  static const Duration defaultCameraTimeout = Duration(seconds: 5);
  static const Duration defaultPollInterval = Duration(seconds: 5);

  /// 契约 v1.0 固定路径。
  static const String apiBasePath = '/api/v1';
  static const String healthPath = '$apiBasePath/health';
  static const String statusPath = '$apiBasePath/status';
  static const String commandsPath = '$apiBasePath/commands';
  static const String defaultCameraStreamPath = '$apiBasePath/camera/stream';

  static const String _unavailableCameraCode = 'unavailable';
  static const String _unauthorizedCode = 'unauthorized';
  static const String _invalidRequestCode = 'invalid_request';
  static const int _maxResponseBytes = 256 * 1024;
  static const int _maxErrorMessageRunes = 200;

  static const String _timeoutMessage = '请求超时，请检查设备连接';
  static const String _networkMessage = '无法连接设备，请检查网络与设备状态';
  static const String _formatMessage = '设备返回的数据格式异常，请稍后重试';
  static const String _genericMessage = '与设备通信失败，请稍后重试';
  static const String _tooLargeMessage = '设备返回的数据过大，无法处理';
  static const String _disposedMessage = '服务已关闭，请重新连接';
  static const String _unauthorizedHealthMessage = '设备在线，但访问令牌错误，请检查访问令牌配置';

  final JetsonConfig config;
  final Duration healthTimeout;
  final Duration commandTimeout;
  final Duration statusTimeout;
  final Duration cameraTimeout;
  final Duration pollInterval;

  final HttpClient _client;
  final StreamController<ConnectionStatus> _connectionController =
      StreamController<ConnectionStatus>.broadcast();
  final StreamController<DeviceStatus> _deviceController =
      StreamController<DeviceStatus>.broadcast();

  Timer? _pollTimer;
  bool _pollInFlight = false;
  bool _pollingPaused = false;
  bool _disposed = false;

  String get _trimmedToken => (config.authToken ?? '').trim();

  @override
  Future<ConnectionResult> testConnection() async {
    try {
      final exchange = await _startRequest(
        'GET',
        healthPath,
        timeout: healthTimeout,
      );
      final statusCode = exchange.response.statusCode;
      if (statusCode == HttpStatus.unauthorized) {
        await _discard(exchange);
        return const ConnectionResult(
          success: false,
          message: _unauthorizedHealthMessage,
        );
      }
      final body = await _readBody(exchange);
      if (_isSuccess(statusCode)) {
        String? version;
        try {
          final decoded = jsonDecode(body);
          if (decoded is Map) {
            final rawVersion = decoded['version'];
            if (rawVersion is String && rawVersion.trim().isNotEmpty) {
              version = rawVersion.trim();
            }
          }
        } catch (_) {
          // 2xx 即视为在线；版本号仅用于成功提示，解析失败不影响连通性判断。
        }
        return ConnectionResult(
          success: true,
          message: version == null
              ? '连接成功：设备在线'
              : '连接成功：设备在线（版本 $version）',
        );
      }
      final parsed = _parseErrorBody(body);
      return ConnectionResult(
        success: false,
        message:
            parsed.message ?? _defaultErrorMessage(statusCode, parsed.code),
      );
    } on RemoteServiceException catch (error) {
      return ConnectionResult(success: false, message: error.message);
    }
  }

  @override
  Future<DeviceStatus> fetchDeviceStatus() async {
    final exchange = await _startRequest(
      'GET',
      statusPath,
      timeout: statusTimeout,
    );
    final statusCode = exchange.response.statusCode;
    final body = await _readBody(exchange);
    if (!_isSuccess(statusCode)) {
      final parsed = _parseErrorBody(body);
      final code = _resolveErrorCode(statusCode, parsed.code);
      throw RemoteServiceException(
        parsed.message ?? _defaultErrorMessage(statusCode, code),
        code: code,
      );
    }
    final decoded = _decodeJsonObject(body);
    return _parseDeviceStatus(decoded);
  }

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async {
    final payload = _buildCommandPayload(command, params);
    final exchange = await _startRequest(
      'POST',
      commandsPath,
      jsonBody: payload,
      timeout: commandTimeout,
    );
    final statusCode = exchange.response.statusCode;
    final body = await _readBody(exchange);
    if (!_isSuccess(statusCode)) {
      final parsed = _parseErrorBody(body);
      final code = _resolveErrorCode(statusCode, parsed.code);
      throw RemoteServiceException(
        parsed.message ?? _defaultErrorMessage(statusCode, code),
        code: code,
      );
    }
    final decoded = _decodeJsonObject(body);
    final success = decoded['success'];
    if (success is! bool) {
      throw const RemoteServiceException(_formatMessage);
    }
    final rawMessage = decoded['message'];
    final message = rawMessage is String && rawMessage.trim().isNotEmpty
        ? rawMessage.trim()
        : (success ? '指令已发送' : '指令执行失败');
    return CommandResult(success: success, message: message);
  }

  @override
  Future<CameraStreamInfo> connectCamera() async {
    final path = _resolveStreamPath();
    final exchange = await _startRequest(
      'GET',
      path,
      timeout: cameraTimeout,
    );
    final statusCode = exchange.response.statusCode;
    if (_isSuccess(statusCode)) {
      // 一期服务端只会返回 503；若二期返回 2xx 视频流，这里不读取 MJPEG 内容，
      // 只记录连接信息并立即释放响应流（实际播放器留待二期接入）。
      await _discard(exchange);
      final token = _trimmedToken;
      return CameraStreamInfo(
        endpoint: _buildUri(path),
        protocol: 'MJPEG',
        authToken: token.isEmpty ? null : token,
      );
    }
    final body = await _readBody(exchange);
    final parsed = _parseErrorBody(body);
    if (statusCode == HttpStatus.serviceUnavailable ||
        parsed.code == _unavailableCameraCode) {
      final detail = parsed.message;
      final message = (detail == null || detail.isEmpty)
          ? '摄像头不可用'
          : '摄像头不可用：$detail';
      throw RemoteServiceException(
        message,
        code: _unavailableCameraCode,
      );
    }
    final code = _resolveErrorCode(statusCode, parsed.code);
    throw RemoteServiceException(
      parsed.message ?? _defaultErrorMessage(statusCode, code),
      code: code,
    );
  }

  @override
  Future<void> disconnectCamera() async {
    // 一期无真实视频流长连接（connectCamera 不会保持响应流），无需额外释放。
  }

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      _connectionController.stream;

  @override
  Stream<DeviceStatus> get deviceStatusStream => _deviceController.stream;

  @override
  void pausePolling() {
    if (_disposed) return;
    _pollingPaused = true;
    _pollTimer?.cancel();
    _pollTimer = null;
  }

  @override
  void resumePolling() {
    if (_disposed) return;
    _pollingPaused = false;
    _startPollingTimer();
  }

  void _startPollingTimer() {
    if (_disposed || _pollTimer != null) return;
    _pollTimer = Timer.periodic(pollInterval, (_) {
      unawaited(_pollOnce());
    });
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _pollingPaused = true;
    _pollTimer?.cancel();
    _pollTimer = null;
    if (!_connectionController.isClosed) {
      unawaited(_connectionController.close());
    }
    if (!_deviceController.isClosed) {
      unawaited(_deviceController.close());
    }
    _client.close(force: true);
  }

  Future<void> _pollOnce() async {
    if (_disposed || _pollingPaused || _pollInFlight) return;
    _pollInFlight = true;
    try {
      final status = await fetchDeviceStatus();
      if (_disposed || _pollingPaused) return;
      _emitDeviceStatus(status);
    } on RemoteServiceException catch (error) {
      if (_disposed || _pollingPaused) return;
      _emitConnectionStatus(
        error.code == _unauthorizedCode
            ? ConnectionStatus.unauthorized
            : ConnectionStatus.offline,
      );
    } catch (_) {
      if (_disposed || _pollingPaused) return;
      _emitConnectionStatus(ConnectionStatus.offline);
    } finally {
      _pollInFlight = false;
    }
  }

  void _emitDeviceStatus(DeviceStatus status) {
    if (_disposed || _deviceController.isClosed) return;
    _deviceController.add(status);
    _emitConnectionStatus(
      status.online ? ConnectionStatus.online : ConnectionStatus.offline,
    );
  }

  void _emitConnectionStatus(ConnectionStatus status) {
    if (_disposed || _connectionController.isClosed) return;
    _connectionController.add(status);
  }

  Map<String, Object?> _buildCommandPayload(
    RemoteCommand command,
    Map<String, Object?>? params,
  ) {
    switch (command) {
      case RemoteCommand.wakeConversation:
        return const <String, Object?>{'command': 'wake_conversation'};
      case RemoteCommand.stopConversation:
        return const <String, Object?>{'command': 'stop_conversation'};
      case RemoteCommand.testAnnouncement:
        // 契约：忽略未知参数，不传无意义 params。
        return const <String, Object?>{'command': 'test_announcement'};
      case RemoteCommand.playReminder:
        final rawText = params?['text'];
        final text = rawText is String ? rawText.trim() : '';
        if (text.isEmpty) {
          throw const RemoteServiceException(
            '提醒内容不能为空',
            code: _invalidRequestCode,
          );
        }
        if (text.runes.length > 200) {
          throw const RemoteServiceException(
            '提醒内容不能超过 200 个字符',
            code: _invalidRequestCode,
          );
        }
        final outParams = <String, Object?>{'text': text};
        final rawReminderId = params?['reminderId'];
        if (rawReminderId != null) {
          if (rawReminderId is! String) {
            throw const RemoteServiceException(
              '提醒 ID 格式不正确',
              code: _invalidRequestCode,
            );
          }
          final reminderId = rawReminderId.trim();
          if (reminderId.runes.length > 64) {
            throw const RemoteServiceException(
              '提醒 ID 不能超过 64 个字符',
              code: _invalidRequestCode,
            );
          }
          if (reminderId.isNotEmpty) {
            outParams['reminderId'] = reminderId;
          }
        }
        return <String, Object?>{'command': 'play_reminder', 'params': outParams};
    }
  }

  DeviceStatus _parseDeviceStatus(Map<dynamic, dynamic> json) {
    final online = json['online'];
    final microphoneReady = json['microphoneReady'];
    final cameraReady = json['cameraReady'];
    final speakerReady = json['speakerReady'];
    final firmwareVersion = json['firmwareVersion'];
    final updatedAtRaw = json['updatedAt'];
    if (online is! bool ||
        microphoneReady is! bool ||
        cameraReady is! bool ||
        speakerReady is! bool ||
        firmwareVersion is! String ||
        updatedAtRaw is! String) {
      throw const RemoteServiceException(_formatMessage);
    }
    final updatedAt = DateTime.tryParse(updatedAtRaw.trim());
    if (updatedAt == null) {
      throw const RemoteServiceException(_formatMessage);
    }
    return DeviceStatus(
      online: online,
      mode: _parseMode(json['mode']),
      microphoneReady: microphoneReady,
      cameraReady: cameraReady,
      speakerReady: speakerReady,
      firmwareVersion: firmwareVersion,
      updatedAt: updatedAt.toUtc(),
    );
  }

  DeviceMode _parseMode(Object? raw) {
    final value = raw is String ? raw.trim() : '';
    switch (value) {
      case 'idle':
        return DeviceMode.idle;
      case 'listening':
        return DeviceMode.listening;
      case 'chatting':
        return DeviceMode.chatting;
      case 'reminder':
        return DeviceMode.reminder;
      default:
        // 未知/缺失 mode 安全兜底为待机并记录（不输出令牌等敏感信息）。
        developer.log(
          'Unknown device mode ${jsonEncode(value)}, falling back to idle',
          name: 'HttpRemoteControlService',
        );
        return DeviceMode.idle;
    }
  }

  String _resolveStreamPath() {
    final configured = config.streamPath.trim();
    if (configured.isEmpty) return defaultCameraStreamPath;
    return configured.startsWith('/') ? configured : '/$configured';
  }

  Uri _buildUri(String path) {
    return Uri(
      scheme: config.scheme,
      host: config.host,
      port: config.port,
      path: path,
    );
  }

  Future<_HttpExchange> _startRequest(
    String method,
    String path, {
    Map<String, Object?>? jsonBody,
    required Duration timeout,
  }) async {
    if (_disposed) {
      throw const RemoteServiceException(_disposedMessage);
    }
    final deadline = DateTime.now().add(timeout);
    HttpClientRequest? request;
    try {
      final uri = _buildUri(path);
      request = await _client.openUrl(method, uri).timeout(_remaining(deadline));
      request.followRedirects = false;
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      final token = _trimmedToken;
      if (token.isNotEmpty) {
        request.headers.set(HttpHeaders.authorizationHeader, 'Bearer $token');
      }
      if (jsonBody != null) {
        final bytes = utf8.encode(jsonEncode(jsonBody));
        request.headers.set(
          HttpHeaders.contentTypeHeader,
          'application/json',
        );
        request.headers.contentLength = bytes.length;
        request.add(bytes);
      }
      final response = await request.close().timeout(_remaining(deadline));
      return _HttpExchange(
        response: response,
        request: request,
        deadline: deadline,
      );
    } on TimeoutException {
      _safeAbort(request);
      throw const RemoteServiceException(_timeoutMessage);
    } on RemoteServiceException {
      rethrow;
    } on IOException {
      _safeAbort(request);
      throw const RemoteServiceException(_networkMessage);
    } catch (_) {
      _safeAbort(request);
      throw const RemoteServiceException(_genericMessage);
    }
  }

  Future<String> _readBody(_HttpExchange exchange) async {
    final builder = BytesBuilder(copy: false);
    final completer = Completer<String>();
    StreamSubscription<List<int>>? subscription;

    void completeError(Object error, [StackTrace? stackTrace]) {
      if (!completer.isCompleted) {
        completer.completeError(error, stackTrace);
      }
    }

    subscription = exchange.response.listen(
      (chunk) {
        if (completer.isCompleted) return;
        builder.add(chunk);
        if (builder.length > _maxResponseBytes) {
          completeError(const RemoteServiceException(_tooLargeMessage));
        }
      },
      onDone: () {
        if (completer.isCompleted) return;
        completer.complete(
          utf8.decode(builder.takeBytes(), allowMalformed: true),
        );
      },
      onError: completeError,
      cancelOnError: true,
    );

    try {
      // 对整个响应体读取施加总截止时间（而非 Stream.timeout 的事件间隔超时）；
      // 超时/异常时取消订阅并中止底层请求，避免连接悬挂泄漏。
      return await completer.future.timeout(_remaining(exchange.deadline));
    } on TimeoutException {
      await _cancelSubscription(subscription);
      _safeAbort(exchange.request);
      throw const RemoteServiceException(_timeoutMessage);
    } on RemoteServiceException {
      await _cancelSubscription(subscription);
      _safeAbort(exchange.request);
      rethrow;
    } on IOException {
      await _cancelSubscription(subscription);
      _safeAbort(exchange.request);
      throw const RemoteServiceException(_networkMessage);
    } catch (_) {
      await _cancelSubscription(subscription);
      _safeAbort(exchange.request);
      throw const RemoteServiceException(_genericMessage);
    }
  }

  Future<void> _cancelSubscription(
    StreamSubscription<List<int>>? subscription,
  ) async {
    try {
      await subscription?.cancel();
    } catch (_) {
      // 订阅已结束或已取消，忽略。
    }
  }

  Future<void> _discard(_HttpExchange exchange) async {
    try {
      final subscription = exchange.response.listen((_) {});
      await subscription.cancel();
    } catch (_) {
      // 释放响应流失败不影响调用方结果。
    }
  }

  Duration _remaining(DateTime deadline) {
    final remaining = deadline.difference(DateTime.now());
    if (remaining <= Duration.zero) {
      throw TimeoutException('request timed out');
    }
    return remaining;
  }

  void _safeAbort(HttpClientRequest? request) {
    try {
      request?.abort();
    } catch (_) {
      // 请求可能已完成或已中止，忽略。
    }
  }

  bool _isSuccess(int statusCode) =>
      statusCode >= 200 && statusCode < 300;

  Map<dynamic, dynamic> _decodeJsonObject(String body) {
    try {
      final decoded = jsonDecode(body);
      if (decoded is Map) return decoded;
    } catch (_) {
      // 落到统一格式异常提示。
    }
    throw const RemoteServiceException(_formatMessage);
  }

  ({String? message, String? code}) _parseErrorBody(String body) {
    try {
      final decoded = jsonDecode(body);
      if (decoded is Map) {
        String? code;
        String? message;
        final error = decoded['error'];
        if (error is Map) {
          final rawCode = error['code'];
          if (rawCode is String && rawCode.trim().isNotEmpty) {
            code = rawCode.trim();
          }
          final rawMessage = error['message'];
          if (rawMessage is String && rawMessage.trim().isNotEmpty) {
            message = _truncateMessage(rawMessage.trim());
          }
        }
        if (message == null) {
          final rawTopMessage = decoded['message'];
          if (rawTopMessage is String && rawTopMessage.trim().isNotEmpty) {
            message = _truncateMessage(rawTopMessage.trim());
          }
        }
        return (message: message, code: code);
      }
    } catch (_) {
      // 非 JSON 错误体：使用通用脱敏提示。
    }
    return (message: null, code: null);
  }

  /// 限制服务端错误文案长度，避免超长内容撑爆界面（含省略号总计不超过 200 字符）。
  String _truncateMessage(String message) {
    final runes = message.runes;
    if (runes.length <= _maxErrorMessageRunes) return message;
    return '${String.fromCharCodes(runes.take(_maxErrorMessageRunes - 1))}…';
  }

  /// 将 HTTP 状态码映射为契约错误码（响应体未提供 `error.code` 时的兜底）。
  String? _resolveErrorCode(int statusCode, String? parsedCode) {
    if (parsedCode != null && parsedCode.isNotEmpty) return parsedCode;
    return switch (statusCode) {
      HttpStatus.unauthorized => _unauthorizedCode,
      HttpStatus.badRequest => _invalidRequestCode,
      HttpStatus.notFound => 'not_found',
      HttpStatus.methodNotAllowed => 'method_not_allowed',
      HttpStatus.conflict => 'busy',
      HttpStatus.requestEntityTooLarge => 'payload_too_large',
      HttpStatus.serviceUnavailable => _unavailableCameraCode,
      HttpStatus.internalServerError => 'internal',
      _ => null,
    };
  }

  String _defaultErrorMessage(int statusCode, String? code) {
    final byCode = switch (code) {
      'unauthorized' => '访问令牌错误，请检查访问令牌配置',
      'invalid_request' => '请求参数不正确',
      'not_found' => '请求的接口不存在',
      'method_not_allowed' => '请求方式不被支持',
      'busy' => '设备忙碌，请稍后重试',
      'payload_too_large' => '请求内容过大',
      'unavailable' => '服务暂不可用，请稍后重试',
      'internal' => '设备内部错误，请稍后重试',
      _ => null,
    };
    if (byCode != null) return byCode;
    return switch (statusCode) {
      HttpStatus.unauthorized => '访问令牌错误，请检查访问令牌配置',
      HttpStatus.badRequest => '请求参数不正确',
      HttpStatus.notFound => '请求的接口不存在',
      HttpStatus.methodNotAllowed => '请求方式不被支持',
      HttpStatus.conflict => '设备忙碌，请稍后重试',
      HttpStatus.requestEntityTooLarge => '请求内容过大',
      HttpStatus.serviceUnavailable => '服务暂不可用，请稍后重试',
      HttpStatus.internalServerError => '设备内部错误，请稍后重试',
      _ => '请求失败，请稍后重试',
    };
  }
}

class _HttpExchange {
  const _HttpExchange({
    required this.response,
    required this.request,
    required this.deadline,
  });

  final HttpClientResponse response;
  final HttpClientRequest request;
  final DateTime deadline;
}
