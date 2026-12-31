import 'package:material_ui/material_ui.dart';

import '../state/app_controller.dart';
import 'app_snackbar.dart';

/// 设备状态卡片：在线状态、当前模式、麦克风/摄像头/扬声器等（Mock 数据，可刷新）。
class DeviceStatusCard extends StatelessWidget {
  const DeviceStatusCard({super.key, required this.controller});

  final AppController controller;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final status = controller.deviceStatus;
    final refreshing = controller.refreshingStatus;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.memory, color: theme.colorScheme.primary),
                const SizedBox(width: 8),
                Expanded(
                  child: Text('设备状态', style: theme.textTheme.titleMedium),
                ),
                IconButton(
                  key: const Key('refresh-device-status'),
                  tooltip: '刷新设备状态',
                  onPressed: refreshing ? null : () => _refresh(context),
                  icon: refreshing
                      ? const SizedBox(
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.refresh),
                ),
              ],
            ),
            if (status == null)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 8),
                child: Text(
                  controller.hasConfig
                      ? '暂无设备状态，点击右上角刷新或先测试连接。'
                      : '请先在「连接配置」中配置 Jetson 地址。',
                  style: theme.textTheme.bodyMedium,
                ),
              )
            else ...[
              _StatusRow(
                label: '在线状态',
                value: status.online ? '在线' : '离线',
                good: status.online,
              ),
              _StatusRow(label: '当前模式', value: status.mode.label),
              _StatusRow(
                label: '麦克风',
                value: status.microphoneLabel,
                good: status.microphoneReady,
              ),
              _StatusRow(
                label: '摄像头',
                value: status.cameraLabel,
                good: status.cameraReady,
              ),
              _StatusRow(
                label: '扬声器',
                value: status.speakerLabel,
                good: status.speakerReady,
              ),
              const Divider(height: 20),
              _StatusRow(label: '固件版本', value: status.firmwareVersion),
              _StatusRow(label: '更新时间', value: _formatTime(status.updatedAt)),
            ],
          ],
        ),
      ),
    );
  }

  Future<void> _refresh(BuildContext context) async {
    final status = await controller.refreshDeviceStatus();
    if (!context.mounted) return;
    if (status == null) {
      showResultSnackBar(
        context,
        controller.lastError ?? '刷新设备状态失败',
        success: false,
      );
    } else {
      showResultSnackBar(context, '设备状态已刷新', success: true);
    }
  }

  static String _formatTime(DateTime time) {
    String two(int value) => value.toString().padLeft(2, '0');
    return '${two(time.hour)}:${two(time.minute)}:${two(time.second)}';
  }
}

class _StatusRow extends StatelessWidget {
  const _StatusRow({required this.label, required this.value, this.good});

  final String label;
  final String value;
  final bool? good;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final valueColor = switch (good) {
      true => Colors.green.shade700,
      false => theme.colorScheme.error,
      null => theme.colorScheme.onSurface,
    };
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          Text(label, style: theme.textTheme.bodyMedium),
          const Spacer(),
          Text(
            value,
            style: theme.textTheme.bodyMedium?.copyWith(
              color: valueColor,
              fontWeight: FontWeight.w500,
            ),
          ),
        ],
      ),
    );
  }
}
