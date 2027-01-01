import 'dart:math';

import '../domain/camera_stream_info.dart';
import '../domain/connection_status.dart';
import '../domain/device_status.dart';
import '../domain/jetson_config.dart';
import '../domain/remote_command.dart';
import 'remote_control_service.dart';
import 'simulation_controls.dart';

/// Mock 行为配置。
///
/// - [simulateFailure]：界面「Mock 调试」开关控制的强制失败（实现 [SimulationControls]）。
/// - [failureRate]：偶发失败概率（0-1），默认 0.15；测试时可设为 0 或注入固定 [random]。
/// - [latency]：模拟网络延迟。
class MockSettings implements SimulationControls {
  MockSettings({
    this.simulateFailure = false,
    this.failureRate = 0.15,
    this.latency = const Duration(milliseconds: 600),
    Random? random,
  }) : random = random ?? Random();

  @override
  bool simulateFailure;
  final double failureRate;
  final Duration latency;
  final Random random;

  bool shouldFail() {
    if (simulateFailure) return true;
    if (failureRate <= 0) return false;
    if (failureRate >= 1) return true;
    return random.nextDouble() < failureRate;
  }
}

/// [RemoteControlService] 的 Mock 实现：模拟延迟、偶发/强制失败与设备状态变化。
class MockRemoteControlService implements RemoteControlService {
  MockRemoteControlService({
    required this.config,
    MockSettings? settings,
    DateTime Function()? clock,
  }) : settings = settings ?? MockSettings(),
       _clock = clock ?? DateTime.now;

  final JetsonConfig config;
  final MockSettings settings;
  final DateTime Function() _clock;

  DeviceMode _mode = DeviceMode.idle;
  RemoteCommand? _lastCommand;
  Map<String, Object?>? _lastParams;

  DeviceMode get currentMode => _mode;
  RemoteCommand? get lastCommand => _lastCommand;
  Map<String, Object?>? get lastParams => _lastParams;

  @override
  Future<ConnectionResult> testConnection() async {
    await _delay();
    if (settings.shouldFail()) {
      return ConnectionResult(
        success: false,
        message: '连接失败：无法访问 ${config.displayAddress}（Mock 模拟）',
      );
    }
    return ConnectionResult(
      success: true,
      message: '连接成功：${config.displayAddress} 应答正常（Mock 模拟）',
    );
  }

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async {
    await _delay();
    if (settings.shouldFail()) {
      return CommandResult(
        success: false,
        message: '「${command.label}」执行失败：设备无响应（Mock 模拟）',
      );
    }
    _lastCommand = command;
    _lastParams = params;
    _mode = switch (command) {
      RemoteCommand.wakeConversation => DeviceMode.chatting,
      RemoteCommand.stopConversation => DeviceMode.idle,
      RemoteCommand.playReminder => DeviceMode.reminder,
      RemoteCommand.testAnnouncement => _mode,
      RemoteCommand.shutdownDevice => _mode,
    };
    return CommandResult(
      success: true,
      message: command == RemoteCommand.shutdownDevice
          ? '设备将在 2 秒后关机'
          : '「${command.label}」执行成功（Mock 模拟）',
    );
  }

  @override
  Future<DeviceStatus> fetchDeviceStatus() async {
    await _delay(short: true);
    if (settings.shouldFail()) {
      throw const RemoteServiceException('获取设备状态失败：设备无响应（Mock 模拟）');
    }
    return DeviceStatus(
      online: true,
      mode: _mode,
      microphoneReady: true,
      cameraReady: true,
      speakerReady: true,
      firmwareVersion: 'mock-1.0.0',
      updatedAt: _clock(),
    );
  }

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      const Stream<ConnectionStatus>.empty();

  @override
  Stream<DeviceStatus> get deviceStatusStream =>
      const Stream<DeviceStatus>.empty();

  @override
  Future<CameraStreamInfo> connectCamera() async {
    await _delay();
    if (settings.shouldFail()) {
      throw const RemoteServiceException('摄像头连接失败：视频流无响应（Mock 模拟）');
    }
    return CameraStreamInfo(
      endpoint: config.streamEndpoint,
      protocol: 'MJPEG',
      authToken: config.authToken,
    );
  }

  @override
  Future<void> disconnectCamera() async {}

  Future<void> _delay({bool short = false}) async {
    final total = settings.latency.inMilliseconds;
    final milliseconds = short ? total ~/ 2 : total;
    if (milliseconds > 0) {
      await Future<void>.delayed(Duration(milliseconds: milliseconds));
    }
  }

  @override
  void dispose() {}
}
