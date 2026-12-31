import 'dart:async';

import 'package:flutter/foundation.dart';

import '../config/config_store.dart';
import '../domain/camera_stream_info.dart';
import '../domain/connection_status.dart';
import '../domain/device_status.dart';
import '../domain/jetson_config.dart';
import '../domain/remote_command.dart';
import '../services/remote_control_service.dart';
import '../services/simulation_controls.dart';

/// 应用级状态控制器：负责配置、连接状态、设备状态与指令执行，UI 通过 [ListenableBuilder] 监听。
///
/// 并发保护：
/// - `_configGeneration` 在保存配置/加载配置/销毁时递增，异步请求完成时若版本已变化则丢弃过期结果；
/// - `_disposed` 置位后不再修改状态或调用 `notifyListeners`；
/// - 仅通过 [SimulationControls] 抽象访问 Mock 调试开关，不依赖具体 Mock 服务实现。
class AppController extends ChangeNotifier {
  AppController({
    required this.configStore,
    required this.serviceFactory,
    this.simulationControls,
  });

  final ConfigStore configStore;
  final RemoteControlServiceFactory serviceFactory;

  /// 调试模拟开关；真实服务阶段可传 null，界面将隐藏「Mock 调试」开关。
  final SimulationControls? simulationControls;

  JetsonConfig? _config;
  RemoteControlService? _service;
  StreamSubscription<ConnectionStatus>? _connectionSub;
  StreamSubscription<DeviceStatus>? _deviceSub;
  ConnectionStatus _connectionStatus = ConnectionStatus.offline;
  DeviceStatus? _deviceStatus;
  RemoteCommand? _runningCommand;
  bool _refreshingStatus = false;
  bool _savingConfig = false;
  String? _lastError;
  bool _initialized = false;
  bool _disposed = false;
  int _configGeneration = 0;
  int? _activeTestId;
  int _testSequence = 0;

  JetsonConfig? get config => _config;
  ConnectionStatus get connectionStatus => _connectionStatus;
  DeviceStatus? get deviceStatus => _deviceStatus;
  RemoteCommand? get runningCommand => _runningCommand;
  bool get refreshingStatus => _refreshingStatus;
  bool get savingConfig => _savingConfig;
  String? get lastError => _lastError;
  bool get hasConfig => _config != null;
  bool get isMockSimulationAvailable => simulationControls != null;
  bool get mockSimulateFailure => simulationControls?.simulateFailure ?? false;

  bool _isCurrent(int generation) =>
      !_disposed && generation == _configGeneration;

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  /// 仅对 [RemoteServiceException] 展示其安全文案；未知底层异常统一映射为脱敏提示。
  String _userMessage(Object error, String fallback) {
    return error is RemoteServiceException ? error.message : fallback;
  }

  void _bindService(RemoteControlService service) {
    _unbindService();
    final generation = _configGeneration;
    _connectionSub = service.connectionStatusStream.listen(
      (status) {
        if (!_isCurrent(generation)) return;
        _connectionStatus = status;
        _notify();
      },
      onError: (Object _) {},
    );
    _deviceSub = service.deviceStatusStream.listen(
      (status) {
        if (!_isCurrent(generation)) return;
        _deviceStatus = status;
        _connectionStatus = status.online
            ? ConnectionStatus.online
            : ConnectionStatus.offline;
        _notify();
      },
      onError: (Object _) {},
    );
  }

  void _unbindService() {
    _connectionSub?.cancel();
    _connectionSub = null;
    _deviceSub?.cancel();
    _deviceSub = null;
  }

  /// 加载本地已保存的配置（幂等，仅首次生效）。
  Future<void> initialize() async {
    if (_initialized || _disposed) return;
    _initialized = true;
    try {
      final loaded = await configStore.load();
      if (_disposed) return;
      if (loaded != null) {
        _configGeneration++;
        _unbindService();
        _service?.dispose();
        final service = serviceFactory(loaded);
        _service = service;
        _config = loaded;
        _bindService(service);
      }
    } catch (_) {
      // 本地配置不可读时按未配置处理。
    }
    _notify();
  }

  void setMockSimulateFailure(bool value) {
    if (_disposed) return;
    final controls = simulationControls;
    if (controls == null) return;
    controls.simulateFailure = value;
    _notify();
  }

  /// 保存配置到本地；配置变化后替换服务并重置连接状态（进行中的旧请求结果会被丢弃）。
  ///
  /// 返回是否保存成功；失败时设置脱敏后的 [lastError]，不抛出异常（也可由调用方处理）。
  Future<bool> saveConfig(JetsonConfig config) async {
    if (_disposed || _savingConfig) return false;
    _savingConfig = true;
    _lastError = null;
    _notify();
    try {
      await configStore.save(config);
    } catch (_) {
      if (!_disposed) {
        _lastError = '保存配置失败，请检查存储权限后重试';
        _savingConfig = false;
        _notify();
      }
      return false;
    }
    if (_disposed) return false;
    _savingConfig = false;
    final changed = _config != config;
    if (changed || _service == null) {
      _configGeneration++;
      _unbindService();
      _service?.dispose();
      final service = serviceFactory(config);
      _service = service;
      _config = config;
      _connectionStatus = ConnectionStatus.offline;
      _deviceStatus = null;
      _lastError = null;
      _runningCommand = null;
      _refreshingStatus = false;
      _activeTestId = null;
      _bindService(service);
    }
    _notify();
    return true;
  }

  /// 测试连接。使用临时 service 探测候选配置，测试完成后立即释放；
  /// 不会修改已保存的 `_config` / `_service`（仅 [saveConfig] 会替换），也不会自动保存配置。
  ///
  /// 仅当测试对象等于当前已保存配置时更新在线状态与设备状态；测试未保存的候选配置无状态副作用。
  Future<ConnectionResult> testConnection(JetsonConfig config) async {
    if (_disposed) {
      return const ConnectionResult(success: false, message: '应用已关闭');
    }
    if (_activeTestId != null) {
      return const ConnectionResult(success: false, message: '正在连接中，请稍候');
    }
    const staleResult = ConnectionResult(
      success: false,
      message: '配置已变更，连接测试结果已忽略',
    );
    final generation = _configGeneration;
    final testId = ++_testSequence;
    final affectsSavedConfig = _config == config;
    final previousStatus = _connectionStatus;
    final previousDeviceStatus = _deviceStatus;
    final previousError = _lastError;
    final service = serviceFactory(config);
    _activeTestId = testId;
    _connectionStatus = ConnectionStatus.connecting;
    _lastError = null;
    _notify();
    try {
      final response = await service.testConnection();
      if (!_isCurrent(generation)) return staleResult;
      if (!affectsSavedConfig) {
        _connectionStatus = previousStatus;
        _deviceStatus = previousDeviceStatus;
        _lastError = previousError;
        return response;
      }
      if (response.success) {
        _connectionStatus = ConnectionStatus.online;
        _lastError = null;
        try {
          final status = await service.fetchDeviceStatus();
          if (!_isCurrent(generation)) return staleResult;
          _deviceStatus = status;
        } catch (_) {
          if (!_isCurrent(generation)) return staleResult;
          _deviceStatus = null;
        }
      } else {
        _connectionStatus = ConnectionStatus.offline;
        _deviceStatus = null;
        _lastError = response.message;
      }
      return response;
    } catch (error) {
      if (!_isCurrent(generation)) return staleResult;
      final message = _userMessage(error, '连接异常，请检查网络与设备状态');
      if (!affectsSavedConfig) {
        _connectionStatus = previousStatus;
        _deviceStatus = previousDeviceStatus;
        _lastError = previousError;
        return ConnectionResult(success: false, message: message);
      }
      _connectionStatus = ConnectionStatus.offline;
      _deviceStatus = null;
      _lastError = message;
      return ConnectionResult(success: false, message: message);
    } finally {
      service.dispose();
      if (!_disposed && _activeTestId == testId) {
        _activeTestId = null;
        _notify();
      }
    }
  }

  /// 执行远程控制指令。执行成功后刷新设备状态并标记在线；失败则降级为离线并清空设备状态。
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async {
    if (_disposed) {
      return const CommandResult(success: false, message: '应用已关闭');
    }
    if (_runningCommand != null) {
      return const CommandResult(success: false, message: '已有控制指令正在执行，请稍候');
    }
    final service = _service;
    if (service == null) {
      const message = '请先在「连接配置」中配置并保存 Jetson 地址';
      _lastError = message;
      _notify();
      return const CommandResult(success: false, message: message);
    }
    const staleResult = CommandResult(
      success: false,
      message: '配置已变更，本次指令结果已忽略，请重新执行',
    );
    final generation = _configGeneration;
    _runningCommand = command;
    _lastError = null;
    _notify();
    try {
      final result = await service.executeCommand(command, params: params);
      if (!_isCurrent(generation)) return staleResult;
      if (result.success) {
        _connectionStatus = ConnectionStatus.online;
        try {
          final status = await service.fetchDeviceStatus();
          if (!_isCurrent(generation)) return staleResult;
          _deviceStatus = status;
        } catch (_) {
          // 指令已成功，状态刷新失败不影响指令结果；保留上次状态或保持空。
        }
        if (!_isCurrent(generation)) return staleResult;
        return result;
      }
      _connectionStatus = ConnectionStatus.offline;
      _deviceStatus = null;
      _lastError = result.message;
      return result;
    } catch (error) {
      if (!_isCurrent(generation)) return staleResult;
      final message = _userMessage(error, '指令执行异常，请稍后重试');
      _connectionStatus = ConnectionStatus.offline;
      _deviceStatus = null;
      _lastError = message;
      return CommandResult(success: false, message: message);
    } finally {
      if (!_disposed && generation == _configGeneration) {
        _runningCommand = null;
        _notify();
      }
    }
  }

  /// 刷新设备状态；失败返回 null 并降级为离线，错误信息见 [lastError]。
  Future<DeviceStatus?> refreshDeviceStatus() async {
    if (_disposed) return null;
    if (_refreshingStatus) return _deviceStatus;
    final service = _service;
    if (service == null) {
      _lastError = '请先在「连接配置」中配置并保存 Jetson 地址';
      _notify();
      return null;
    }
    final generation = _configGeneration;
    _refreshingStatus = true;
    _lastError = null;
    _notify();
    try {
      final status = await service.fetchDeviceStatus();
      if (!_isCurrent(generation)) return null;
      _deviceStatus = status;
      _connectionStatus = ConnectionStatus.online;
      return status;
    } catch (error) {
      if (!_isCurrent(generation)) return null;
      _connectionStatus = ConnectionStatus.offline;
      _deviceStatus = null;
      _lastError = _userMessage(error, '刷新设备状态失败，请检查设备连接');
      return null;
    } finally {
      if (!_disposed && generation == _configGeneration) {
        _refreshingStatus = false;
        _notify();
      }
    }
  }

  /// 连接摄像头视频流（当前为 Mock 占位信息）；失败时降级为离线并抛出脱敏后的异常。
  Future<CameraStreamInfo> connectCamera() async {
    final service = _service;
    if (service == null) {
      throw const RemoteServiceException('请先在「连接配置」中配置并保存 Jetson 地址');
    }
    final generation = _configGeneration;
    try {
      final info = await service.connectCamera();
      if (_isCurrent(generation)) {
        _connectionStatus = ConnectionStatus.online;
        _notify();
      }
      return info;
    } catch (error) {
      if (_isCurrent(generation)) {
        _connectionStatus = ConnectionStatus.offline;
        _deviceStatus = null;
        _notify();
      }
      if (error is RemoteServiceException) rethrow;
      throw const RemoteServiceException('摄像头连接失败，请检查设备与网络');
    }
  }

  /// 释放摄像头视频流连接（页面退出时调用；异常不影响页面退出）。
  Future<void> disconnectCamera() async {
    final service = _service;
    if (service == null) return;
    try {
      await service.disconnectCamera();
    } catch (_) {
      // 释放失败不阻塞退出，真实实现可在此记录日志。
    }
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _configGeneration++;
    _unbindService();
    _activeTestId = null;
    _runningCommand = null;
    _refreshingStatus = false;
    _savingConfig = false;
    _service?.dispose();
    _service = null;
    super.dispose();
  }
}
