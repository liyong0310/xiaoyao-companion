import 'package:material_ui/material_ui.dart';
import 'package:path_provider/path_provider.dart';

import 'config/config_store.dart';
import 'pages/home_page.dart';
import 'services/mock_remote_control_service.dart';
import 'state/app_controller.dart';
import 'theme/app_theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final mockSettings = MockSettings();
  final controller = AppController(
    configStore: FileConfigStore(
      directoryProvider: getApplicationSupportDirectory,
    ),
    serviceFactory: (config) =>
        MockRemoteControlService(config: config, settings: mockSettings),
    simulationControls: mockSettings,
  );
  await controller.initialize();
  runApp(XiaoyaoApp(controller: controller));
}

/// 陪伴机器人「小遥」手机端应用。
class XiaoyaoApp extends StatelessWidget {
  const XiaoyaoApp({super.key, required this.controller});

  final AppController controller;

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: '小遥',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.light,
      home: HomePage(controller: controller),
    );
  }
}
