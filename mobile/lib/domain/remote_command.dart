/// 远程控制面板上的指令占位。
enum RemoteCommand {
  wakeConversation('唤醒并开始对话', '唤醒设备并进入语音对话'),
  stopConversation('停止对话', '结束设备当前的语音对话'),
  playReminder('播放提醒', '播放一条用药提醒语音（占位）'),
  testAnnouncement('播报测试', '播放测试语音，检查喇叭是否正常'),
  shutdownDevice('关闭 Jetson 终端', '关闭机器人主机（Jetson），关机后需人工重新上电');

  const RemoteCommand(this.label, this.description);

  final String label;
  final String description;
}

/// 指令执行结果。
class CommandResult {
  const CommandResult({required this.success, required this.message});

  final bool success;
  final String message;
}
