import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/main.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/services/mock_remote_control_service.dart';
import 'package:xiaoyao_mobile/state/app_controller.dart';

const JetsonConfig sampleConfig = JetsonConfig(
  host: '192.168.1.50',
  port: 8080,
  streamPath: '/stream',
  authToken: 'demo-token',
);

/// 测试用确定性 Mock 设置：零延迟、无偶发失败（强制失败通过开关控制）。
MockSettings deterministicMockSettings() {
  return MockSettings(latency: Duration.zero, failureRate: 0);
}

AppController buildController({
  ConfigStore? configStore,
  MockSettings? mockSettings,
  JetsonConfig? initialConfig,
  bool enableMockControls = true,
}) {
  final settings = mockSettings ?? deterministicMockSettings();
  return AppController(
    configStore: configStore ?? InMemoryConfigStore(initialConfig),
    serviceFactory: (config) =>
        MockRemoteControlService(config: config, settings: settings),
    simulationControls: enableMockControls ? settings : null,
  );
}

Future<AppController> pumpXiaoyaoApp(
  WidgetTester tester, {
  AppController? controller,
  JetsonConfig? initialConfig,
  MockSettings? mockSettings,
  Size size = const Size(420, 1400),
}) async {
  tester.view.devicePixelRatio = 1.0;
  tester.view.physicalSize = size;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  final effectiveController =
      controller ??
      buildController(
        mockSettings: mockSettings,
        initialConfig: initialConfig,
      );
  await effectiveController.initialize();
  addTearDown(effectiveController.dispose);
  await tester.pumpWidget(XiaoyaoApp(controller: effectiveController));
  await tester.pumpAndSettle();
  return effectiveController;
}

/// 等当前 SnackBar 自动关闭，避免排队影响后续断言。
Future<void> dismissSnackBars(WidgetTester tester) async {
  await tester.pump(const Duration(seconds: 6));
  await tester.pumpAndSettle();
}

Future<void> tapVisible(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
}
