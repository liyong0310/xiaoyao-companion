import 'package:material_ui/material_ui.dart';

import '../update/app_update_controller.dart';
import '../update/update_format.dart';
import '../update/update_manifest.dart';

/// 监听更新控制器并负责全局弹窗/SnackBar：
/// - 发现新版本时弹出更新对话框（更新页手动检查或启动/回前台自动检查均走这里）；
/// - 展示控制器发出的一次性提示（如已打开系统安装器、等待安装权限）；
/// - 安装权限引导弹窗。
class UpdatePromptHost extends StatefulWidget {
  const UpdatePromptHost({
    super.key,
    required this.controller,
    required this.child,
  });

  final AppUpdateController controller;
  final Widget child;

  @override
  State<UpdatePromptHost> createState() => _UpdatePromptHostState();
}

class _UpdatePromptHostState extends State<UpdatePromptHost> {
  bool _dialogOpen = false;
  int _lastNoticeSeq = 0;

  @override
  void initState() {
    super.initState();
    widget.controller.addListener(_onControllerChanged);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _maybeOpenPrompt();
    });
  }

  @override
  void didUpdateWidget(covariant UpdatePromptHost oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onControllerChanged);
      widget.controller.addListener(_onControllerChanged);
      _maybeOpenPrompt();
    }
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onControllerChanged);
    super.dispose();
  }

  void _onControllerChanged() {
    final notice = widget.controller.takeNotice();
    if (notice != null && notice.sequence != _lastNoticeSeq) {
      _lastNoticeSeq = notice.sequence;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        final messenger = ScaffoldMessenger.maybeOf(context);
        if (messenger == null) return;
        // 安装引导等重要提示立即展示，避免排队在旧提示之后。
        messenger.clearSnackBars();
        messenger.showSnackBar(SnackBar(content: Text(notice.message)));
      });
    }
    _maybeOpenPrompt();
  }

  void _maybeOpenPrompt() {
    if (!mounted || _dialogOpen) return;
    final manifest = widget.controller.promptManifest;
    if (manifest == null) return;
    _dialogOpen = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) {
        _dialogOpen = false;
        return;
      }
      if (widget.controller.promptManifest != manifest) {
        _dialogOpen = false;
        return;
      }
      _presentUpdateDialog(manifest);
    });
  }

  Future<void> _presentUpdateDialog(UpdateManifest manifest) async {
    final result = await showDialog<bool>(
      context: context,
      useRootNavigator: true,
      barrierDismissible: false,
      builder: (_) =>
          UpdateDialog(controller: widget.controller, manifest: manifest),
    );
    if (!mounted) {
      _dialogOpen = false;
      return;
    }
    _dialogOpen = false;
    widget.controller.dismissPrompt();
    if (result == true) {
      await _handleInstallResult();
    } else {
      widget.controller.clearDownloadState();
    }
  }

  Future<void> _handleInstallResult() async {
    final outcome = await widget.controller.installDownloaded();
    if (!mounted) return;
    switch (outcome) {
      case InstallOutcome.launched:
        // 控制器已发出「已打开系统安装器」提示，由监听统一展示。
        break;
      case InstallOutcome.needsPermission:
        await _showPermissionDialog();
      case InstallOutcome.failed:
        _showSnackBar('无法启动系统安装器，请稍后重试');
      case InstallOutcome.unsupported:
        _showSnackBar('当前平台不支持应用内更新');
    }
  }

  void _showSnackBar(String message) {
    ScaffoldMessenger.maybeOf(context)
        ?.showSnackBar(SnackBar(content: Text(message)));
  }

  Future<void> _showPermissionDialog() async {
    final goSettings = await showDialog<bool>(
      context: context,
      useRootNavigator: true,
      barrierDismissible: false,
      builder: (dialogContext) => AlertDialog(
        key: const Key('update-permission-dialog'),
        title: const Text('需要安装权限'),
        content: const Text(
          '系统需要允许「小遥」安装未知来源应用，才能继续安装更新。'
          '点击「去设置」开启权限后返回应用，将自动继续安装。',
        ),
        actions: [
          TextButton(
            key: const Key('update-permission-cancel'),
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('update-permission-settings'),
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('去设置'),
          ),
        ],
      ),
    );
    if (!mounted) return;
    if (goSettings == true) {
      final opened = await widget.controller.openInstallPermissionSettings();
      if (!mounted) return;
      if (!opened) {
        _showSnackBar('无法打开系统设置，请手动允许安装未知应用');
      }
    } else {
      widget.controller.abandonPendingInstall();
    }
  }

  @override
  Widget build(BuildContext context) => widget.child;
}

/// 发现新版本 / 下载进度 / 失败重试 / 移动网络确认的统一弹窗。
class UpdateDialog extends StatefulWidget {
  const UpdateDialog({
    super.key,
    required this.controller,
    required this.manifest,
  });

  final AppUpdateController controller;
  final UpdateManifest manifest;

  @override
  State<UpdateDialog> createState() => _UpdateDialogState();
}

class _UpdateDialogState extends State<UpdateDialog> {
  bool _mobileConfirm = false;
  bool _allowMobile = false;
  bool _starting = false;
  bool _closing = false;

  @override
  void initState() {
    super.initState();
    widget.controller.addListener(_onControllerChanged);
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onControllerChanged);
    super.dispose();
  }

  void _onControllerChanged() {
    if (!mounted) return;
    if (widget.controller.downloadPhase == DownloadPhase.ready && !_closing) {
      _closing = true;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) Navigator.of(context).pop(true);
      });
    }
  }

  Future<void> _startDownload({bool allowMobile = false}) async {
    if (_starting) return;
    setState(() => _starting = true);
    final outcome = await widget.controller.startDownload(
      allowMobile: allowMobile,
    );
    if (!mounted) return;
    setState(() {
      _starting = false;
      if (outcome == DownloadStartOutcome.needsMobileConfirm) {
        _mobileConfirm = true;
      } else {
        _mobileConfirm = false;
      }
    });
    switch (outcome) {
      case DownloadStartOutcome.started:
      case DownloadStartOutcome.needsMobileConfirm:
      case DownloadStartOutcome.busy:
        break;
      case DownloadStartOutcome.unsupported:
        _showSnackBar('当前平台不支持应用内更新');
      case DownloadStartOutcome.unavailable:
        _showSnackBar('当前没有可下载的更新');
    }
  }

  Future<void> _continueOnMobile() async {
    _allowMobile = true;
    setState(() => _mobileConfirm = false);
    await _startDownload(allowMobile: true);
  }

  void _showSnackBar(String message) {
    ScaffoldMessenger.maybeOf(context)
        ?.showSnackBar(SnackBar(content: Text(message)));
  }

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    return ListenableBuilder(
      listenable: controller,
      builder: (context, _) {
        final phase = controller.downloadPhase;
        return AlertDialog(
          key: const Key('update-dialog'),
          title: Text('发现新版本 v${widget.manifest.versionName}'),
          content: SingleChildScrollView(child: _buildContent(context, phase)),
          actions: _buildActions(context, phase),
        );
      },
    );
  }

  Widget _buildContent(BuildContext context, DownloadPhase phase) {
    final theme = Theme.of(context);
    final controller = widget.controller;
    final manifest = widget.manifest;

    if (_mobileConfirm) {
      return Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '当前正在使用移动网络，已开启「仅 Wi-Fi 下载」。'
            '是否继续使用移动网络下载更新（约 ${formatBytes(manifest.size)}）？',
          ),
          const SizedBox(height: 8),
          Text(
            '可在「应用更新」设置页关闭「仅 Wi-Fi 下载」，或切换到 Wi-Fi 后重试。',
            style: theme.textTheme.bodySmall,
          ),
        ],
      );
    }

    switch (phase) {
      case DownloadPhase.idle:
        return Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('新版本：v${manifest.versionName}'),
            const SizedBox(height: 4),
            Text('更新包大小：${formatBytes(manifest.size)}'),
            const SizedBox(height: 12),
            Text('更新说明', style: theme.textTheme.titleSmall),
            const SizedBox(height: 4),
            Text(_notesText(manifest), key: const Key('update-release-notes')),
            const SizedBox(height: 12),
            Text(
              '下载完成后将校验 SHA-256，并通过系统安装器安装。',
              style: theme.textTheme.bodySmall,
            ),
          ],
        );
      case DownloadPhase.downloading:
        final percent = downloadPercent(
          controller.receivedBytes,
          controller.totalBytes,
        );
        return Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('正在下载更新包…'),
            const SizedBox(height: 12),
            LinearProgressIndicator(value: controller.downloadProgress),
            const SizedBox(height: 8),
            Text(
              controller.totalBytes > 0
                  ? '$percent%  ${formatBytes(controller.receivedBytes)} / ${formatBytes(controller.totalBytes)}'
                  : '已下载 ${formatBytes(controller.receivedBytes)}',
              key: const Key('update-download-progress-text'),
            ),
            const SizedBox(height: 8),
            Text('下载期间请保持应用在前台。', style: theme.textTheme.bodySmall),
          ],
        );
      case DownloadPhase.verifying:
        return const Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('正在校验更新包（SHA-256）…'),
            SizedBox(height: 12),
            LinearProgressIndicator(),
          ],
        );
      case DownloadPhase.failed:
        return Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              controller.downloadError ?? '下载失败，请重试',
              key: const Key('update-download-error'),
              style: TextStyle(color: theme.colorScheme.error),
            ),
            const SizedBox(height: 8),
            Text('未完成的文件已清理，可点击「重试」重新下载。', style: theme.textTheme.bodySmall),
          ],
        );
      case DownloadPhase.cancelled:
        return const Text('已取消下载，未完成的文件已清理。');
      case DownloadPhase.ready:
        return const Text('下载并校验完成，正在打开系统安装器…');
    }
  }

  String _notesText(UpdateManifest manifest) {
    final truncated = truncateReleaseNotes(manifest.releaseNotes);
    return truncated.isEmpty ? '暂无更新说明' : truncated;
  }

  List<Widget> _buildActions(BuildContext context, DownloadPhase phase) {
    if (_mobileConfirm) {
      return [
        TextButton(
          key: const Key('update-mobile-cancel'),
          onPressed: () => Navigator.of(context).pop(false),
          child: const Text('取消'),
        ),
        FilledButton(
          key: const Key('update-mobile-continue'),
          onPressed: _starting ? null : _continueOnMobile,
          child: const Text('继续下载'),
        ),
      ];
    }

    switch (phase) {
      case DownloadPhase.idle:
        return [
          TextButton(
            key: const Key('update-later'),
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('稍后'),
          ),
          FilledButton(
            key: const Key('update-download'),
            onPressed: _starting ? null : _startDownload,
            child: const Text('下载更新'),
          ),
        ];
      case DownloadPhase.downloading:
      case DownloadPhase.verifying:
        return [
          TextButton(
            key: const Key('update-cancel-download'),
            onPressed: widget.controller.cancelDownload,
            child: const Text('取消'),
          ),
        ];
      case DownloadPhase.failed:
        return [
          TextButton(
            key: const Key('update-failed-close'),
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('update-retry'),
            onPressed: _starting
                ? null
                : () => _startDownload(allowMobile: _allowMobile),
            child: const Text('重试'),
          ),
        ];
      case DownloadPhase.cancelled:
        return [
          TextButton(
            key: const Key('update-cancelled-close'),
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('关闭'),
          ),
          FilledButton(
            key: const Key('update-redownload'),
            onPressed: _starting
                ? null
                : () => _startDownload(allowMobile: _allowMobile),
            child: const Text('重新下载'),
          ),
        ];
      case DownloadPhase.ready:
        return const <Widget>[];
    }
  }
}
