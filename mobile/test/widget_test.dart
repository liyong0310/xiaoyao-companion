import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/services/mock_remote_control_service.dart';

import 'test_helpers.dart';

class _FailingConfigStore implements ConfigStore {
  @override
  Future<JetsonConfig?> load() async => null;

  @override
  Future<void> save(JetsonConfig config) async =>
      throw StateError('disk full /secret-path');

  @override
  Future<void> clear() async => throw StateError('disk full /secret-path');
}

void main() {
  testWidgets('首页渲染连接状态、设备状态、远程控制与摄像头入口', (tester) async {
    await pumpXiaoyaoApp(tester);

    expect(find.text('小遥'), findsOneWidget);
    expect(find.text('连接状态'), findsOneWidget);
    expect(find.text('尚未配置 Jetson 地址'), findsOneWidget);
    expect(find.text('离线'), findsOneWidget);
    expect(find.text('设备状态'), findsOneWidget);
    expect(find.text('远程控制'), findsOneWidget);
    expect(find.text('摄像头监控'), findsOneWidget);
    expect(find.text('Mock 调试：模拟失败'), findsOneWidget);
    for (final label in <String>[
      '唤醒并开始对话',
      '停止对话',
      '播放提醒',
      '播报测试',
      '关闭 Jetson 终端',
    ]) {
      expect(find.text(label), findsOneWidget);
    }
  });

  testWidgets('连接配置页校验输入、测试连接并保存配置', (tester) async {
    final settings = MockSettings(
      latency: const Duration(milliseconds: 300),
      failureRate: 0,
    );
    final store = InMemoryConfigStore();
    final controller = buildController(
      configStore: store,
      mockSettings: settings,
    );
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-connection-page')));
    await tester.pumpAndSettle();
    expect(find.text('连接配置'), findsOneWidget);

    // 空地址校验
    await tapVisible(tester, find.byKey(const Key('save-config-button')));
    await tester.pumpAndSettle();
    expect(find.text('请输入 Jetson 地址（IP 或主机名）'), findsOneWidget);

    // 非法地址与端口校验
    await tester.enterText(
      find.byKey(const Key('host-field')),
      'http://192.168.1.5',
    );
    await tester.enterText(find.byKey(const Key('port-field')), '70000');
    await tapVisible(tester, find.byKey(const Key('save-config-button')));
    await tester.pumpAndSettle();
    expect(
      find.text('只需填写主机地址，不要包含 http:// 等协议前缀'),
      findsOneWidget,
    );
    expect(find.text('端口必须在 1-65535 之间'), findsOneWidget);
    expect(await store.load(), isNull);

    // 填写合法配置并测试连接（未保存配置的测试不会改变已保存状态）
    await tester.enterText(
      find.byKey(const Key('host-field')),
      '192.168.1.50',
    );
    await tester.enterText(find.byKey(const Key('port-field')), '8080');
    await tester.enterText(
      find.byKey(const Key('stream-path-field')),
      '/camera',
    );
    await tester.enterText(
      find.byKey(const Key('auth-token-field')),
      'local-secret-token',
    );
    await tapVisible(tester, find.byKey(const Key('test-connection-button')));
    await tester.pump();
    expect(find.text('测试中…'), findsOneWidget);
    // 测试未保存的候选配置不更新全局状态，顶部已保存配置徽标不应闪烁为「连接中」。
    expect(find.text('连接中'), findsNothing);

    await tester.pump(const Duration(milliseconds: 400));
    await tester.pump(const Duration(milliseconds: 200));
    await tester.pumpAndSettle();
    expect(find.textContaining('连接成功'), findsOneWidget);
    expect(find.text('离线'), findsOneWidget);
    expect(controller.connectionStatus.isOnline, isFalse);
    expect(controller.config, isNull);
    // 测试连接不会自动保存配置
    expect(await store.load(), isNull);
    await dismissSnackBars(tester);

    // 保存配置（含 TLS 开关）
    await tapVisible(tester, find.byKey(const Key('use-tls-switch')));
    await tester.pumpAndSettle();
    await tapVisible(tester, find.byKey(const Key('save-config-button')));
    await tester.pumpAndSettle();
    expect(find.text('配置已保存到本机'), findsOneWidget);
    final saved = await store.load();
    expect(saved, isNotNull);
    expect(saved!.host, '192.168.1.50');
    expect(saved.port, 8080);
    expect(saved.streamPath, '/camera');
    expect(saved.authToken, 'local-secret-token');
    expect(saved.useTls, isTrue);
    expect(controller.config, saved);
    await dismissSnackBars(tester);

    // 对已保存配置测试连接：状态变为在线
    await tapVisible(tester, find.byKey(const Key('test-connection-button')));
    await tester.pump();
    expect(find.text('测试中…'), findsOneWidget);
    await tester.pump(const Duration(milliseconds: 400));
    await tester.pump(const Duration(milliseconds: 200));
    await tester.pumpAndSettle();
    expect(find.textContaining('连接成功'), findsOneWidget);
    expect(find.text('在线'), findsOneWidget);
    expect(controller.connectionStatus.isOnline, isTrue);
    expect(controller.deviceStatus, isNotNull);
    await dismissSnackBars(tester);

    // 返回首页显示已保存的地址与在线状态
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Jetson 地址：192.168.1.50:8080'), findsOneWidget);
    expect(find.text('在线'), findsWidgets);
    expect(find.text('小遥'), findsOneWidget);
  });

  testWidgets('视频流路径可留空、令牌可见性可切换', (tester) async {
    final store = InMemoryConfigStore();
    final controller = buildController(configStore: store);
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-connection-page')));
    await tester.pumpAndSettle();

    final streamField = tester.widget<TextFormField>(
      find.byKey(const Key('stream-path-field')),
    );
    expect(streamField.controller?.text, isEmpty);

    final tokenFieldFinder = find.descendant(
      of: find.byKey(const Key('auth-token-field')),
      matching: find.byType(TextField),
    );
    expect(tester.widget<TextField>(tokenFieldFinder).obscureText, isTrue);
    await tester.tap(find.byKey(const Key('toggle-token-visibility')));
    await tester.pump();
    expect(tester.widget<TextField>(tokenFieldFinder).obscureText, isFalse);
    await tester.tap(find.byKey(const Key('toggle-token-visibility')));
    await tester.pump();
    expect(tester.widget<TextField>(tokenFieldFinder).obscureText, isTrue);

    await tester.enterText(
      find.byKey(const Key('host-field')),
      '192.168.1.50',
    );
    await tester.enterText(
      find.byKey(const Key('auth-token-field')),
      'token-123',
    );
    // 视频流路径留空，不应被回填 /stream
    await tapVisible(tester, find.byKey(const Key('save-config-button')));
    await tester.pumpAndSettle();
    final saved = await store.load();
    expect(saved, isNotNull);
    expect(saved!.streamPath, '');
    expect(saved.authToken, 'token-123');
    expect(saved.useTls, isFalse);
    await dismissSnackBars(tester);
  });

  testWidgets('保存配置失败时显示脱敏错误并恢复按钮', (tester) async {
    final controller = buildController(configStore: _FailingConfigStore());
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-connection-page')));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('host-field')),
      '192.168.1.50',
    );
    await tapVisible(tester, find.byKey(const Key('save-config-button')));
    await tester.pumpAndSettle();

    expect(find.text('保存配置失败，请检查存储权限后重试'), findsOneWidget);
    expect(find.textContaining('secret-path'), findsNothing);
    expect(controller.config, isNull);
    final saveButton = tester.widget<OutlinedButton>(
      find.byKey(const Key('save-config-button')),
    );
    expect(saveButton.onPressed, isNotNull);
    await dismissSnackBars(tester);
  });

  testWidgets('首页测试连接、Mock 失败开关与控制指令反馈', (tester) async {
    final controller = await pumpXiaoyaoApp(
      tester,
      initialConfig: sampleConfig,
    );
    expect(find.text('Jetson 地址：192.168.1.50:8080'), findsOneWidget);

    // 测试连接成功并拉取设备状态
    await tapVisible(tester, find.byKey(const Key('home-test-connection')));
    await tester.pumpAndSettle();
    expect(find.textContaining('连接成功'), findsOneWidget);
    expect(find.text('在线'), findsWidgets);
    expect(find.text('待机'), findsOneWidget);
    await dismissSnackBars(tester);

    // 打开 Mock 强制失败开关
    await tapVisible(tester, find.byKey(const Key('mock-failure-switch')));
    await tester.pumpAndSettle();
    expect(controller.mockSimulateFailure, isTrue);

    await tapVisible(tester, find.byKey(const Key('command-wakeConversation')));
    await tester.pumpAndSettle();
    expect(find.textContaining('执行失败'), findsWidgets);
    expect(find.textContaining('暂无设备状态'), findsOneWidget);
    expect(find.text('待机'), findsNothing);
    expect(controller.connectionStatus.isOnline, isFalse);
    await dismissSnackBars(tester);

    // 关闭失败开关后指令成功，设备模式更新
    await tapVisible(tester, find.byKey(const Key('mock-failure-switch')));
    await tester.pumpAndSettle();
    expect(controller.mockSimulateFailure, isFalse);

    await tapVisible(tester, find.byKey(const Key('command-wakeConversation')));
    await tester.pumpAndSettle();
    expect(find.textContaining('执行成功'), findsOneWidget);
    expect(find.text('对话中'), findsOneWidget);
    await dismissSnackBars(tester);

    // 刷新设备状态
    await tapVisible(tester, find.byKey(const Key('refresh-device-status')));
    await tester.pumpAndSettle();
    expect(find.text('设备状态已刷新'), findsOneWidget);
    await dismissSnackBars(tester);
  });

  testWidgets('控制按钮显示加载中并在完成后给出反馈', (tester) async {
    final settings = MockSettings(
      latency: const Duration(milliseconds: 500),
      failureRate: 0,
    );
    await pumpXiaoyaoApp(
      tester,
      initialConfig: sampleConfig,
      mockSettings: settings,
    );

    final buttonFinder = find.byKey(const Key('command-stopConversation'));
    await tapVisible(tester, buttonFinder);
    await tester.pump();

    expect(find.byKey(const Key('running-command-hint')), findsOneWidget);
    expect(find.text('正在执行：停止对话…'), findsOneWidget);
    final button = tester.widget<FilledButton>(buttonFinder);
    expect(button.onPressed, isNull);

    await tester.pump(const Duration(milliseconds: 600));
    await tester.pump(const Duration(milliseconds: 300));
    await tester.pumpAndSettle();

    expect(find.textContaining('执行成功'), findsOneWidget);
    expect(find.byKey(const Key('running-command-hint')), findsNothing);
    await dismissSnackBars(tester);
  });

  testWidgets('摄像头监控页可进入、显示连接状态与配置参数并退出', (tester) async {
    final settings = MockSettings(
      latency: const Duration(milliseconds: 300),
      failureRate: 0,
    );
    await pumpXiaoyaoApp(
      tester,
      initialConfig: sampleConfig,
      mockSettings: settings,
    );

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));

    // 路由切换动画期间首页入口与目标页标题可能同时存在
    expect(find.text('摄像头监控'), findsWidgets);
    expect(find.text('连接中'), findsOneWidget);
    expect(find.text('正在连接视频流…'), findsOneWidget);

    await tester.pump(const Duration(milliseconds: 400));
    await tester.pumpAndSettle();

    expect(find.text('摄像头监控'), findsOneWidget);
    expect(find.text('已连接'), findsOneWidget);
    expect(find.text('Mock 画面占位（等待真实视频流接入）'), findsOneWidget);
    expect(
      find.text('http://192.168.1.50:8080/stream'),
      findsOneWidget,
    );
    expect(find.text('已配置（已隐藏）'), findsOneWidget);
    expect(find.textContaining('demo-token'), findsNothing);

    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
    expect(find.text('远程控制'), findsOneWidget);
    expect(find.text('摄像头监控'), findsOneWidget);
    expect(find.text('Mock 画面占位（等待真实视频流接入）'), findsNothing);
    expect(find.byKey(const Key('exit-camera')), findsNothing);
  });

  testWidgets('摄像头连接失败可重试；未配置时提示配置', (tester) async {
    final controller = await pumpXiaoyaoApp(
      tester,
      initialConfig: sampleConfig,
    );

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();
    expect(find.text('已连接'), findsOneWidget);

    controller.setMockSimulateFailure(true);
    await tester.pump();
    await tester.tap(find.byKey(const Key('reconnect-camera')));
    await tester.pumpAndSettle();
    expect(find.text('已断开'), findsOneWidget);
    expect(find.text('视频流已断开'), findsOneWidget);
    expect(find.textContaining('摄像头连接失败'), findsOneWidget);

    controller.setMockSimulateFailure(false);
    await tester.pump();
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(find.text('已连接'), findsOneWidget);

    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
    expect(find.text('远程控制'), findsOneWidget);
  });

  testWidgets('未配置时进入摄像头页提示先配置', (tester) async {
    final controller = await pumpXiaoyaoApp(tester);
    expect(controller.hasConfig, isFalse);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();
    expect(find.text('已断开'), findsOneWidget);
    expect(
      find.textContaining('请先在「连接配置」中配置并保存 Jetson 地址'),
      findsOneWidget,
    );
    expect(
      find.text('未配置（请先在连接配置中填写 Jetson 地址）'),
      findsOneWidget,
    );
  });

  testWidgets('连接配置页在 Mock 强制失败时显示离线与失败提示', (tester) async {
    final settings = deterministicMockSettings();
    final controller = buildController(
      mockSettings: settings,
      initialConfig: sampleConfig,
    );
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('mock-failure-switch')));
    await tester.pumpAndSettle();
    expect(controller.mockSimulateFailure, isTrue);

    await tapVisible(tester, find.byKey(const Key('open-connection-page')));
    await tester.pumpAndSettle();
    expect(find.text('192.168.1.50:8080'), findsOneWidget);

    await tapVisible(tester, find.byKey(const Key('test-connection-button')));
    await tester.pumpAndSettle();
    expect(find.textContaining('连接失败'), findsOneWidget);
    expect(find.text('离线'), findsOneWidget);
    expect(controller.connectionStatus.isOnline, isFalse);
    await dismissSnackBars(tester);

    // 保存新端口后，仍保持离线状态等待重新测试
    await tester.enterText(find.byKey(const Key('port-field')), '9000');
    await tapVisible(tester, find.byKey(const Key('save-config-button')));
    await tester.pumpAndSettle();
    expect(find.text('配置已保存到本机'), findsOneWidget);
    expect(controller.config?.port, 9000);
    expect(controller.connectionStatus.isOnline, isFalse);
    await dismissSnackBars(tester);
  });

  testWidgets('已有配置 A 时测试候选 B 不污染 A', (tester) async {
    final controller = await pumpXiaoyaoApp(
      tester,
      initialConfig: sampleConfig,
    );
    expect(controller.config, sampleConfig);

    await tapVisible(tester, find.byKey(const Key('open-connection-page')));
    await tester.pumpAndSettle();
    expect(find.text('192.168.1.50:8080'), findsOneWidget);

    await tester.enterText(find.byKey(const Key('host-field')), '10.0.0.8');
    await tester.enterText(find.byKey(const Key('port-field')), '9000');
    await tapVisible(tester, find.byKey(const Key('test-connection-button')));
    await tester.pumpAndSettle();
    expect(find.textContaining('连接成功'), findsOneWidget);
    expect(controller.config, sampleConfig);
    expect(controller.connectionStatus.isOnline, isFalse);
    expect(find.text('192.168.1.50:8080'), findsOneWidget);
    await dismissSnackBars(tester);

    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Jetson 地址：192.168.1.50:8080'), findsOneWidget);
    expect(find.text('10.0.0.8:9000'), findsNothing);
  });

  testWidgets('无 SimulationControls 时隐藏 Mock 调试开关', (tester) async {
    final controller = buildController(enableMockControls: false);
    await pumpXiaoyaoApp(tester, controller: controller);
    expect(find.text('Mock 调试：模拟失败'), findsNothing);
    expect(find.text('远程控制'), findsOneWidget);
  });
}
