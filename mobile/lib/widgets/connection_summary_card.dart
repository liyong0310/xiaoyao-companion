import 'package:material_ui/material_ui.dart';

import '../domain/jetson_config.dart';
import '../pages/connection_page.dart';
import '../state/app_controller.dart';
import 'app_snackbar.dart';
import 'connection_status_badge.dart';

/// 首页连接状态卡片：显示地址与在线状态，提供测试连接与进入配置入口。
class ConnectionSummaryCard extends StatelessWidget {
  const ConnectionSummaryCard({super.key, required this.controller});

  final AppController controller;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final config = controller.config;
    final status = controller.connectionStatus;
    final connecting = status.isConnecting;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.router_outlined, color: theme.colorScheme.primary),
                const SizedBox(width: 8),
                Expanded(
                  child: Text('连接状态', style: theme.textTheme.titleMedium),
                ),
                ConnectionStatusBadge(status: status),
              ],
            ),
            const SizedBox(height: 12),
            Text(
              config == null
                  ? '尚未配置 Jetson 地址'
                  : 'Jetson 地址：${config.displayAddress}',
              key: const Key('connection-address'),
              style: theme.textTheme.bodyLarge,
            ),
            if (controller.lastError != null) ...[
              const SizedBox(height: 6),
              Text(
                controller.lastError!,
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ],
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: FilledButton.icon(
                    key: const Key('home-test-connection'),
                    onPressed: connecting || config == null
                        ? null
                        : () => _testConnection(context, config),
                    icon: connecting
                        ? const SizedBox(
                            width: 16,
                            height: 16,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          )
                        : const Icon(Icons.lan_outlined),
                    label: Text(connecting ? '连接中…' : '测试连接'),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: OutlinedButton.icon(
                    key: const Key('home-open-connection'),
                    onPressed: () => Navigator.of(context).push(
                      MaterialPageRoute<void>(
                        builder: (_) => ConnectionPage(controller: controller),
                      ),
                    ),
                    icon: const Icon(Icons.tune),
                    label: const Text('连接配置'),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _testConnection(
    BuildContext context,
    JetsonConfig config,
  ) async {
    final result = await controller.testConnection(config);
    if (!context.mounted) return;
    showResultSnackBar(context, result.message, success: result.success);
  }
}
