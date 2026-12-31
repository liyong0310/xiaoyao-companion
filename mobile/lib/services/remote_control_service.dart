import '../models/camera_stream_info.dart';
import '../models/connection_status.dart';
import '../models/device_status.dart';
import '../models/jetson_config.dart';
import '../models/remote_command.dart';

/// 远程控制服务抽象。
///
/// 第一阶段由 [MockRemoteControlService] 实现；后续接入真实 HTTP / MQTT 时，
/// 只需新增实现类并通过 [RemoteControlServiceFactory] 注入，UI 与控制器无需改动。
abstract class RemoteControlService {
  /// 测试与指定配置的连通性。
  Future<ConnectionResult> testConnection(JetsonConfig config);

  /// 执行一条远程控制指令。
  Future<CommandResult> executeCommand(RemoteCommand command);

  /// 拉取设备状态快照。
  Future<DeviceStatus> fetchDeviceStatus();

  /// 建立摄像头视频流连接（返回地址与鉴权参数占位，不负责真正播放）。
  Future<CameraStreamInfo> connectCamera();

  void dispose();
}

/// 根据连接配置创建服务实例的工厂。
typedef RemoteControlServiceFactory =
    RemoteControlService Function(JetsonConfig config);

/// 服务层异常（带用户可读消息）。
class RemoteServiceException implements Exception {
  const RemoteServiceException(this.message);

  final String message;

  @override
  String toString() => message;
}
