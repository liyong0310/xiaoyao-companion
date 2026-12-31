import 'package:material_ui/material_ui.dart';

import '../domain/remote_command.dart';
import '../state/app_controller.dart';
import 'app_snackbar.dart';

/// 远程控制面板：占位控制按钮，点击后显示加载/成功/失败反馈。
class RemoteControlPanel extends StatelessWidget {
  const RemoteControlPanel({super.key, required this.controller});

  final AppController controller;

  static const Map<RemoteCommand, IconData> _icons = {
    RemoteCommand.wakeConversation: Icons.record_voice_over_outlined,
    RemoteCommand.stopConversation: Icons.stop_circle_outlined,
    RemoteCommand.playReminder: Icons.notifications_active_outlined,
    RemoteCommand.testAnnouncement: Icons.campaign_outlined,
  };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final running = controller.runningCommand;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.settings_remote, color: theme.colorScheme.primary),
                const SizedBox(width: 8),
                Expanded(
                  child: Text('远程控制', style: theme.textTheme.titleMedium),
                ),
              ],
            ),
            const SizedBox(height: 4),
            Text(
              '当前为 Mock 模拟实现，后续可替换为真实 HTTP/MQTT 接口。',
              style: theme.textTheme.bodySmall,
            ),
            const SizedBox(height: 12),
            GridView.count(
              crossAxisCount: 2,
              shrinkWrap: true,
              physics: const NeverScrollableScrollPhysics(),
              mainAxisSpacing: 8,
              crossAxisSpacing: 8,
              childAspectRatio: 1.9,
              children: [
                for (final command in RemoteCommand.values)
                  _ControlButton(
                    command: command,
                    icon: _icons[command]!,
                    isRunning: running == command,
                    enabled: running == null,
                    onPressed: () => _run(context, command),
                  ),
              ],
            ),
            if (running != null) ...[
              const SizedBox(height: 12),
              Row(
                children: [
                  const SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      '正在执行：${running.label}…',
                      key: const Key('running-command-hint'),
                      style: theme.textTheme.bodySmall,
                    ),
                  ),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }

  Future<void> _run(BuildContext context, RemoteCommand command) async {
    final result = await controller.executeCommand(command);
    if (!context.mounted) return;
    showResultSnackBar(context, result.message, success: result.success);
  }
}

class _ControlButton extends StatelessWidget {
  const _ControlButton({
    required this.command,
    required this.icon,
    required this.isRunning,
    required this.enabled,
    required this.onPressed,
  });

  final RemoteCommand command;
  final IconData icon;
  final bool isRunning;
  final bool enabled;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return FilledButton.tonal(
      key: Key('command-${command.name}'),
      onPressed: enabled && !isRunning ? onPressed : null,
      style: FilledButton.styleFrom(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 10),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (isRunning)
            const SizedBox(
              width: 20,
              height: 20,
              child: CircularProgressIndicator(strokeWidth: 2),
            )
          else
            Icon(icon, size: 20),
          const SizedBox(height: 4),
          Text(
            command.label,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.labelMedium,
          ),
        ],
      ),
    );
  }
}
