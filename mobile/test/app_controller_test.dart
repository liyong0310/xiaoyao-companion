import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/domain/camera_stream_info.dart';
import 'package:xiaoyao_mobile/domain/connection_status.dart';
import 'package:xiaoyao_mobile/domain/device_status.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/domain/remote_command.dart';
import 'package:xiaoyao_mobile/services/mock_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';
import 'package:xiaoyao_mobile/state/app_controller.dart';

import 'test_helpers.dart';

class _TrackingService implements RemoteControlService {
  _TrackingService(this.inner);

  final RemoteControlService inner;
  bool disposed = false;
  bool disconnected = false;

  @override
  Future<ConnectionResult> testConnection() => inner.testConnection();

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) => inner.executeCommand(command, params: params);

  @override
  Future<DeviceStatus> fetchDeviceStatus() => inner.fetchDeviceStatus();

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      inner.connectionStatusStream;

  @override
  Stream<DeviceStatus> get deviceStatusStream => inner.deviceStatusStream;

  @override
  Future<CameraStreamInfo> connectCamera() => inner.connectCamera();

  @override
  Future<void> disconnectCamera() {
    disconnected = true;
    return inner.disconnectCamera();
  }

  @override
  void dispose() {
    disposed = true;
    inner.dispose();
  }
}

class _ThrowingService implements RemoteControlService {
  static const String secretDetail = 'internal-detail /token=abc';

  @override
  Future<ConnectionResult> testConnection() async =>
      throw StateError(secretDetail);

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async => throw StateError(secretDetail);

  @override
  Future<DeviceStatus> fetchDeviceStatus() async =>
      throw StateError(secretDetail);

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      const Stream<ConnectionStatus>.empty();

  @override
  Stream<DeviceStatus> get deviceStatusStream =>
      const Stream<DeviceStatus>.empty();

  @override
  Future<CameraStreamInfo> connectCamera() async =>
      throw StateError(secretDetail);

  @override
  Future<void> disconnectCamera() async {}

  @override
  void dispose() {}
}

class _FailingConfigStore implements ConfigStore {
  @override
  Future<JetsonConfig?> load() async => null;

  @override
  Future<void> save(JetsonConfig config) async =>
      throw StateError('disk full /secret-path');

  @override
  Future<void> clear() async => throw StateError('disk full /secret-path');
}

class _StreamingService extends _TrackingService {
  _StreamingService(super.inner);

  final StreamController<ConnectionStatus> statusController =
      StreamController<ConnectionStatus>.broadcast();
  final StreamController<DeviceStatus> deviceController =
      StreamController<DeviceStatus>.broadcast();

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      statusController.stream;

  @override
  Stream<DeviceStatus> get deviceStatusStream => deviceController.stream;
}

void main() {
  group('AppController 配置与连接', () {
    test('initialize 加载本地配置并创建服务', () async {
      final store = InMemoryConfigStore(sampleConfig);
      final controller = buildController(configStore: store);
      addTearDown(controller.dispose);

      await controller.initialize();
      expect(controller.config, sampleConfig);
      expect(controller.hasConfig, isTrue);
      expect(controller.connectionStatus, ConnectionStatus.offline);

      // 幂等：再次 initialize 不会覆盖当前状态。
      await controller.initialize();
      expect(controller.config, sampleConfig);
    });

    test('initialize 无配置时保持未配置', () async {
      final controller = buildController();
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.hasConfig, isFalse);
      expect(controller.connectionStatus, ConnectionStatus.offline);
    });

    test('saveConfig 持久化配置；配置变更后重置连接状态', () async {
      final store = InMemoryConfigStore();
      final controller = buildController(configStore: store);
      addTearDown(controller.dispose);
      await controller.initialize();

      expect(await controller.saveConfig(sampleConfig), isTrue);
      expect(await store.load(), sampleConfig);
      expect(controller.config, sampleConfig);
      expect(controller.connectionStatus, ConnectionStatus.offline);

      expect(await controller.refreshDeviceStatus(), isNotNull);
      expect(controller.connectionStatus, ConnectionStatus.online);

      // 相同配置再次保存：不重建服务，保持在线与设备状态。
      expect(await controller.saveConfig(sampleConfig), isTrue);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, isNotNull);

      // 修改配置：离线并清空设备状态。
      const next = JetsonConfig(host: '10.0.0.9', port: 9000);
      expect(await controller.saveConfig(next), isTrue);
      expect(controller.config, next);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
    });

    test('saveConfig 存储失败时返回 false 并给出脱敏提示', () async {
      final failingStore = _FailingConfigStore();
      final controller = buildController(configStore: failingStore);
      addTearDown(controller.dispose);
      await controller.initialize();

      final saved = await controller.saveConfig(sampleConfig);
      expect(saved, isFalse);
      expect(controller.lastError, '保存配置失败，请检查存储权限后重试');
      expect(controller.lastError, isNot(contains('secret-path')));
      expect(controller.config, isNull);
      expect(controller.savingConfig, isFalse);
    });

    test('saveConfig 并发调用会被拒绝，不会重复写存储', () async {
      final store = _SlowConfigStore();
      final controller = buildController(configStore: store);
      addTearDown(controller.dispose);
      await controller.initialize();

      final first = controller.saveConfig(sampleConfig);
      expect(controller.savingConfig, isTrue);
      expect(await controller.saveConfig(sampleConfig), isFalse);
      expect(await first, isTrue);
      expect(store.saveCount, 1);
      expect(controller.savingConfig, isFalse);
    });

    test('testConnection 对已保存配置测试时经历连接中再变为在线', () async {
      final store = InMemoryConfigStore(sampleConfig);
      final settings = MockSettings(
        latency: const Duration(milliseconds: 20),
        failureRate: 0,
      );
      final controller = buildController(
        configStore: store,
        mockSettings: settings,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final statuses = <ConnectionStatus>[];
      controller.addListener(() => statuses.add(controller.connectionStatus));

      final result = await controller.testConnection(sampleConfig);
      expect(result.success, isTrue);
      expect(statuses.first, ConnectionStatus.connecting);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, isNotNull);
      expect(controller.config, sampleConfig);
      expect(await store.load(), sampleConfig);
    });

    test('testConnection 未保存配置无状态副作用且不自动保存', () async {
      final store = InMemoryConfigStore();
      final controller = buildController(configStore: store);
      addTearDown(controller.dispose);
      await controller.initialize();

      final result = await controller.testConnection(sampleConfig);
      expect(result.success, isTrue);
      expect(controller.config, isNull);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
      expect(await store.load(), isNull);
    });

    test('测试未保存候选配置不触发连接中状态闪烁且不修改全局状态', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 20),
        failureRate: 0,
      );
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(await controller.refreshDeviceStatus(), isNotNull);
      expect(controller.connectionStatus, ConnectionStatus.online);
      final savedStatus = controller.deviceStatus;
      expect(savedStatus, isNotNull);

      final statuses = <ConnectionStatus>[];
      controller.addListener(() => statuses.add(controller.connectionStatus));

      const candidateB = JetsonConfig(host: '10.0.0.8', port: 9000);
      final result = await controller.testConnection(candidateB);
      expect(result.success, isTrue);
      expect(statuses, isNot(contains(ConnectionStatus.connecting)));
      expect(
        statuses.every((s) => s == ConnectionStatus.online),
        isTrue,
      );
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, savedStatus);
      expect(controller.lastError, isNull);
    });

    test('testConnection 失败时置为离线并记录错误', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      settings.simulateFailure = true;

      final result = await controller.testConnection(sampleConfig);
      expect(result.success, isFalse);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.lastError, contains('连接失败'));
      expect(controller.deviceStatus, isNull);
      expect(controller.config, sampleConfig);
    });

    test('testConnection 使用临时 service 并在测试后释放，不覆盖已保存配置', () async {
      final store = InMemoryConfigStore();
      final settings = deterministicMockSettings();
      final created = <_TrackingService>[];
      final controller = AppController(
        configStore: store,
        serviceFactory: (config) {
          final service = _TrackingService(
            MockRemoteControlService(config: config, settings: settings),
          );
          created.add(service);
          return service;
        },
        simulationControls: settings,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      expect(await controller.saveConfig(sampleConfig), isTrue);
      final savedService = created.single;
      expect(savedService.disposed, isFalse);

      const candidateB = JetsonConfig(host: '10.0.0.8', port: 9000);
      final result = await controller.testConnection(candidateB);
      expect(result.success, isTrue);
      expect(controller.config, sampleConfig);
      expect(created, hasLength(2));
      expect(created.last.disposed, isTrue);
      expect(savedService.disposed, isFalse);
      expect(await store.load(), sampleConfig);
    });

    test('测试候选配置 B 失败/成功都不会污染已保存配置 A 的状态', () async {
      final settings = deterministicMockSettings();
      final created = <_TrackingService>[];
      final controller = AppController(
        configStore: InMemoryConfigStore(sampleConfig),
        serviceFactory: (config) {
          final service = _TrackingService(
            MockRemoteControlService(config: config, settings: settings),
          );
          created.add(service);
          return service;
        },
        simulationControls: settings,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(await controller.refreshDeviceStatus(), isNotNull);
      expect(controller.connectionStatus, ConnectionStatus.online);
      final savedStatus = controller.deviceStatus;
      expect(savedStatus, isNotNull);

      settings.simulateFailure = true;
      const candidateB = JetsonConfig(host: '10.0.0.8', port: 9000);
      final failed = await controller.testConnection(candidateB);
      expect(failed.success, isFalse);
      expect(controller.config, sampleConfig);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, savedStatus);
      expect(controller.lastError, isNull);
      expect(created.last.disposed, isTrue);
      expect(created.first.disposed, isFalse);

      settings.simulateFailure = false;
      final passed = await controller.testConnection(candidateB);
      expect(passed.success, isTrue);
      expect(controller.config, sampleConfig);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, savedStatus);
      expect(created.last.disposed, isTrue);
      expect(created.first.disposed, isFalse);
    });

    test('连接中重复调用测试连接会被拒绝', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 30),
        failureRate: 0,
      );
      final controller = buildController(mockSettings: settings);
      addTearDown(controller.dispose);
      await controller.initialize();

      final first = controller.testConnection(sampleConfig);
      final second = await controller.testConnection(sampleConfig);
      expect(second.success, isFalse);
      expect(second.message, contains('正在连接中'));
      expect((await first).success, isTrue);
    });

    test('setMockSimulateFailure 切换 Mock 失败开关', () async {
      final controller = buildController();
      addTearDown(controller.dispose);
      expect(controller.isMockSimulationAvailable, isTrue);
      expect(controller.mockSimulateFailure, isFalse);

      var notified = 0;
      controller.addListener(() => notified++);
      controller.setMockSimulateFailure(true);
      expect(controller.mockSimulateFailure, isTrue);
      expect(controller.simulationControls!.simulateFailure, isTrue);
      expect(notified, 1);
    });

    test('无 MockSettings 时 Mock 开关不可用且调用无副作用', () {
      final controller = buildController(enableMockControls: false);
      addTearDown(controller.dispose);
      expect(controller.isMockSimulationAvailable, isFalse);
      controller.setMockSimulateFailure(true);
      expect(controller.mockSimulateFailure, isFalse);
    });
  });

  group('AppController 并发与过期结果', () {
    test('配置变更后进行中的状态刷新结果会被丢弃', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 300),
        failureRate: 0,
      );
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final refreshFuture = controller.refreshDeviceStatus();
      expect(controller.refreshingStatus, isTrue);
      await Future<void>.delayed(const Duration(milliseconds: 30));

      const next = JetsonConfig(host: '10.0.0.9', port: 9000);
      await controller.saveConfig(next);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
      expect(controller.refreshingStatus, isFalse);

      expect(await refreshFuture, isNull);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
      expect(controller.refreshingStatus, isFalse);
    });

    test('配置变更后进行中的指令结果会被丢弃且不写回旧状态', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 300),
        failureRate: 0,
      );
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final commandFuture = controller.executeCommand(
        RemoteCommand.wakeConversation,
      );
      expect(controller.runningCommand, RemoteCommand.wakeConversation);
      await Future<void>.delayed(const Duration(milliseconds: 30));

      const next = JetsonConfig(host: '10.0.0.9', port: 9000);
      await controller.saveConfig(next);
      expect(controller.runningCommand, isNull);
      expect(controller.config, next);

      final result = await commandFuture;
      expect(result.success, isFalse);
      expect(result.message, contains('配置已变更'));
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
      expect(controller.runningCommand, isNull);
    });

    test('配置变更后进行中的连接测试结果会被丢弃', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 200),
        failureRate: 0,
      );
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final testFuture = controller.testConnection(sampleConfig);
      expect(controller.connectionStatus, ConnectionStatus.connecting);
      await Future<void>.delayed(const Duration(milliseconds: 20));

      const next = JetsonConfig(host: '10.0.0.9', port: 9000);
      await controller.saveConfig(next);
      expect(controller.config, next);
      expect(controller.connectionStatus, ConnectionStatus.offline);

      final result = await testFuture;
      expect(result.success, isFalse);
      expect(result.message, contains('配置已变更'));
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
    });

    test('dispose 后进行中的请求不会写状态或抛异常', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 60),
        failureRate: 0,
      );
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      await controller.initialize();

      final commandFuture = controller.executeCommand(
        RemoteCommand.wakeConversation,
      );
      final refreshFuture = controller.refreshDeviceStatus();
      final testFuture = controller.testConnection(sampleConfig);
      await Future<void>.delayed(const Duration(milliseconds: 10));

      controller.dispose();

      final commandResult = await commandFuture;
      expect(commandResult.success, isFalse);
      expect(await refreshFuture, isNull);
      final testResult = await testFuture;
      expect(testResult.success, isFalse);
      expect(controller.runningCommand, isNull);
      expect(controller.refreshingStatus, isFalse);
      expect(controller.savingConfig, isFalse);
    });
  });

  group('AppController 异常脱敏与状态流', () {
    AppController buildThrowingController() {
      return AppController(
        configStore: InMemoryConfigStore(sampleConfig),
        serviceFactory: (_) => _ThrowingService(),
      );
    }

    test('未知异常不向 UI 暴露原始错误内容', () async {
      final controller = buildThrowingController();
      addTearDown(controller.dispose);
      await controller.initialize();

      final connect = await controller.testConnection(sampleConfig);
      expect(connect.success, isFalse);
      expect(connect.message, '连接异常，请检查网络与设备状态');
      expect(connect.message, isNot(contains('internal-detail')));
      expect(controller.connectionStatus, ConnectionStatus.offline);

      final command = await controller.executeCommand(
        RemoteCommand.wakeConversation,
      );
      expect(command.success, isFalse);
      expect(command.message, '指令执行异常，请稍后重试');
      expect(command.message, isNot(contains('internal-detail')));
      expect(controller.connectionStatus, ConnectionStatus.offline);

      expect(await controller.refreshDeviceStatus(), isNull);
      expect(controller.lastError, '刷新设备状态失败，请检查设备连接');
      expect(controller.lastError, isNot(contains('internal-detail')));

      await expectLater(
        controller.connectCamera(),
        throwsA(
          isA<RemoteServiceException>().having(
            (e) => e.message,
            'message',
            '摄像头连接失败，请检查设备与网络',
          ),
        ),
      );
      expect(controller.connectionStatus, ConnectionStatus.offline);
    });

    test('disconnectCamera 委托给当前服务并在退出时释放', () async {
      final created = <_TrackingService>[];
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = AppController(
        configStore: InMemoryConfigStore(sampleConfig),
        serviceFactory: (config) {
          final service = _TrackingService(
            MockRemoteControlService(config: config, settings: settings),
          );
          created.add(service);
          return service;
        },
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      await controller.disconnectCamera();
      expect(created.single.disconnected, isTrue);
    });

    test('服务状态流可推送连接与设备状态，旧配置流被忽略', () async {
      final created = <_StreamingService>[];
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = AppController(
        configStore: InMemoryConfigStore(sampleConfig),
        serviceFactory: (config) {
          final service = _StreamingService(
            MockRemoteControlService(config: config, settings: settings),
          );
          created.add(service);
          return service;
        },
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      final first = created.single;

      first.statusController.add(ConnectionStatus.online);
      await Future<void>.delayed(Duration.zero);
      expect(controller.connectionStatus, ConnectionStatus.online);

      final pushed = DeviceStatus(
        online: true,
        mode: DeviceMode.listening,
        microphoneReady: true,
        cameraReady: false,
        speakerReady: true,
        firmwareVersion: 'mock-1.0.1',
        updatedAt: DateTime(2026, 1, 1),
      );
      first.deviceController.add(pushed);
      await Future<void>.delayed(Duration.zero);
      expect(controller.deviceStatus?.mode, DeviceMode.listening);
      expect(controller.deviceStatus?.cameraReady, isFalse);

      await controller.saveConfig(const JetsonConfig(host: '10.0.0.9', port: 9000));
      final second = created.last;
      expect(second, isNot(same(first)));

      // 旧服务流不再影响新配置状态。
      first.statusController.add(ConnectionStatus.offline);
      first.deviceController.add(pushed);
      await Future<void>.delayed(Duration.zero);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);

      second.statusController.add(ConnectionStatus.online);
      await Future<void>.delayed(Duration.zero);
      expect(controller.connectionStatus, ConnectionStatus.online);
    });
  });

  group('AppController 控制指令与状态', () {
    test('未配置时执行指令返回失败提示', () async {
      final controller = buildController();
      addTearDown(controller.dispose);
      await controller.initialize();

      final result = await controller.executeCommand(
        RemoteCommand.wakeConversation,
      );
      expect(result.success, isFalse);
      expect(result.message, contains('连接配置'));
      expect(controller.lastError, contains('连接配置'));
    });

    test('执行指令成功会更新在线状态与设备模式', () async {
      final controller = buildController(initialConfig: sampleConfig);
      addTearDown(controller.dispose);
      await controller.initialize();

      final result = await controller.executeCommand(
        RemoteCommand.wakeConversation,
      );
      expect(result.success, isTrue);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus?.mode, DeviceMode.chatting);
      expect(controller.runningCommand, isNull);
    });

    test('执行指令可携带可选参数', () async {
      final settings = deterministicMockSettings();
      final service = MockRemoteControlService(
        config: sampleConfig,
        settings: settings,
      );
      final controller = AppController(
        configStore: InMemoryConfigStore(sampleConfig),
        serviceFactory: (_) => service,
        simulationControls: settings,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final result = await controller.executeCommand(
        RemoteCommand.playReminder,
        params: <String, Object?>{'text': '该吃药了'},
      );
      expect(result.success, isTrue);
      expect(service.lastParams, <String, Object?>{'text': '该吃药了'});
    });

    test('执行指令期间 runningCommand 生效，并发指令被拒绝', () async {
      final settings = MockSettings(
        latency: const Duration(milliseconds: 30),
        failureRate: 0,
      );
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final first = controller.executeCommand(RemoteCommand.playReminder);
      expect(controller.runningCommand, RemoteCommand.playReminder);
      final second = await controller.executeCommand(
        RemoteCommand.stopConversation,
      );
      expect(second.success, isFalse);
      expect(second.message, contains('正在执行'));
      final firstResult = await first;
      expect(firstResult.success, isTrue);
      expect(controller.runningCommand, isNull);
    });

    test('执行指令失败时降级为离线并清空设备状态', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(await controller.refreshDeviceStatus(), isNotNull);
      expect(controller.connectionStatus, ConnectionStatus.online);

      settings.simulateFailure = true;
      final result = await controller.executeCommand(
        RemoteCommand.testAnnouncement,
      );
      expect(result.success, isFalse);
      expect(controller.lastError, contains('执行失败'));
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
    });

    test('刷新设备状态：未配置返回 null；失败降级为离线', () async {
      final empty = buildController();
      addTearDown(empty.dispose);
      await empty.initialize();
      expect(await empty.refreshDeviceStatus(), isNull);
      expect(empty.lastError, contains('连接配置'));

      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final status = await controller.refreshDeviceStatus();
      expect(status, isNotNull);
      expect(status!.mode, DeviceMode.idle);
      expect(controller.connectionStatus, ConnectionStatus.online);

      settings.simulateFailure = true;
      expect(await controller.refreshDeviceStatus(), isNull);
      expect(controller.lastError, contains('获取设备状态失败'));
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
      expect(controller.refreshingStatus, isFalse);
    });

    test('connectCamera 未配置时抛出 RemoteServiceException', () async {
      final controller = buildController();
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(
        controller.connectCamera(),
        throwsA(isA<RemoteServiceException>()),
      );
    });

    test('connectCamera 返回基于配置的地址与鉴权标记', () async {
      final controller = buildController(initialConfig: sampleConfig);
      addTearDown(controller.dispose);
      await controller.initialize();
      final info = await controller.connectCamera();
      expect(info.endpoint.toString(), 'http://192.168.1.50:8080/stream');
      expect(info.hasAuthToken, isTrue);
      expect(controller.connectionStatus, ConnectionStatus.online);
    });

    test('connectCamera 失败时降级为离线并重新抛出异常', () async {
      final settings = deterministicMockSettings();
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(await controller.refreshDeviceStatus(), isNotNull);
      expect(controller.connectionStatus, ConnectionStatus.online);

      settings.simulateFailure = true;
      await expectLater(
        controller.connectCamera(),
        throwsA(isA<RemoteServiceException>()),
      );
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
    });
  });
}

class _SlowConfigStore implements ConfigStore {
  int saveCount = 0;

  @override
  Future<JetsonConfig?> load() async => null;

  @override
  Future<void> save(JetsonConfig config) async {
    saveCount++;
    await Future<void>.delayed(const Duration(milliseconds: 20));
  }

  @override
  Future<void> clear() async {}
}
