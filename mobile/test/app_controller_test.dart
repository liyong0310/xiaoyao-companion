import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/models/connection_status.dart';
import 'package:xiaoyao_mobile/models/device_status.dart';
import 'package:xiaoyao_mobile/models/jetson_config.dart';
import 'package:xiaoyao_mobile/models/remote_command.dart';
import 'package:xiaoyao_mobile/services/mock_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';
import 'package:xiaoyao_mobile/state/app_controller.dart';

import 'test_helpers.dart';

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

      await controller.saveConfig(sampleConfig);
      expect(await store.load(), sampleConfig);
      expect(controller.config, sampleConfig);
      expect(controller.connectionStatus, ConnectionStatus.offline);

      final online = await controller.testConnection(sampleConfig);
      expect(online.success, isTrue);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, isNotNull);

      // 相同配置再次保存：保持在线与设备状态。
      await controller.saveConfig(sampleConfig);
      expect(controller.connectionStatus, ConnectionStatus.online);
      expect(controller.deviceStatus, isNotNull);

      // 修改配置：离线并清空设备状态。
      const next = JetsonConfig(host: '10.0.0.9', port: 9000);
      await controller.saveConfig(next);
      expect(controller.config, next);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.deviceStatus, isNull);
    });

    test('testConnection 经历连接中再变为在线，且不会自动保存配置', () async {
      final store = InMemoryConfigStore();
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
      expect(await store.load(), isNull);
    });

    test('testConnection 失败时置为离线并记录错误', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = buildController(mockSettings: settings);
      addTearDown(controller.dispose);
      await controller.initialize();
      settings.simulateFailure = true;

      final result = await controller.testConnection(sampleConfig);
      expect(result.success, isFalse);
      expect(controller.connectionStatus, ConnectionStatus.offline);
      expect(controller.lastError, contains('连接失败'));
      expect(controller.deviceStatus, isNull);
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
      expect(controller.mockSettings!.simulateFailure, isTrue);
      expect(notified, 1);
    });

    test('无 MockSettings 时 Mock 开关不可用且调用无副作用', () {
      final controller = AppController(
        configStore: InMemoryConfigStore(),
        serviceFactory: (config) => MockRemoteControlService(
          config: config,
          settings: MockSettings(latency: Duration.zero, failureRate: 0),
        ),
      );
      addTearDown(controller.dispose);
      expect(controller.isMockSimulationAvailable, isFalse);
      controller.setMockSimulateFailure(true);
      expect(controller.mockSimulateFailure, isFalse);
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
      final second = await controller.executeCommand(RemoteCommand.stopConversation);
      expect(second.success, isFalse);
      expect(second.message, contains('正在执行'));
      final firstResult = await first;
      expect(firstResult.success, isTrue);
      expect(controller.runningCommand, isNull);
    });

    test('执行指令失败时记录错误且不改变状态', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final controller = buildController(
        mockSettings: settings,
        initialConfig: sampleConfig,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      settings.simulateFailure = true;

      final result = await controller.executeCommand(
        RemoteCommand.testAnnouncement,
      );
      expect(result.success, isFalse);
      expect(controller.lastError, contains('执行失败'));
      expect(controller.connectionStatus, ConnectionStatus.offline);
    });

    test('刷新设备状态：未配置返回 null；成功/失败分支', () async {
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
    });
  });
}
