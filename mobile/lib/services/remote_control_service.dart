import '../domain/camera_stream_info.dart';
import '../domain/connection_status.dart';
import '../domain/device_status.dart';
import '../domain/jetson_config.dart';
import '../domain/remote_command.dart';

/// 远程控制服务抽象。
///
/// 第一阶段由 `MockRemoteControlService` 实现；后续接入真实 HTTP / MQTT 时，
/// 只需新增实现类并通过 [RemoteControlServiceFactory] 注入，UI 与控制器无需改动。
abstract class RemoteControlService {
  /// 测试当前服务实例所绑定配置的连通性（配置由工厂注入，不再重复传参）。
  Future<ConnectionResult> testConnection();

  /// 执行一条远程控制指令；[params] 预留后续提醒文本/ID 等可选载荷。
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  });

  /// 拉取设备状态快照。
  Future<DeviceStatus> fetchDeviceStatus();

  /// 预留：真实 MQTT / WebSocket 服务的连接状态推送流（Mock 为空流）。
  Stream<ConnectionStatus> get connectionStatusStream;

  /// 预留：真实服务的设备状态推送流（Mock 为空流）。
  Stream<DeviceStatus> get deviceStatusStream;

  /// 建立摄像头视频流连接。
  ///
  /// 真实 HTTP 服务（契约 v1.2）：在超时内等待 200 与首帧 JPEG 后返回
  /// [CameraStreamInfo]，并通过其 `frameStream` 持续推送后续完整 JPEG 帧；
  /// 握手失败抛出带 `code` 的 [RemoteServiceException]（`unavailable` / `busy` /
  /// `unauthorized` 等）。Mock 服务返回占位信息（`frameStream == null`）。
  Future<CameraStreamInfo> connectCamera();

  /// 释放摄像头视频流连接（关闭流请求与底层连接；Mock 为空操作）。
  Future<void> disconnectCamera();

  void dispose();
}

/// 根据连接配置创建服务实例的工厂。
typedef RemoteControlServiceFactory =
    RemoteControlService Function(JetsonConfig config);

/// 可选能力：支持暂停/恢复后台轮询的服务实现（如 [HttpRemoteControlService]）。
///
/// 应用进入后台时可暂停轮询以节省电量与流量；Mock 等非轮询实现无需实现本接口。
abstract interface class PollingControl {
  /// 暂停后台轮询（取消定时器，忽略在途结果）。
  void pausePolling();

  /// 恢复后台轮询（重新启动定时器；重复调用幂等）。
  void resumePolling();
}

/// 服务层异常（带用户可读消息）。
///
/// 只有本异常的 [message] 可以展示到 UI；其他底层异常由调用方映射为通用脱敏提示。
/// [code] 为可选的契约错误码（如 `unavailable` 表示摄像头未接入），供界面区分子状态。
class RemoteServiceException implements Exception {
  const RemoteServiceException(this.message, {this.code});

  final String message;
  final String? code;

  @override
  String toString() => message;
}
