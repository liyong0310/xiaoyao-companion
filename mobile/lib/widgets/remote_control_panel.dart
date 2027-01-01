import 'package:material_ui/material_ui.dart';

import '../domain/remote_command.dart';
import '../state/app_controller.dart';
import 'app_snackbar.dart';

/// 远程控制面板：占位控制按钮，点击后显示加载/成功/失败反馈。
///
/// 「关闭 Jetson 终端」（契约 v1.3 远程关机指令 `shutdown_device`）作为独立危险操作
/// 分组放在普通指令下方，点击后先弹出二次确认对话框，确认后才发送指令。
class RemoteControlPanel extends StatelessWidget {
  const RemoteControlPanel({super.key, required this.controller});

  final AppController controller;

  static const Map<RemoteCommand, IconData> _icons = {
    RemoteCommand.wakeConversation: Icons.record_voice_over_outlined,
    RemoteCommand.stopConversation: Icons.stop_circle_outlined,
    RemoteCommand.playReminder: Icons.notifications_active_outlined,
    RemoteCommand.testAnnouncement: Icons.campaign_outlined,
    RemoteCommand.shutdownDevice: Icons.power_settings_new_outlined,
  };

  /// 普通控制指令（不含需要二次确认的危险操作）。
  static const List<RemoteCommand> _normalCommands = [
    RemoteCommand.wakeConversation,
    RemoteCommand.stopConversation,
    RemoteCommand.playReminder,
    RemoteCommand.testAnnouncement,
  ];

  /// 关机成功后的统一提示（不暴露原始响应/URL/token）。
  static const String shutdownSentMessage = '已发送关机指令，设备将在约 2 秒后离线';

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
                for (final command in _normalCommands)
                  _ControlButton(
                    command: command,
                    icon: _icons[command]!,
                    isRunning: running == command,
                    enabled: running == null,
                    onPressed: () => _run(context, command),
                  ),
              ],
            ),
            const SizedBox(height: 12),
            Divider(height: 1, color: theme.colorScheme.outlineVariant),
            const SizedBox(height: 12),
            Row(
              children: [
                Icon(
                  Icons.warning_amber_rounded,
                  size: 18,
                  color: theme.colorScheme.error,
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    '危险操作：关闭设备主机后需人工重新上电，无法远程开机。',
                    key: const Key('shutdown-warning-text'),
                    style: theme.textTheme.bodySmall?.copyWith(
                      color: theme.colorScheme.error,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            _ShutdownButton(
              isRunning: running == RemoteCommand.shutdownDevice,
              enabled: running == null,
              icon: _icons[RemoteCommand.shutdownDevice]!,
              onPressed: () => _confirmShutdown(context),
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
    if (controller.runningCommand != null) return;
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

  /// 点击「关闭 Jetson 终端」：先弹二次确认；取消不做任何调用，确认才执行。
  Future<void> _confirmShutdown(BuildContext context) async {
    if (controller.runningCommand != null) return;
    final result = await showDialog<CommandResult>(
      context: context,
      barrierDismissible: false,
      builder: (_) => _ShutdownConfirmDialog(
        onConfirm: () => controller.executeCommand(RemoteCommand.shutdownDevice),
      ),
    );
    if (result == null || !context.mounted) return;
    final message = result.success
        ? shutdownSentMessage
        : result.message;
    showResultSnackBar(context, message, success: result.success);
  }
}

/// 关闭 Jetson 终端的二次确认对话框。
///
/// 确认后立即进入发送中状态：确认按钮显示加载并禁用、取消按钮禁用、返回键被拦截，
/// 防止连点重复发送；对话框在请求完成前被销毁时不会再操作 Navigator。
class _ShutdownConfirmDialog extends StatefulWidget {
  const _ShutdownConfirmDialog({required this.onConfirm});

  final Future<CommandResult> Function() onConfirm;

  @override
  State<_ShutdownConfirmDialog> createState() => _ShutdownConfirmDialogState();
}

class _ShutdownConfirmDialogState extends State<_ShutdownConfirmDialog> {
  bool _sending = false;

  Future<void> _confirm() async {
    if (_sending) return;
    setState(() => _sending = true);
    final result = await widget.onConfirm();
    if (!mounted) return;
    Navigator.of(context).pop(result);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return PopScope(
      canPop: !_sending,
      child: AlertDialog(
        key: const Key('shutdown-confirm-dialog'),
        icon: Icon(Icons.power_settings_new, color: scheme.error),
        title: const Text('确认关闭 Jetson 终端？'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('将关闭 Jetson 机器人主机，关机后需人工重新上电，无法远程开机。确定关机？'),
            const SizedBox(height: 8),
            Text(
              '确认后约 2 秒设备将离线，当前连接会断开。',
              style: theme.textTheme.bodySmall,
            ),
          ],
        ),
        actions: [
          TextButton(
            key: const Key('shutdown-cancel'),
            onPressed: _sending ? null : () => Navigator.of(context).pop(),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('shutdown-confirm'),
            style: FilledButton.styleFrom(
              backgroundColor: scheme.error,
              foregroundColor: scheme.onError,
            ),
            onPressed: _sending ? null : _confirm,
            child: _sending
                ? Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      SizedBox(
                        width: 16,
                        height: 16,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: scheme.onError,
                        ),
                      ),
                      const SizedBox(width: 8),
                      const Text('正在发送…'),
                    ],
                  )
                : const Text('确认关机'),
          ),
        ],
      ),
    );
  }
}

class _ShutdownButton extends StatelessWidget {
  const _ShutdownButton({
    required this.isRunning,
    required this.enabled,
    required this.icon,
    required this.onPressed,
  });

  final bool isRunning;
  final bool enabled;
  final IconData icon;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return SizedBox(
      width: double.infinity,
      height: 48,
      child: FilledButton(
        key: const Key('command-shutdownDevice'),
        onPressed: enabled && !isRunning ? onPressed : null,
        style: FilledButton.styleFrom(
          backgroundColor: scheme.error,
          foregroundColor: scheme.onError,
          disabledBackgroundColor: scheme.error.withValues(alpha: 0.38),
          disabledForegroundColor: scheme.onError.withValues(alpha: 0.7),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (isRunning)
              SizedBox(
                width: 18,
                height: 18,
                child: CircularProgressIndicator(
                  strokeWidth: 2,
                  color: scheme.onError,
                ),
              )
            else
              Icon(icon, size: 20),
            const SizedBox(width: 8),
            Text(
              isRunning ? '正在发送关机指令…' : RemoteCommand.shutdownDevice.label,
              style: Theme.of(context).textTheme.labelLarge,
            ),
          ],
        ),
      ),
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
