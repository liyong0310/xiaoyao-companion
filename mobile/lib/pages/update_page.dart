import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../update/app_update_controller.dart';
import '../update/update_settings.dart';
import '../widgets/app_snackbar.dart';

/// 应用更新设置页：当前版本、手动检查更新、自动检查/仅 Wi-Fi 下载开关与更新源地址。
///
/// 非 Android 平台显示「当前平台不支持应用内更新」，不会崩溃。
class UpdatePage extends StatefulWidget {
  const UpdatePage({super.key, required this.controller});

  final AppUpdateController controller;

  @override
  State<UpdatePage> createState() => _UpdatePageState();
}

class _UpdatePageState extends State<UpdatePage> {
  late final TextEditingController _urlController;
  bool _urlEdited = false;

  @override
  void initState() {
    super.initState();
    _urlController = TextEditingController(
      text: widget.controller.settings.manifestUrl,
    );
    unawaited(_initializeAndSyncUrl());
  }

  /// 若页面在 controller.initialize() 完成前打开，加载完成后在用户未编辑的前提下
  /// 回填本地已保存的更新源地址。
  Future<void> _initializeAndSyncUrl() async {
    await widget.controller.initialize();
    if (!mounted || _urlEdited) return;
    final saved = widget.controller.settings.manifestUrl;
    if (_urlController.text != saved) {
      _urlController.text = saved;
    }
  }

  @override
  void dispose() {
    _urlController.dispose();
    super.dispose();
  }

  Future<void> _checkForUpdate() async {
    final result = await widget.controller.checkForUpdate(manual: true);
    if (!mounted) return;
    // 发现新版本时由全局更新弹窗展示详情，不再重复弹 SnackBar。
    if (result.outcome == UpdateCheckOutcome.updateAvailable) return;
    final message = result.message;
    if (message == null) return;
    final success = result.outcome == UpdateCheckOutcome.upToDate;
    showResultSnackBar(context, message, success: success);
  }

  Future<void> _saveManifestUrl() async {
    final error = await widget.controller.setManifestUrl(_urlController.text);
    if (!mounted) return;
    if (error != null) {
      showResultSnackBar(context, error, success: false);
      return;
    }
    _urlEdited = false;
    _urlController.text = widget.controller.settings.manifestUrl;
    showResultSnackBar(context, '更新源地址已保存', success: true);
  }

  Future<void> _resetManifestUrl() async {
    await widget.controller.resetManifestUrl();
    if (!mounted) return;
    _urlEdited = false;
    _urlController.text = widget.controller.settings.manifestUrl;
    showResultSnackBar(context, '已恢复默认更新源地址', success: true);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return ListenableBuilder(
      listenable: widget.controller,
      builder: (context, _) {
        final controller = widget.controller;
        final settings = controller.settings;
        final supported = controller.isSupported;
        final version = controller.currentVersion;
        final busy = controller.isChecking;
        return Scaffold(
          appBar: AppBar(title: const Text('应用更新')),
          body: SafeArea(
            child: ListView(
              padding: const EdgeInsets.all(16),
              children: [
                if (!supported)
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Row(
                        children: [
                          const Icon(Icons.info_outline),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Text(
                              '当前平台不支持应用内更新',
                              key: const Key('update-unsupported-notice'),
                              style: theme.textTheme.bodyMedium,
                            ),
                          ),
                        ],
                      ),
                    ),
                  )
                else
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('当前版本', style: theme.textTheme.titleSmall),
                          const SizedBox(height: 4),
                          Text(
                            version == null
                                ? '版本读取中…'
                                : 'v${version.versionName}（${version.versionCode}）',
                            key: const Key('update-current-version'),
                            style: theme.textTheme.bodyLarge,
                          ),
                        ],
                      ),
                    ),
                  ),
                const SizedBox(height: 16),
                FilledButton.icon(
                  key: const Key('check-update-button'),
                  onPressed: (!supported || busy) ? null : _checkForUpdate,
                  icon: busy
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.system_update_outlined),
                  label: Text(busy ? '检查中…' : '检查更新'),
                ),
                const SizedBox(height: 16),
                Card(
                  child: Column(
                    children: [
                      SwitchListTile(
                        key: const Key('auto-check-switch'),
                        secondary: const Icon(Icons.autorenew),
                        title: const Text('自动检查更新'),
                        subtitle: const Text('启动后检查一次；回到前台且距上次检查超过 6 小时再检查'),
                        value: settings.autoCheck,
                        onChanged: controller.setAutoCheck,
                      ),
                      const Divider(height: 1),
                      SwitchListTile(
                        key: const Key('wifi-only-switch'),
                        secondary: const Icon(Icons.wifi),
                        title: const Text('仅 Wi-Fi 下载'),
                        subtitle: const Text('使用移动网络下载前会先提示确认'),
                        value: settings.wifiOnly,
                        onChanged: controller.setWifiOnly,
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 16),
                Text('更新源地址', style: theme.textTheme.titleMedium),
                const SizedBox(height: 8),
                TextField(
                  key: const Key('manifest-url-field'),
                  controller: _urlController,
                  keyboardType: TextInputType.url,
                  autocorrect: false,
                  onChanged: (_) => _urlEdited = true,
                  decoration: const InputDecoration(
                    labelText: 'latest.json 地址',
                    hintText: defaultUpdateManifestUrl,
                    helperText: '仅允许 https 链接',
                    prefixIcon: Icon(Icons.link),
                  ),
                ),
                const SizedBox(height: 12),
                Row(
                  children: [
                    Expanded(
                      child: FilledButton.icon(
                        key: const Key('save-manifest-url-button'),
                        onPressed: _saveManifestUrl,
                        icon: const Icon(Icons.save_outlined),
                        label: const Text('保存地址'),
                      ),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: OutlinedButton.icon(
                        key: const Key('reset-manifest-url-button'),
                        onPressed: _resetManifestUrl,
                        icon: const Icon(Icons.restart_alt),
                        label: const Text('恢复默认'),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 16),
                Text(
                  '更新包下载完成后会校验 SHA-256，校验通过才会调起系统安装器；'
                  '安装需用户手动确认。应用不会静默安装，也不会自动重试失败的下载。'
                  'iOS/Web 平台不支持应用内更新。',
                  style: theme.textTheme.bodySmall,
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}
