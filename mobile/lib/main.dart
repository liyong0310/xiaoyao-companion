import 'package:material_ui/material_ui.dart';

void main() {
  runApp(const XiaoyaoApp());
}

/// 陪伴机器人「小遥」手机端占位应用。
///
/// 当前仅包含一个占位首页，后续在此接入远程控制与摄像头监控功能。
class XiaoyaoApp extends StatelessWidget {
  const XiaoyaoApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: '小遥',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        colorScheme: ColorScheme.fromSeed(seedColor: Colors.teal),
      ),
      home: const HomePage(),
    );
  }
}

/// 占位首页。
class HomePage extends StatelessWidget {
  const HomePage({super.key});

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('小遥'),
      ),
      body: const Center(
        child: Padding(
          padding: EdgeInsets.all(24),
          child: Text(
            '陪伴机器人「小遥」手机端占位首页，\n远程控制与摄像头监控功能开发中。',
            textAlign: TextAlign.center,
          ),
        ),
      ),
    );
  }
}
