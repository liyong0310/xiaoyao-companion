import 'package:material_ui/material_ui.dart';

import '../state/app_controller.dart';

/// Mock 调试卡片：通过开关模拟连接/指令失败，便于验证异常反馈。
class MockDebugCard extends StatelessWidget {
  const MockDebugCard({super.key, required this.controller});

  final AppController controller;

  @override
  Widget build(BuildContext context) {
    if (!controller.isMockSimulationAvailable) return const SizedBox.shrink();
    final theme = Theme.of(context);
    return Card(
      child: SwitchListTile(
        key: const Key('mock-failure-switch'),
        secondary: const Icon(Icons.science_outlined),
        title: const Text('Mock 调试：模拟失败'),
        subtitle: Text(
          '开启后连接、控制指令、摄像头与状态刷新都会失败，用于验证异常反馈。',
          style: theme.textTheme.bodySmall,
        ),
        value: controller.mockSimulateFailure,
        onChanged: controller.setMockSimulateFailure,
      ),
    );
  }
}
