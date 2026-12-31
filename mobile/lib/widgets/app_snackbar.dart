import 'package:material_ui/material_ui.dart';

/// 统一显示结果提示：
/// - 调用前检查 [context.mounted]；
/// - 清空旧提示队列，避免连续点击时提示排队延迟；
/// - 成功/失败使用不同配色，便于区分。
void showResultSnackBar(
  BuildContext context,
  String message, {
  required bool success,
}) {
  if (!context.mounted) return;
  final messenger = ScaffoldMessenger.maybeOf(context);
  if (messenger == null) return;
  final scheme = Theme.of(context).colorScheme;
  messenger.clearSnackBars();
  messenger.showSnackBar(
    SnackBar(
      behavior: SnackBarBehavior.floating,
      backgroundColor: success ? scheme.inverseSurface : scheme.errorContainer,
      content: Text(
        message,
        style: TextStyle(
          color: success ? scheme.onInverseSurface : scheme.onErrorContainer,
        ),
      ),
    ),
  );
}
