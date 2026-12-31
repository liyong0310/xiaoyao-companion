import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../domain/camera_stream_info.dart';
import '../services/remote_control_service.dart';
import '../state/app_controller.dart';

/// 摄像头监控页：显示视频流连接状态与 Mock 占位画面，预留视频流地址与鉴权参数展示。
class CameraPage extends StatefulWidget {
  const CameraPage({super.key, required this.controller});

  final AppController controller;

  @override
  State<CameraPage> createState() => _CameraPageState();
}

class _CameraPageState extends State<CameraPage> {
  CameraConnectionStatus _status = CameraConnectionStatus.connecting;
  CameraStreamInfo? _streamInfo;
  String? _error;
  bool _connecting = false;
  int _connectGeneration = 0;

  @override
  void initState() {
    super.initState();
    // 初始状态已是 connecting，首连无需额外 setState。
    _connect(initial: true);
  }

  @override
  void dispose() {
    _connectGeneration++;
    unawaited(widget.controller.disconnectCamera());
    super.dispose();
  }

  Future<void> _connect({bool initial = false}) async {
    if (_connecting) return;
    _connecting = true;
    final generation = ++_connectGeneration;
    if (!initial) {
      setState(() {
        _status = CameraConnectionStatus.connecting;
        _error = null;
      });
    }
    try {
      final info = await widget.controller.connectCamera();
      if (!mounted || generation != _connectGeneration) return;
      setState(() {
        _streamInfo = info;
        _status = CameraConnectionStatus.connected;
      });
    } catch (error) {
      if (!mounted || generation != _connectGeneration) return;
      setState(() {
        _streamInfo = null;
        _status = error is RemoteServiceException && error.code == 'unavailable'
            ? CameraConnectionStatus.unavailable
            : CameraConnectionStatus.disconnected;
        _error = error is RemoteServiceException
            ? error.message
            : '摄像头连接失败，请检查设备与网络';
      });
    } finally {
      if (generation == _connectGeneration) {
        _connecting = false;
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final config = widget.controller.config;
    final info = _streamInfo;
    final endpoint = info?.endpoint ?? config?.streamEndpoint;
    final hasAuthToken = info?.hasAuthToken ?? config?.hasAuthToken ?? false;
    return Scaffold(
      appBar: AppBar(
        title: const Text('摄像头监控'),
        actions: [
          IconButton(
            key: const Key('reconnect-camera'),
            tooltip: '重新连接',
            onPressed: _status == CameraConnectionStatus.connecting
                ? null
                : () => _connect(),
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            Row(
              children: [
                Text('视频流状态', style: theme.textTheme.titleMedium),
                const Spacer(),
                _CameraStatusChip(status: _status),
              ],
            ),
            const SizedBox(height: 12),
            AspectRatio(
              aspectRatio: 4 / 3,
              child: Container(
                key: const Key('camera-placeholder'),
                decoration: BoxDecoration(
                  color: const Color(0xFF101820),
                  borderRadius: BorderRadius.circular(16),
                  border: Border.all(color: theme.colorScheme.outlineVariant),
                ),
                clipBehavior: Clip.antiAlias,
                child: Center(
                  child: switch (_status) {
                    CameraConnectionStatus.connecting => const Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        SizedBox(
                          width: 32,
                          height: 32,
                          child: CircularProgressIndicator(
                            strokeWidth: 3,
                            color: Colors.white70,
                          ),
                        ),
                        SizedBox(height: 12),
                        Text(
                          '正在连接视频流…',
                          style: TextStyle(color: Colors.white70),
                        ),
                      ],
                    ),
                    CameraConnectionStatus.connected => const Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(
                          Icons.videocam_outlined,
                          size: 56,
                          color: Colors.white70,
                        ),
                        SizedBox(height: 8),
                        Text(
                          'Mock 画面占位（等待真实视频流接入）',
                          style: TextStyle(color: Colors.white70),
                        ),
                        SizedBox(height: 4),
                        Text(
                          '当前为占位画面，未播放真实视频',
                          style: TextStyle(color: Colors.white38, fontSize: 12),
                        ),
                      ],
                    ),
                    CameraConnectionStatus.disconnected ||
                    CameraConnectionStatus.unavailable => Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(
                          Icons.videocam_off_outlined,
                          size: 56,
                          color: Colors.white54,
                        ),
                        const SizedBox(height: 8),
                        Text(
                          _status == CameraConnectionStatus.unavailable
                              ? '摄像头不可用'
                              : '视频流已断开',
                          style: const TextStyle(color: Colors.white70),
                        ),
                        if (_error != null)
                          Padding(
                            padding: const EdgeInsets.fromLTRB(24, 4, 24, 0),
                            child: Text(
                              _error!,
                              textAlign: TextAlign.center,
                              style: const TextStyle(
                                color: Colors.white54,
                                fontSize: 12,
                              ),
                            ),
                          ),
                        const SizedBox(height: 12),
                        FilledButton.tonalIcon(
                          key: const Key('camera-retry'),
                          onPressed: () => _connect(),
                          icon: const Icon(Icons.refresh),
                          label: const Text('重新连接'),
                        ),
                      ],
                    ),
                  },
                ),
              ),
            ),
            const SizedBox(height: 16),
            Card(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text('视频流参数（预留）', style: theme.textTheme.titleMedium),
                    const SizedBox(height: 8),
                    _InfoRow(
                      label: '视频流地址',
                      value:
                          endpoint?.toString() ??
                          '未配置（请先在连接配置中填写 Jetson 地址）',
                    ),
                    _InfoRow(
                      label: '协议',
                      value: info?.protocol ?? '待与 Jetson 端确认（占位 MJPEG）',
                    ),
                    _InfoRow(
                      label: '鉴权参数',
                      value: hasAuthToken ? '已配置（已隐藏）' : '未配置',
                    ),
                    const SizedBox(height: 8),
                    Text(
                      '地址与鉴权参数均来自本地连接配置，不硬编码；真实播放器接入点见 mobile/CLAUDE.md。',
                      style: theme.textTheme.bodySmall,
                    ),
                  ],
                ),
              ),
            ),
            const SizedBox(height: 16),
            OutlinedButton.icon(
              key: const Key('exit-camera'),
              onPressed: () => Navigator.of(context).pop(),
              icon: const Icon(Icons.exit_to_app),
              label: const Text('退出监控'),
            ),
          ],
        ),
      ),
    );
  }
}

class _CameraStatusChip extends StatelessWidget {
  const _CameraStatusChip({required this.status});

  final CameraConnectionStatus status;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final color = switch (status) {
      CameraConnectionStatus.connecting => scheme.primary,
      CameraConnectionStatus.connected => Colors.green.shade700,
      CameraConnectionStatus.disconnected ||
      CameraConnectionStatus.unavailable => scheme.error,
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: color.withValues(alpha: 0.3)),
      ),
      child: Text(
        status.label,
        key: const Key('camera-status-label'),
        style: Theme.of(
          context,
        ).textTheme.labelMedium?.copyWith(color: color, fontWeight: FontWeight.w600),
      ),
    );
  }
}

class _InfoRow extends StatelessWidget {
  const _InfoRow({required this.label, required this.value});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 84,
            child: Text(label, style: theme.textTheme.bodySmall),
          ),
          Expanded(
            child: Text(value, style: theme.textTheme.bodySmall),
          ),
        ],
      ),
    );
  }
}
