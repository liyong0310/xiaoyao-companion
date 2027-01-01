import 'dart:async';
import 'dart:typed_data';

import 'package:material_ui/material_ui.dart';

import '../domain/camera_stream_info.dart';
import '../services/remote_control_service.dart';
import '../state/app_controller.dart';

/// 摄像头监控页：播放真实 MJPEG 实时画面（契约 v1.2）或 Mock 占位画面。
///
/// 状态：连接中 / 已连接（显示最新帧）/ 已断开（可重试）/ 摄像头不可用（503）/
/// 摄像头正被占用（409）/ 令牌错误（401）。
/// 真实服务通过 [CameraStreamInfo.frameStream] 持续推送完整 JPEG 帧，本页只保留
/// 最新一帧并用 `Image.memory(..., gaplessPlayback: true)` 渲染（约 5~10fps）；
/// Mock 服务不推送帧（`frameStream == null`），继续显示占位画面。
/// 退出页面、点击断开、重新连接或 `dispose` 时取消帧订阅并调用 `disconnectCamera()`
/// 关闭流请求与连接；所有异步回调都会检查 `mounted` 与请求代际，避免
/// `setState after dispose` 与旧画面覆盖新连接。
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
  Uint8List? _frame;
  MemoryImage? _frameImage;
  StreamSubscription<Uint8List>? _frameSub;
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
    _connecting = false;
    _cancelFrameSubscription();
    _frame = null;
    _evictFrameImage();
    unawaited(widget.controller.disconnectCamera());
    super.dispose();
  }

  Future<void> _connect({bool initial = false}) async {
    if (_connecting) return;
    _connecting = true;
    final generation = ++_connectGeneration;
    _cancelFrameSubscription();
    if (!initial) {
      setState(() {
        _status = CameraConnectionStatus.connecting;
        _error = null;
        _streamInfo = null;
        _frame = null;
        _evictFrameImage();
      });
    }
    try {
      // 先关闭旧流/旧请求（幂等），避免单客户端摄像头被重复占用。
      await widget.controller.disconnectCamera();
      if (!mounted || generation != _connectGeneration) return;
      final info = await widget.controller.connectCamera();
      if (!mounted || generation != _connectGeneration) {
        // 页面已退出或重新连接：立即关闭刚建立的流，避免连接泄漏。
        unawaited(widget.controller.disconnectCamera());
        return;
      }
      setState(() {
        _streamInfo = info;
        _status = CameraConnectionStatus.connected;
        _error = null;
        _frame = null;
        _evictFrameImage();
      });
      final frames = info.frameStream;
      if (frames != null) {
        _frameSub = frames.listen(
          (bytes) => _onFrame(generation, bytes),
          onError: (Object _) => _onStreamEnded(generation),
          onDone: () => _onStreamEnded(generation),
          cancelOnError: true,
        );
      }
    } catch (error) {
      if (!mounted || generation != _connectGeneration) return;
      setState(() {
        _streamInfo = null;
        _status = _statusForError(error);
        _error = error is RemoteServiceException
            ? error.message
            : '摄像头连接失败，请检查设备与网络';
        _frame = null;
        _evictFrameImage();
      });
    } finally {
      if (generation == _connectGeneration) {
        _connecting = false;
      }
    }
  }

  CameraConnectionStatus _statusForError(Object error) {
    if (error is RemoteServiceException) {
      switch (error.code) {
        case 'unavailable':
          return CameraConnectionStatus.unavailable;
        case 'busy':
          return CameraConnectionStatus.busy;
        case 'unauthorized':
          return CameraConnectionStatus.unauthorized;
      }
    }
    return CameraConnectionStatus.disconnected;
  }

  void _onFrame(int generation, Uint8List bytes) {
    if (!mounted || generation != _connectGeneration) return;
    final previous = _frameImage;
    final next = MemoryImage(bytes);
    setState(() {
      _frame = bytes;
      _frameImage = next;
      _status = CameraConnectionStatus.connected;
    });
    // 只保留最新帧：旧帧从 Flutter 图片缓存中移除，避免按帧堆积内存。
    if (previous != null) {
      PaintingBinding.instance.imageCache.evict(previous);
    }
  }

  void _onStreamEnded(int generation) {
    if (!mounted || generation != _connectGeneration) return;
    _frameSub = null;
    setState(() {
      _status = CameraConnectionStatus.disconnected;
      _error = '视频流已断开，请点击重新连接';
      _frame = null;
      _evictFrameImage();
    });
  }

  void _cancelFrameSubscription() {
    final sub = _frameSub;
    _frameSub = null;
    if (sub != null) {
      unawaited(sub.cancel());
    }
  }

  void _evictFrameImage() {
    final image = _frameImage;
    _frameImage = null;
    if (image != null) {
      PaintingBinding.instance.imageCache.evict(image);
    }
  }

  /// 主动断开当前视频流（保留在页面，可重试）。
  void _disconnect() {
    _connectGeneration++;
    _connecting = false;
    _cancelFrameSubscription();
    unawaited(widget.controller.disconnectCamera());
    if (!mounted) return;
    setState(() {
      _status = CameraConnectionStatus.disconnected;
      _error = '已断开连接';
      _frame = null;
      _evictFrameImage();
    });
  }

  /// 退出页面：先释放视频流连接再返回。
  void _exit() {
    _connectGeneration++;
    _connecting = false;
    _cancelFrameSubscription();
    _frame = null;
    _evictFrameImage();
    unawaited(widget.controller.disconnectCamera());
    Navigator.of(context).pop();
  }

  String _panelTitle(CameraConnectionStatus status) {
    return switch (status) {
      CameraConnectionStatus.unavailable => '摄像头不可用',
      CameraConnectionStatus.busy => '摄像头正被占用',
      CameraConnectionStatus.unauthorized => '令牌错误',
      _ => '视频流已断开',
    };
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
          if (_status == CameraConnectionStatus.connected)
            IconButton(
              key: const Key('disconnect-camera'),
              tooltip: '断开连接',
              onPressed: _disconnect,
              icon: const Icon(Icons.stop_circle_outlined),
            ),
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
                    CameraConnectionStatus.connected => _buildConnected(),
                    CameraConnectionStatus.disconnected ||
                    CameraConnectionStatus.unavailable ||
                    CameraConnectionStatus.busy ||
                    CameraConnectionStatus.unauthorized => _buildErrorPanel(
                      theme,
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
                    Text('视频流参数', style: theme.textTheme.titleMedium),
                    const SizedBox(height: 8),
                    _InfoRow(
                      label: '视频流地址',
                      value:
                          endpoint?.toString() ??
                          '未配置（请先在连接配置中填写 Jetson 地址）',
                    ),
                    _InfoRow(
                      label: '协议',
                      value: info?.protocol ?? 'MJPEG（/api/v1/camera/stream）',
                    ),
                    _InfoRow(
                      label: '鉴权参数',
                      value: hasAuthToken ? '已配置（已隐藏）' : '未配置',
                    ),
                    const SizedBox(height: 8),
                    Text(
                      '地址与鉴权参数均来自本地连接配置，不硬编码；令牌仅通过请求头发送且不在界面展示。',
                      style: theme.textTheme.bodySmall,
                    ),
                  ],
                ),
              ),
            ),
            const SizedBox(height: 16),
            OutlinedButton.icon(
              key: const Key('exit-camera'),
              onPressed: _exit,
              icon: const Icon(Icons.exit_to_app),
              label: const Text('退出监控'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildConnected() {
    final frame = _frame;
    if (frame != null) {
      return Image.memory(
        frame,
        key: const Key('camera-frame'),
        gaplessPlayback: true,
        fit: BoxFit.contain,
        width: double.infinity,
        height: double.infinity,
        errorBuilder: (context, error, stackTrace) => const Center(
          child: Text(
            '画面解码失败，等待下一帧…',
            style: TextStyle(color: Colors.white70),
          ),
        ),
      );
    }
    if (_streamInfo?.frameStream != null) {
      // 首帧已在连接阶段收到，通常只会在监听建立前短暂显示。
      return const Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(Icons.videocam_outlined, size: 56, color: Colors.white70),
          SizedBox(height: 8),
          Text('正在接收画面…', style: TextStyle(color: Colors.white70)),
        ],
      );
    }
    // Mock 占位模式（MockRemoteControlService 不提供真实帧流）。
    return const Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Icon(Icons.videocam_outlined, size: 56, color: Colors.white70),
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
    );
  }

  Widget _buildErrorPanel(ThemeData theme) {
    final title = _panelTitle(_status);
    final detail = _error;
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        const Icon(
          Icons.videocam_off_outlined,
          size: 56,
          color: Colors.white54,
        ),
        const SizedBox(height: 8),
        Text(title, style: const TextStyle(color: Colors.white70)),
        if (detail != null && detail != title)
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 4, 24, 0),
            child: Text(
              detail,
              textAlign: TextAlign.center,
              style: const TextStyle(color: Colors.white54, fontSize: 12),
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
      CameraConnectionStatus.unavailable ||
      CameraConnectionStatus.busy ||
      CameraConnectionStatus.unauthorized => scheme.error,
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
