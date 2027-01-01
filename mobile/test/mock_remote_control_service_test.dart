import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/domain/connection_status.dart';
import 'package:xiaoyao_mobile/domain/device_status.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/domain/remote_command.dart';
import 'package:xiaoyao_mobile/services/mock_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';

void main() {
  const config = JetsonConfig(
    host: '192.168.1.50',
    port: 8080,
    streamPath: '/stream',
    authToken: 'demo-token',
  );
  final fixedTime = DateTime(2026, 1, 2, 3, 4, 5);

  MockRemoteControlService buildService({
    MockSettings? settings,
    JetsonConfig target = config,
  }) {
    return MockRemoteControlService(
      config: target,
      settings:
          settings ?? MockSettings(latency: Duration.zero, failureRate: 0),
      clock: () => fixedTime,
    );
  }

  group('MockRemoteControlService', () {
    test('测试连接成功返回地址信息', () async {
      final service = buildService();
      final result = await service.testConnection();
      expect(result.success, isTrue);
      expect(result.message, contains('192.168.1.50:8080'));
    });

    test('强制失败开关让测试连接失败', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final service = buildService(settings: settings);
      settings.simulateFailure = true;
      final result = await service.testConnection();
      expect(result.success, isFalse);
      expect(result.message, contains('连接失败'));
    });

    test('偶发失败概率为 1 时必定失败，为 0 时必定成功', () async {
      final alwaysFail = buildService(
        settings: MockSettings(latency: Duration.zero, failureRate: 1),
      );
      for (var i = 0; i < 5; i++) {
        expect((await alwaysFail.testConnection()).success, isFalse);
      }
      final neverFail = buildService(
        settings: MockSettings(latency: Duration.zero, failureRate: 0),
      );
      for (var i = 0; i < 5; i++) {
        expect((await neverFail.testConnection()).success, isTrue);
      }
    });

    test('执行控制指令成功后更新设备模式', () async {
      final service = buildService();

      var result = await service.executeCommand(RemoteCommand.wakeConversation);
      expect(result.success, isTrue);
      expect(result.message, contains(RemoteCommand.wakeConversation.label));
      expect(service.currentMode, DeviceMode.chatting);
      expect(service.lastCommand, RemoteCommand.wakeConversation);

      result = await service.executeCommand(RemoteCommand.playReminder);
      expect(result.success, isTrue);
      expect(service.currentMode, DeviceMode.reminder);

      result = await service.executeCommand(RemoteCommand.testAnnouncement);
      expect(result.success, isTrue);
      expect(service.currentMode, DeviceMode.reminder);

      result = await service.executeCommand(RemoteCommand.stopConversation);
      expect(result.success, isTrue);
      expect(service.currentMode, DeviceMode.idle);

      // 契约 v1.3：远程关机在 Mock 下模拟成功、不改设备模式，并返回约定提示。
      result = await service.executeCommand(RemoteCommand.shutdownDevice);
      expect(result.success, isTrue);
      expect(result.message, '设备将在 2 秒后关机');
      expect(service.currentMode, DeviceMode.idle);
      expect(service.lastCommand, RemoteCommand.shutdownDevice);
      expect(service.lastParams, isNull);
    });

    test('执行指令失败时不改变设备模式', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final service = buildService(settings: settings);
      settings.simulateFailure = true;
      final result = await service.executeCommand(RemoteCommand.wakeConversation);
      expect(result.success, isFalse);
      expect(result.message, contains('执行失败'));
      expect(service.currentMode, DeviceMode.idle);
      expect(service.lastCommand, isNull);
    });

    test('获取设备状态返回完整 Mock 字段', () async {
      final service = buildService();
      await service.executeCommand(RemoteCommand.wakeConversation);
      final status = await service.fetchDeviceStatus();
      expect(status.online, isTrue);
      expect(status.mode, DeviceMode.chatting);
      expect(status.microphoneReady, isTrue);
      expect(status.cameraReady, isTrue);
      expect(status.speakerReady, isTrue);
      expect(status.firmwareVersion, 'mock-1.0.0');
      expect(status.updatedAt, fixedTime);
    });

    test('强制失败时获取设备状态抛出异常', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final service = buildService(settings: settings);
      settings.simulateFailure = true;
      expect(
        service.fetchDeviceStatus(),
        throwsA(isA<RemoteServiceException>()),
      );
    });

    test('摄像头连接返回配置地址与鉴权信息，不泄露到协议字段', () async {
      final service = buildService();
      final info = await service.connectCamera();
      expect(info.endpoint.toString(), 'http://192.168.1.50:8080/stream');
      expect(info.protocol, 'MJPEG');
      expect(info.authToken, 'demo-token');
      expect(info.hasAuthToken, isTrue);
    });

    test('强制失败时摄像头连接抛出异常', () async {
      final settings = MockSettings(latency: Duration.zero, failureRate: 0);
      final service = buildService(settings: settings);
      settings.simulateFailure = true;
      expect(service.connectCamera(), throwsA(isA<RemoteServiceException>()));
    });

    test('指令可选参数会被记录并透传', () async {
      final service = buildService();
      const params = <String, Object?>{'text': '该吃药了', 'duration': 5};
      final result = await service.executeCommand(
        RemoteCommand.playReminder,
        params: params,
      );
      expect(result.success, isTrue);
      expect(service.lastParams, params);
    });

    test('disconnectCamera 空实现与状态流为空流', () async {
      final service = buildService();
      await expectLater(service.disconnectCamera(), completes);
      await expectLater(service.connectionStatusStream.toList(), completion(isEmpty));
      await expectLater(service.deviceStatusStream.toList(), completion(isEmpty));
      expect(ConnectionStatus.values, contains(ConnectionStatus.online));
    });
  });
}
