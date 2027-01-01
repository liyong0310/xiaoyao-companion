import 'package:material_ui/material_ui.dart';

import '../state/app_controller.dart';
import '../update/app_update_controller.dart';
import '../widgets/app_snackbar.dart';
import '../widgets/camera_entry_card.dart';
import '../widgets/connection_summary_card.dart';
import '../widgets/device_status_card.dart';
import '../widgets/mock_debug_card.dart';
import '../widgets/remote_control_panel.dart';
import 'connection_page.dart';
import 'update_page.dart';

/// 首页：连接状态、设备状态、远程控制面板与摄像头监控入口。
class HomePage extends StatelessWidget {
  const HomePage({super.key, required this.controller, this.updateController});

  final AppController controller;
  final AppUpdateController? updateController;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: controller,
      builder: (context, _) {
        return Scaffold(
          appBar: AppBar(
            title: const Row(
              children: [
                Icon(Icons.favorite_outline),
                SizedBox(width: 8),
                Text('小遥'),
              ],
            ),
            actions: [
              if (updateController != null)
                IconButton(
                  key: const Key('open-update-page'),
                  tooltip: '应用更新',
                  icon: const Icon(Icons.system_update_outlined),
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => UpdatePage(controller: updateController!),
                    ),
                  ),
                ),
              IconButton(
                key: const Key('open-connection-page'),
                tooltip: '连接配置',
                icon: const Icon(Icons.settings_outlined),
                onPressed: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (_) => ConnectionPage(controller: controller),
                  ),
                ),
              ),
            ],
          ),
          body: RefreshIndicator(
            onRefresh: () async {
              final status = await controller.refreshDeviceStatus();
              if (!context.mounted) return;
              if (status == null) {
                showResultSnackBar(
                  context,
                  controller.lastError ?? '刷新设备状态失败',
                  success: false,
                );
              }
            },
            child: ListView(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
              children: [
                ConnectionSummaryCard(controller: controller),
                const SizedBox(height: 12),
                DeviceStatusCard(controller: controller),
                const SizedBox(height: 12),
                RemoteControlPanel(controller: controller),
                const SizedBox(height: 12),
                CameraEntryCard(controller: controller),
                const SizedBox(height: 12),
                MockDebugCard(controller: controller),
              ],
            ),
          ),
        );
      },
    );
  }
}
