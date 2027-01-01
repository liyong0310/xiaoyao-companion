import 'dart:async';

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

import 'test_helpers.dart';

typedef _ExecuteHandler =
    Future<CommandResult> Function(
      RemoteCommand command,
      Map<String, Object?>? params,
    );

/// 记录 executeCommand 调用并按需返回成功或抛出 [RemoteServiceException]。
class _RecordingService implements RemoteControlService {
  _RecordingService({this.onExecute});

  final _ExecuteHandler? onExecute;
  final List<RemoteCommand> commands = [];
  final List<Map<String, Object?>?> paramsList = [];

  @override
  Future<ConnectionResult> testConnection() async =>
      const ConnectionResult(success: true, message: '连接成功：设备在线');

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) {
    commands.add(command);
    paramsList.add(params);
    final handler = onExecute;
    if (handler != null) return handler(command, params);
    return Future<CommandResult>.value(
      const CommandResult(success: true, message: '设备将在 2 秒后关机'),
    );
  }

  @override
  Future<DeviceStatus> fetchDeviceStatus() async => DeviceStatus(
    online: true,
    mode: DeviceMode.idle,
    microphoneReady: true,
    cameraReady: true,
    speakerReady: true,
    firmwareVersion: '0.1.0',
    updatedAt: DateTime.utc(2027, 1, 2, 9),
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
  void dispose() {}
}

Future<AppController> _pumpWithService(
  WidgetTester tester,
  RemoteControlService service,
) async {
  final controller = AppController(
    configStore: InMemoryConfigStore(sampleConfig),
    serviceFactory: (_) => service,
  );
  await pumpXiaoyaoApp(tester, controller: controller);
  return controller;
}

Future<void> _openShutdownDialog(WidgetTester tester) async {
  await tapVisible(tester, find.byKey(const Key('command-shutdownDevice')));
  await tester.pumpAndSettle();
  expect(find.byKey(const Key('shutdown-confirm-dialog')), findsOneWidget);
}

Future<void> _expectShutdownError(
  WidgetTester tester, {
  required RemoteServiceException error,
  required String expectedText,
}) async {
  final service = _RecordingService(
    onExecute: (command, params) => Future<CommandResult>.error(error),
  );
  await _pumpWithService(tester, service);

  await _openShutdownDialog(tester);
  expect(service.commands, isEmpty, reason: '未确认前不应发送指令');

  await tester.tap(find.byKey(const Key('shutdown-confirm')));
  await tester.pumpAndSettle();

  expect(find.byKey(const Key('shutdown-confirm-dialog')), findsNothing);
  // SnackBar 与首页错误提示可能同时展示同一文案。
  expect(find.text(expectedText), findsWidgets);
  expect(service.commands, <RemoteCommand>[RemoteCommand.shutdownDevice]);
  expect(find.textContaining('执行成功'), findsNothing);
  await dismissSnackBars(tester);
}

void main() {
  testWidgets('远程控制面板显示「关闭 Jetson 终端」危险按钮与警示，点击弹出二次确认', (
    tester,
  ) async {
    final service = _RecordingService();
    await _pumpWithService(tester, service);

    final buttonFinder = find.byKey(const Key('command-shutdownDevice'));
    expect(buttonFinder, findsOneWidget);
    expect(find.text('关闭 Jetson 终端'), findsOneWidget);
    expect(find.byKey(const Key('shutdown-warning-text')), findsOneWidget);
    expect(find.textContaining('无法远程开机'), findsWidgets);

    await _openShutdownDialog(tester);

    expect(find.textContaining('将关闭 Jetson 机器人主机'), findsOneWidget);
    expect(find.textContaining('关机后需人工重新上电'), findsOneWidget);
    expect(find.textContaining('无法远程开机'), findsWidgets);
    expect(find.textContaining('确认后约 2 秒设备将离线'), findsOneWidget);
    expect(find.text('取消'), findsOneWidget);
    expect(find.text('确认关机'), findsOneWidget);
    // 仅弹出确认框，尚未发送任何请求。
    expect(service.commands, isEmpty);
  });

  testWidgets('二次确认弹窗点「取消」不发送关机指令', (tester) async {
    final service = _RecordingService();
    await _pumpWithService(tester, service);

    await _openShutdownDialog(tester);
    await tester.tap(find.byKey(const Key('shutdown-cancel')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('shutdown-confirm-dialog')), findsNothing);
    expect(service.commands, isEmpty);
    expect(find.textContaining('已发送关机指令'), findsNothing);
  });

  testWidgets('确认后调用 executeCommand(shutdownDevice) 且不传 params（Mock 路径成功）', (
    tester,
  ) async {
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

    await _openShutdownDialog(tester);
    expect(mockService.lastCommand, isNull);

    await tester.tap(find.byKey(const Key('shutdown-confirm')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('shutdown-confirm-dialog')), findsNothing);
    expect(mockService.lastCommand, RemoteCommand.shutdownDevice);
    expect(mockService.lastParams, isNull);
    expect(find.text('已发送关机指令，设备将在约 2 秒后离线'), findsOneWidget);
    expect(find.text('待机'), findsOneWidget, reason: 'Mock 不伪造关机/离线状态');
    await dismissSnackBars(tester);
  });

  testWidgets('确认后真实服务路径调用 shutdownDevice 并显示成功提示', (tester) async {
    final service = _RecordingService();
    await _pumpWithService(tester, service);

    await _openShutdownDialog(tester);
    await tester.tap(find.byKey(const Key('shutdown-confirm')));
    await tester.pumpAndSettle();

    expect(service.commands, <RemoteCommand>[RemoteCommand.shutdownDevice]);
    expect(service.paramsList, <Map<String, Object?>?>[null]);
    expect(find.text('已发送关机指令，设备将在约 2 秒后离线'), findsOneWidget);
    await dismissSnackBars(tester);
  });

  testWidgets('发送中确认按钮进入加载/禁用态，连点不会重复发送', (tester) async {
    final completer = Completer<CommandResult>();
    final service = _RecordingService(
      onExecute: (command, params) => completer.future,
    );
    final controller = await _pumpWithService(tester, service);

    await _openShutdownDialog(tester);
    await tester.tap(find.byKey(const Key('shutdown-confirm')));
    await tester.pump();

    // 对话框保持打开并进入发送中状态。
    expect(find.byKey(const Key('shutdown-confirm-dialog')), findsOneWidget);
    expect(find.text('正在发送…'), findsOneWidget);
    final confirmButton = tester.widget<FilledButton>(
      find.byKey(const Key('shutdown-confirm')),
    );
    expect(confirmButton.onPressed, isNull);
    final cancelButton = tester.widget<TextButton>(
      find.byKey(const Key('shutdown-cancel')),
    );
    expect(cancelButton.onPressed, isNull);
    expect(controller.runningCommand, RemoteCommand.shutdownDevice);
    // 面板上的关机按钮同步禁用。
    final panelButton = tester.widget<FilledButton>(
      find.byKey(const Key('command-shutdownDevice')),
    );
    expect(panelButton.onPressed, isNull);

    // 发送期间再次点击确认（按钮已禁用）不会重复发起请求。
    await tester.tap(
      find.byKey(const Key('shutdown-confirm')),
      warnIfMissed: false,
    );
    await tester.pump();
    expect(service.commands, <RemoteCommand>[RemoteCommand.shutdownDevice]);

    completer.complete(
      const CommandResult(success: true, message: '设备将在 2 秒后关机'),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('shutdown-confirm-dialog')), findsNothing);
    expect(service.commands, <RemoteCommand>[RemoteCommand.shutdownDevice]);
    expect(find.text('已发送关机指令，设备将在约 2 秒后离线'), findsOneWidget);
    expect(controller.runningCommand, isNull);
    await dismissSnackBars(tester);
  });

  testWidgets('403 forbidden 展示服务端 error.message（远程关机未启用）', (tester) async {
    await _expectShutdownError(
      tester,
      error: const RemoteServiceException('远程关机未启用', code: 'forbidden'),
      expectedText: '远程关机未启用',
    );
  });

  testWidgets('409 busy 展示服务端 error.message（设备正在关机）', (tester) async {
    await _expectShutdownError(
      tester,
      error: const RemoteServiceException('设备正在关机', code: 'busy'),
      expectedText: '设备正在关机',
    );
  });

  testWidgets('401 unauthorized 展示令牌错误提示', (tester) async {
    await _expectShutdownError(
      tester,
      error: const RemoteServiceException(
        '访问令牌错误，请检查访问令牌配置',
        code: 'unauthorized',
      ),
      expectedText: '访问令牌错误，请检查访问令牌配置',
    );
  });

  testWidgets('503 unavailable 展示通用脱敏提示', (tester) async {
    await _expectShutdownError(
      tester,
      error: const RemoteServiceException('服务暂不可用，请稍后重试', code: 'unavailable'),
      expectedText: '服务暂不可用，请稍后重试',
    );
  });

  testWidgets('超时/网络错误展示通用脱敏提示，不暴露底层错误', (tester) async {
    await _expectShutdownError(
      tester,
      error: const RemoteServiceException('请求超时，请检查设备连接'),
      expectedText: '请求超时，请检查设备连接',
    );
  });
}
