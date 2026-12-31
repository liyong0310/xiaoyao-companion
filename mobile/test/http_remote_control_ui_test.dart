import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/domain/camera_stream_info.dart';
import 'package:xiaoyao_mobile/domain/connection_status.dart';
import 'package:xiaoyao_mobile/domain/device_status.dart';
import 'package:xiaoyao_mobile/domain/remote_command.dart';
import 'package:xiaoyao_mobile/services/mock_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';
import 'package:xiaoyao_mobile/state/app_controller.dart';
import 'package:xiaoyao_mobile/widgets/connection_status_badge.dart';

import 'test_helpers.dart';

class _PollingService implements RemoteControlService, PollingControl {
  int pauseCount = 0;
  int resumeCount = 0;

  @override
  Future<ConnectionResult> testConnection() async =>
      const ConnectionResult(success: true, message: '连接成功：设备在线');

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async => const CommandResult(success: true, message: '已开始');

  @override
  Future<DeviceStatus> fetchDeviceStatus() async => DeviceStatus(
    online: true,
    mode: DeviceMode.idle,
    microphoneReady: true,
    cameraReady: false,
    speakerReady: true,
    firmwareVersion: '0.1.0',
    updatedAt: DateTime.utc(2026, 12, 31, 9),
  );

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      const Stream<ConnectionStatus>.empty();

  @override
  Stream<DeviceStatus> get deviceStatusStream =>
      const Stream<DeviceStatus>.empty();

  @override
  Future<CameraStreamInfo> connectCamera() async =>
      throw const RemoteServiceException('摄像头不可用', code: 'unavailable');

  @override
  Future<void> disconnectCamera() async {}

  @override
  void pausePolling() => pauseCount++;

  @override
  void resumePolling() => resumeCount++;

  @override
  void dispose() {}
}

class _CameraUnavailableService implements RemoteControlService {
  int connectAttempts = 0;

  @override
  Future<ConnectionResult> testConnection() async =>
      const ConnectionResult(success: true, message: '连接成功：设备在线');

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async => const CommandResult(success: true, message: '已开始');

  @override
  Future<DeviceStatus> fetchDeviceStatus() async => DeviceStatus(
    online: true,
    mode: DeviceMode.idle,
    microphoneReady: true,
    cameraReady: false,
    speakerReady: true,
    firmwareVersion: '0.1.0',
    updatedAt: DateTime.utc(2026, 12, 31, 9),
  );

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      const Stream<ConnectionStatus>.empty();

  @override
  Stream<DeviceStatus> get deviceStatusStream =>
      const Stream<DeviceStatus>.empty();

  @override
  Future<CameraStreamInfo> connectCamera() async {
    connectAttempts++;
    throw const RemoteServiceException(
      '摄像头不可用：摄像头未接入',
      code: 'unavailable',
    );
  }

  @override
  Future<void> disconnectCamera() async {}

  @override
  void dispose() {}
}

void main() {
  testWidgets('摄像头页收到 503 unavailable 时显示「摄像头不可用」而非卡在连接中', (
    tester,
  ) async {
    final service = _CameraUnavailableService();
    final controller = AppController(
      configStore: InMemoryConfigStore(sampleConfig),
      serviceFactory: (_) => service,
    );
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();

    final statusLabel = tester.widget<Text>(
      find.byKey(const Key('camera-status-label')),
    );
    expect(statusLabel.data, '摄像头不可用');
    expect(find.text('摄像头不可用'), findsWidgets);
    expect(find.textContaining('摄像头未接入'), findsOneWidget);
    expect(find.text('正在连接视频流…'), findsNothing);
    expect(find.byType(CircularProgressIndicator), findsNothing);
    expect(find.byKey(const Key('camera-retry')), findsOneWidget);
    expect(service.connectAttempts, 1);

    // 重试仍返回 503：保持不可用状态、不崩溃。
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(
      tester.widget<Text>(find.byKey(const Key('camera-status-label'))).data,
      '摄像头不可用',
    );
    expect(service.connectAttempts, 2);

    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
    expect(find.text('远程控制'), findsOneWidget);
  });

  testWidgets('播放提醒前弹出文本输入并做本地校验（空/超长/正常提交）', (tester) async {
    final settings = deterministicMockSettings();
    final mockService = MockRemoteControlService(
      config: sampleConfig,
      settings: settings,
    );
    final controller = AppController(
      configStore: InMemoryConfigStore(sampleConfig),
      serviceFactory: (_) => mockService,
      simulationControls: settings,
    );
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('command-playReminder')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('reminder-text-field')), findsOneWidget);

    // 空内容直接提示，不提交指令。
    await tester.tap(find.byKey(const Key('reminder-confirm')));
    await tester.pumpAndSettle();
    expect(find.text('提醒内容不能为空'), findsOneWidget);
    expect(mockService.lastCommand, isNull);

    // 超过 200 字符直接提示。
    await tester.enterText(
      find.byKey(const Key('reminder-text-field')),
      'a' * 201,
    );
    await tester.tap(find.byKey(const Key('reminder-confirm')));
    await tester.pumpAndSettle();
    expect(find.text('提醒内容不能超过 200 个字符'), findsOneWidget);
    expect(mockService.lastCommand, isNull);

    // 合法内容 trim 后提交。
    await tester.enterText(
      find.byKey(const Key('reminder-text-field')),
      '  该吃药了  ',
    );
    await tester.tap(find.byKey(const Key('reminder-confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('reminder-text-field')), findsNothing);
    expect(find.textContaining('执行成功'), findsOneWidget);
    expect(mockService.lastCommand, RemoteCommand.playReminder);
    expect(mockService.lastParams, <String, Object?>{'text': '该吃药了'});
    expect(find.text('提醒播报中'), findsOneWidget);
    await dismissSnackBars(tester);
  });

  testWidgets('播放提醒弹窗可取消且不发送指令', (tester) async {
    final settings = deterministicMockSettings();
    final mockService = MockRemoteControlService(
      config: sampleConfig,
      settings: settings,
    );
    final controller = AppController(
      configStore: InMemoryConfigStore(sampleConfig),
      serviceFactory: (_) => mockService,
      simulationControls: settings,
    );
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('command-playReminder')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('reminder-cancel')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('reminder-text-field')), findsNothing);
    expect(mockService.lastCommand, isNull);
  });

  testWidgets('L3: 应用进入后台暂停轮询，回到前台恢复', (tester) async {
    final service = _PollingService();
    final controller = AppController(
      configStore: InMemoryConfigStore(sampleConfig),
      serviceFactory: (_) => service,
    );
    addTearDown(
      () => tester.binding.handleAppLifecycleStateChanged(
        AppLifecycleState.resumed,
      ),
    );
    await pumpXiaoyaoApp(tester, controller: controller);
    expect(controller.pollingPaused, isFalse);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await tester.pump();
    expect(controller.pollingPaused, isTrue);
    expect(service.pauseCount, 1);
    expect(service.resumeCount, 0);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(controller.pollingPaused, isFalse);
    expect(service.resumeCount, 1);
  });

  testWidgets('令牌错误连接状态徽标显示「令牌错误」', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: ConnectionStatusBadge(status: ConnectionStatus.unauthorized),
        ),
      ),
    );
    expect(find.text('令牌错误'), findsOneWidget);
  });
}
