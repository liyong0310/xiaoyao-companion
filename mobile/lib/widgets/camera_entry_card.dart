import 'package:material_ui/material_ui.dart';

import '../pages/camera_page.dart';
import '../state/app_controller.dart';

/// 首页进入摄像头监控页的入口卡片。
class CameraEntryCard extends StatelessWidget {
  const CameraEntryCard({super.key, required this.controller});

  final AppController controller;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Card(
      child: ListTile(
        key: const Key('open-camera-page'),
        contentPadding: const EdgeInsets.symmetric(
          horizontal: 16,
          vertical: 8,
        ),
        leading: CircleAvatar(
          backgroundColor: theme.colorScheme.primaryContainer,
          child: Icon(
            Icons.videocam_outlined,
            color: theme.colorScheme.onPrimaryContainer,
          ),
        ),
        title: const Text('摄像头监控'),
        subtitle: Text(
          controller.hasConfig
              ? '查看 Jetson 摄像头视频流（Mock 占位），点击进入'
              : '请先配置 Jetson 地址，点击进入',
        ),
        trailing: const Icon(Icons.chevron_right),
        onTap: () => Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => CameraPage(controller: controller),
          ),
        ),
      ),
    );
  }
}
