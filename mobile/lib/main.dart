import 'package:material_ui/material_ui.dart';
import 'package:path_provider/path_provider.dart';

import 'config/config_store.dart';
import 'pages/home_page.dart';
import 'services/http_remote_control_service.dart';
import 'services/mock_remote_control_service.dart';
import 'state/app_controller.dart';
import 'theme/app_theme.dart';

/// 服务实现开关：默认使用真实 HTTP 服务（接口契约 v1.0）。
///
/// 需要 Mock 调试能力时以编译参数启用：
/// `flutter run --dart-define=XIAOYAO_USE_MOCK_SERVICE=true`
const bool useMockRemoteControlService = bool.fromEnvironment(
  'XIAOYAO_USE_MOCK_SERVICE',
  defaultValue: false,
);

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final mockSettings = useMockRemoteControlService ? MockSettings() : null;
  final controller = AppController(
    configStore: FileConfigStore(
      directoryProvider: getApplicationSupportDirectory,
    ),
    serviceFactory: (config) => useMockRemoteControlService
        ? MockRemoteControlService(config: config, settings: mockSettings!)
        : HttpRemoteControlService(config: config),
    // 真实 HTTP 服务阶段不注入 Mock 调试开关，首页自动隐藏「Mock 调试」卡片。
    simulationControls: mockSettings,
  );
  await controller.initialize();
  runApp(XiaoyaoApp(controller: controller));
}

/// 陪伴机器人「小遥」手机端应用。
///
/// 通过 [WidgetsBindingObserver] 监听前后台切换：应用进入后台/非活跃状态时暂停
/// [PollingControl] 后台轮询，回到前台恢复，避免后台持续请求。
class XiaoyaoApp extends StatefulWidget {
  const XiaoyaoApp({super.key, required this.controller});

  final AppController controller;

  @override
  State<XiaoyaoApp> createState() => _XiaoyaoAppState();
}

class _XiaoyaoAppState extends State<XiaoyaoApp> with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    widget.controller.setPollingPaused(state != AppLifecycleState.resumed);
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: '小遥',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.light,
      home: HomePage(controller: widget.controller),
    );
  }
}
