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
              '控制指令发送到当前连接的服务；接口返回 200 仅表示已受理，'
              '设备模式以随后刷新的状态为准。',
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
    Map<String, Object?>? params;
    if (command == RemoteCommand.playReminder) {
      final text = await _askReminderText(context);
      if (text == null || !context.mounted) return;
      params = <String, Object?>{'text': text};
    }
    final result = await controller.executeCommand(command, params: params);
    if (!context.mounted) return;
    showResultSnackBar(context, result.message, success: result.success);
  }

  Future<String?> _askReminderText(BuildContext context) {
    return showDialog<String>(
      context: context,
      builder: (_) => const _ReminderTextDialog(),
    );
  }
}

/// 播放提醒前的文本输入与本地校验（trim 后 1~200 字符）。
class _ReminderTextDialog extends StatefulWidget {
  const _ReminderTextDialog();

  @override
  State<_ReminderTextDialog> createState() => _ReminderTextDialogState();
}

class _ReminderTextDialogState extends State<_ReminderTextDialog> {
  final GlobalKey<FormState> _formKey = GlobalKey<FormState>();
  final TextEditingController _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  String? _validate(String? value) {
    final text = (value ?? '').trim();
    if (text.isEmpty) return '提醒内容不能为空';
    if (text.runes.length > 200) return '提醒内容不能超过 200 个字符';
    return null;
  }

  void _submit() {
    if (!(_formKey.currentState?.validate() ?? false)) return;
    Navigator.of(context).pop(_controller.text.trim());
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('播放提醒'),
      content: Form(
        key: _formKey,
        child: TextFormField(
          key: const Key('reminder-text-field'),
          controller: _controller,
          autofocus: true,
          minLines: 1,
          maxLines: 3,
          decoration: const InputDecoration(
            labelText: '提醒内容',
            helperText: '发送前去除首尾空白，长度 1~200 个字符',
          ),
          validator: _validate,
        ),
      ),
      actions: [
        TextButton(
          key: const Key('reminder-cancel'),
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('取消'),
        ),
        FilledButton(
          key: const Key('reminder-confirm'),
          onPressed: _submit,
          child: const Text('播放提醒'),
        ),
      ],
    );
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
