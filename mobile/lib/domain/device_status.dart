/// 设备当前模式（Mock 数据模型，字段待与 Jetson 端协议对齐）。
enum DeviceMode {
  idle('待机'),
  listening('监听中'),
  chatting('对话中'),
  reminder('提醒播报中');

  const DeviceMode(this.label);

  final String label;
}

/// 设备状态卡片所需的设备快照。
class DeviceStatus {
  const DeviceStatus({
    required this.online,
    required this.mode,
    required this.microphoneReady,
    required this.cameraReady,
    required this.speakerReady,
    required this.firmwareVersion,
    required this.updatedAt,
  });

  final bool online;
  final DeviceMode mode;
  final bool microphoneReady;
  final bool cameraReady;
  final bool speakerReady;
  final String firmwareVersion;
  final DateTime updatedAt;

  String get microphoneLabel => microphoneReady ? '正常' : '异常';
  String get cameraLabel => cameraReady ? '正常' : '异常';
  String get speakerLabel => speakerReady ? '正常' : '异常';
}
