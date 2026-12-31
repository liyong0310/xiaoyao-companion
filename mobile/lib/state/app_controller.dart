import 'package:flutter/foundation.dart';

import '../config/config_store.dart';
import '../models/camera_stream_info.dart';
import '../models/connection_status.dart';
import '../models/device_status.dart';
import '../models/jetson_config.dart';
import '../models/remote_command.dart';
import '../services/mock_remote_control_service.dart';
import '../services/remote_control_service.dart';

/// 应用级状态控制器：负责配置、连接状态、设备状态与指令执行，UI 通过 [ListenableBuilder] 监听。
class AppController extends ChangeNotifier {
  AppController({
    required this.configStore,
    required this.serviceFactory,
    this.mockSettings,
  });

  final ConfigStore configStore;
  final RemoteControlServiceFactory serviceFactory;

  /// Mock 调试设置；真实服务阶段可传 null，界面将隐藏 Mock 调试开关。
  final MockSettings? mockSettings;

  JetsonConfig? _config;
  RemoteControlService? _service;
  ConnectionStatus _connectionStatus = ConnectionStatus.offline;
  DeviceStatus? _deviceStatus;
  RemoteCommand? _runningCommand;
  bool _refreshingStatus = false;
  String? _lastError;
  bool _initialized = false;

  JetsonConfig? get config => _config;
  ConnectionStatus get connectionStatus => _connectionStatus;
  DeviceStatus? get deviceStatus => _deviceStatus;
  RemoteCommand? get runningCommand => _runningCommand;
  bool get refreshingStatus => _refreshingStatus;
  String? get lastError => _lastError;
  bool get hasConfig => _config != null;
  bool get isMockSimulationAvailable => mockSettings != null;
  bool get mockSimulateFailure => mockSettings?.simulateFailure ?? false;

  /// 加载本地已保存的配置（幂等，仅首次生效）。
  Future<void> initialize() async {
    if (_initialized) return;
    _initialized = true;
    try {
      final loaded = await configStore.load();
      if (loaded != null) {
        _config = loaded;
        _service = serviceFactory(loaded);
      }
    } catch (_) {
      // 本地配置不可读时按未配置处理。
    }
    notifyListeners();
  }

  void setMockSimulateFailure(bool value) {
    final settings = mockSettings;
    if (settings == null) return;
    settings.simulateFailure = value;
    notifyListeners();
  }

  /// 保存配置到本地；配置变化后重置连接状态，需重新测试连接。
  Future<void> saveConfig(JetsonConfig config) async {
    await configStore.save(config);
    final changed = _config != config;
    if (changed || _service == null) {
      _config = config;
      _service?.dispose();
      _service = serviceFactory(config);
      if (changed) {
        _connectionStatus = ConnectionStatus.offline;
        _deviceStatus = null;
        _lastError = null;
      }
    }
    notifyListeners();
  }

  /// 测试连接。测试成功会更新为在线并尝试拉取一次设备状态；测试不会自动保存配置。
  Future<ConnectionResult> testConnection(JetsonConfig config) async {
    if (_connectionStatus.isConnecting) {
      return const ConnectionResult(success: false, message: '正在连接中，请稍候');
    }
    final service = serviceFactory(config);
    if (service != _service) {
      _service?.dispose();
    }
    _service = service;
    _config = config;
    _connectionStatus = ConnectionStatus.connecting;
    _lastError = null;
    notifyListeners();
    try {
      final result = await service.testConnection(config);
      if (result.success) {
        _connectionStatus = ConnectionStatus.online;
        _lastError = null;
        try {
          _deviceStatus = await service.fetchDeviceStatus();
        } catch (_) {
          _deviceStatus = null;
        }
      } else {
        _connectionStatus = ConnectionStatus.offline;
        _deviceStatus = null;
        _lastError = result.message;
      }
      notifyListeners();
      return result;
    } catch (error) {
      final message = '连接异常：$error';
      _connectionStatus = ConnectionStatus.offline;
      _deviceStatus = null;
      _lastError = message;
      notifyListeners();
      return ConnectionResult(success: false, message: message);
    }
  }

  /// 执行远程控制指令。执行成功后刷新设备状态并标记在线。
  Future<CommandResult> executeCommand(RemoteCommand command) async {
    if (_runningCommand != null) {
      return const CommandResult(success: false, message: '已有控制指令正在执行，请稍候');
    }
    final service = _service;
    if (service == null) {
      const message = '请先在「连接配置」中配置并保存 Jetson 地址';
      _lastError = message;
      notifyListeners();
      return const CommandResult(success: false, message: message);
    }
    _runningCommand = command;
    _lastError = null;
    notifyListeners();
    try {
      final result = await service.executeCommand(command);
      if (result.success) {
        _connectionStatus = ConnectionStatus.online;
        try {
          _deviceStatus = await service.fetchDeviceStatus();
        } catch (_) {
          // 指令已成功，状态刷新失败不影响指令结果。
        }
      } else {
        _lastError = result.message;
      }
      return result;
    } catch (error) {
      final message = '指令执行异常：$error';
      _lastError = message;
      return CommandResult(success: false, message: message);
    } finally {
      _runningCommand = null;
      notifyListeners();
    }
  }

  /// 刷新设备状态；失败返回 null，错误信息见 [lastError]。
  Future<DeviceStatus?> refreshDeviceStatus() async {
    if (_refreshingStatus) return _deviceStatus;
    final service = _service;
    if (service == null) {
      _lastError = '请先在「连接配置」中配置并保存 Jetson 地址';
      notifyListeners();
      return null;
    }
    _refreshingStatus = true;
    _lastError = null;
    notifyListeners();
    try {
      final status = await service.fetchDeviceStatus();
      _deviceStatus = status;
      _connectionStatus = ConnectionStatus.online;
      return status;
    } catch (error) {
      _lastError = error is RemoteServiceException
          ? error.message
          : '刷新设备状态失败：$error';
      return null;
    } finally {
      _refreshingStatus = false;
      notifyListeners();
    }
  }

  /// 连接摄像头视频流（当前为 Mock 占位信息）。
  Future<CameraStreamInfo> connectCamera() async {
    final service = _service;
    if (service == null) {
      throw const RemoteServiceException('请先在「连接配置」中配置并保存 Jetson 地址');
    }
    return service.connectCamera();
  }

  @override
  void dispose() {
    _service?.dispose();
    super.dispose();
  }
}
