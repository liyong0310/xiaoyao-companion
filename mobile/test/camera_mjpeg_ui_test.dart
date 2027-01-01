import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/domain/camera_stream_info.dart';
import 'package:xiaoyao_mobile/domain/connection_status.dart';
import 'package:xiaoyao_mobile/domain/device_status.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';
import 'package:xiaoyao_mobile/domain/remote_command.dart';
import 'package:xiaoyao_mobile/main.dart';
import 'package:xiaoyao_mobile/services/http_remote_control_service.dart';
import 'package:xiaoyao_mobile/services/remote_control_service.dart';
import 'package:xiaoyao_mobile/state/app_controller.dart';

import 'mjpeg_test_helpers.dart';
import 'test_helpers.dart';

/// 可编程的假服务：按顺序返回错误或带帧流的 [CameraStreamInfo]。
class _StreamingService implements RemoteControlService {
  _StreamingService({List<RemoteServiceException?>? outcomes})
    : _outcomes = outcomes ?? <RemoteServiceException?>[];

  final List<RemoteServiceException?> _outcomes;
  int connectAttempts = 0;
  int disconnectCount = 0;
  final List<StreamController<Uint8List>> controllers = [];

  /// 若设置，则 connectCamera 等待该 Completer 完成（模拟连接中）。
  Completer<CameraStreamInfo>? pendingConnect;

  StreamController<Uint8List> get latestController => controllers.last;

  @override
  Future<CameraStreamInfo> connectCamera() async {
    connectAttempts++;
    final pending = pendingConnect;
    if (pending != null) {
      pendingConnect = null;
      return pending.future;
    }
    if (connectAttempts <= _outcomes.length) {
      final outcome = _outcomes[connectAttempts - 1];
      if (outcome != null) throw outcome;
    }
    final controller = StreamController<Uint8List>();
    controllers.add(controller);
    return CameraStreamInfo(
      endpoint: Uri.parse('http://192.168.1.50:8080/stream'),
      protocol: 'MJPEG',
      authToken: 'demo-token',
      frameStream: controller.stream,
    );
  }

  @override
  Future<void> disconnectCamera() async {
    disconnectCount++;
  }

  @override
  Future<ConnectionResult> testConnection() async =>
      const ConnectionResult(success: true, message: '连接成功：设备在线');

  @override
  Future<CommandResult> executeCommand(
    RemoteCommand command, {
    Map<String, Object?>? params,
  }) async => const CommandResult(success: true, message: '已开始');

  @override
  Future<DeviceStatus> fetchDeviceStatus() async => DeviceStatus(
    online: true,
    mode: DeviceMode.idle,
    microphoneReady: true,
    cameraReady: true,
    speakerReady: true,
    firmwareVersion: '1.0.0',
    updatedAt: DateTime.utc(2026, 1, 1),
  );

  @override
  Stream<ConnectionStatus> get connectionStatusStream =>
      const Stream<ConnectionStatus>.empty();

  @override
  Stream<DeviceStatus> get deviceStatusStream =>
      const Stream<DeviceStatus>.empty();

  @override
  void dispose() {}
}

AppController _controllerFor(_StreamingService service) {
  return AppController(
    configStore: InMemoryConfigStore(sampleConfig),
    serviceFactory: (_) => service,
  );
}

Uint8List? _renderedFrame(WidgetTester tester) {
  final finder = find.byKey(const Key('camera-frame'));
  if (finder.evaluate().isEmpty) return null;
  final image = tester.widget<Image>(finder);
  final provider = image.image;
  if (provider is MemoryImage) return provider.bytes;
  return null;
}

String? _statusLabel(WidgetTester tester) {
  final finder = find.byKey(const Key('camera-status-label'));
  if (finder.evaluate().isEmpty) return null;
  return tester.widget<Text>(finder).data;
}

void main() {
  testWidgets('真实帧流：Image.memory(gaplessPlayback) 渲染最新帧并持续刷新', (
    tester,
  ) async {
    final service = _StreamingService();
    final controller = _controllerFor(service);
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '已连接');
    expect(find.byKey(const Key('camera-frame')), findsNothing);

    service.latestController.add(testJpegRed);
    await tester.pump();
    await tester.pump();
    expect(_statusLabel(tester), '已连接');
    expect(_renderedFrame(tester), testJpegRed);
    final image = tester.widget<Image>(
      find.byKey(const Key('camera-frame')),
    );
    expect(image.gaplessPlayback, isTrue);

    service.latestController.add(testJpegGreen);
    await tester.pump();
    await tester.pump();
    expect(_renderedFrame(tester), testJpegGreen);

    service.latestController.add(testJpegBlue);
    await tester.pump();
    await tester.pump();
    expect(_renderedFrame(tester), testJpegBlue);
    expect(service.controllers, hasLength(1));

    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
    expect(find.text('远程控制'), findsOneWidget);
  });

  testWidgets('503→摄像头不可用、409→摄像头正被占用、401→令牌错误，可重试恢复', (
    tester,
  ) async {
    final service = _StreamingService(
      outcomes: <RemoteServiceException?>[
        const RemoteServiceException(
          '摄像头不可用：摄像头未接入',
          code: 'unavailable',
        ),
        const RemoteServiceException('摄像头正被占用', code: 'busy'),
        const RemoteServiceException(
          '访问令牌错误，请检查访问令牌配置',
          code: 'unauthorized',
        ),
        null,
      ],
    );
    final controller = _controllerFor(service);
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();

    // 503：摄像头不可用。
    expect(_statusLabel(tester), '摄像头不可用');
    expect(find.text('摄像头不可用'), findsWidgets);
    expect(find.textContaining('摄像头未接入'), findsOneWidget);
    expect(find.byKey(const Key('camera-retry')), findsOneWidget);
    expect(find.byType(CircularProgressIndicator), findsNothing);

    // 409：摄像头正被占用。
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '摄像头正被占用');
    expect(find.text('摄像头正被占用'), findsWidgets);
    expect(find.textContaining('demo-token'), findsNothing);

    // 401：令牌错误。
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '令牌错误');
    expect(find.textContaining('访问令牌错误'), findsOneWidget);
    expect(find.textContaining('demo-token'), findsNothing);

    // 重试成功进入已连接。
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '已连接');
    service.latestController.add(testJpegRed);
    await tester.pump();
    await tester.pump();
    expect(_renderedFrame(tester), testJpegRed);
    expect(service.connectAttempts, 4);

    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
  });

  testWidgets('流中途 EOF/断开 → 已断开可重试，重试后继续刷新画面', (tester) async {
    final service = _StreamingService();
    final controller = _controllerFor(service);
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();
    service.latestController.add(testJpegRed);
    await tester.pump();
    await tester.pump();
    expect(_renderedFrame(tester), testJpegRed);

    // 服务端 EOF（帧流关闭）。
    await service.latestController.close();
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '已断开');
    expect(find.textContaining('视频流已断开'), findsWidgets);
    expect(find.byKey(const Key('camera-retry')), findsOneWidget);
    expect(find.byKey(const Key('camera-frame')), findsNothing);

    // 重试建立新流并继续刷新。
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '已连接');
    expect(service.controllers, hasLength(2));
    service.latestController.add(testJpegBlue);
    await tester.pump();
    await tester.pump();
    expect(_renderedFrame(tester), testJpegBlue);

    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
  });

  testWidgets('断开按钮与退出页面会关闭流并不再更新 UI', (tester) async {
    final service = _StreamingService();
    final controller = _controllerFor(service);
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pumpAndSettle();
    service.latestController.add(testJpegRed);
    await tester.pump();
    await tester.pump();
    expect(_statusLabel(tester), '已连接');

    // 点击断开：取消订阅、调用 disconnectCamera、进入已断开。
    final disconnectsBefore = service.disconnectCount;
    await tester.tap(find.byKey(const Key('disconnect-camera')));
    await tester.pumpAndSettle();
    expect(service.disconnectCount, greaterThan(disconnectsBefore));
    expect(_statusLabel(tester), '已断开');
    expect(find.textContaining('已断开连接'), findsOneWidget);
    // 旧流继续推帧也不应再更新界面或抛异常。
    final oldController = service.latestController;
    oldController.add(testJpegGreen);
    await tester.pump();
    expect(_statusLabel(tester), '已断开');
    expect(find.byKey(const Key('camera-frame')), findsNothing);

    // 重试后退出页面：disconnect 被调用，退出后推帧不触发 setState。
    await tester.tap(find.byKey(const Key('camera-retry')));
    await tester.pumpAndSettle();
    expect(_statusLabel(tester), '已连接');
    final activeController = service.latestController;
    activeController.add(testJpegRed);
    await tester.pump();
    await tester.pump();
    expect(_renderedFrame(tester), testJpegRed);

    final disconnectsBeforeExit = service.disconnectCount;
    await tapVisible(tester, find.byKey(const Key('exit-camera')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('exit-camera')), findsNothing);
    expect(service.disconnectCount, greaterThan(disconnectsBeforeExit));
    // 页面已销毁，再推帧不应有异常/更新。
    activeController.add(testJpegBlue);
    await tester.pump();
    expect(tester.takeException(), isNull);
  });

  testWidgets('连接中退出页面：晚到的连接结果被丢弃并关闭流', (tester) async {
    final service = _StreamingService();
    final pending = Completer<CameraStreamInfo>();
    service.pendingConnect = pending;
    final controller = _controllerFor(service);
    await pumpXiaoyaoApp(tester, controller: controller);

    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    await tester.pump();
    expect(_statusLabel(tester), '连接中');
    expect(find.text('正在连接视频流…'), findsOneWidget);

    await tester.tap(find.byKey(const Key('exit-camera')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('exit-camera')), findsNothing);

    final lateController = StreamController<Uint8List>();
    pending.complete(
      CameraStreamInfo(
        endpoint: Uri.parse('http://192.168.1.50:8080/stream'),
        protocol: 'MJPEG',
        authToken: 'demo-token',
        frameStream: lateController.stream,
      ),
    );
    await tester.pump();
    await tester.pump();
    expect(tester.takeException(), isNull);
    // 晚到连接完成后立即关闭服务端流，不泄漏。
    final disconnectsAfter = service.disconnectCount;
    expect(disconnectsAfter, greaterThanOrEqualTo(2));
    lateController.add(testJpegRed);
    await tester.pump();
    expect(tester.takeException(), isNull);
    // 无人监听的单订阅 controller：不 await close()，避免 done Future 永不完成。
    unawaited(lateController.close());
  });

  testWidgets('端到端：本地假 MJPEG 服务驱动画面刷新，退出后连接被关闭', (
    tester,
  ) async {
    // 注意：Completer/Stream 的信号在真实事件循环（runAsync 的真实 zone）中创建，
    // 避免跨 fake-async zone 导致微任务延迟到 pump 才执行。
    late final Completer<void> firstSent;
    late final Completer<void> secondSent;
    late final Completer<void> gateGreen;
    final server = (await tester.runAsync(() async {
      firstSent = Completer<void>();
      secondSent = Completer<void>();
      gateGreen = Completer<void>();
      return RawCameraServer.start((request, conn) async {
        if (!await conn.sendHeaders()) return;
        if (!await conn.sendRaw(buildMjpegPart(testJpegRed))) return;
        if (!firstSent.isCompleted) firstSent.complete();
        await gateGreen.future;
        if (!await conn.sendRaw(buildMjpegPart(testJpegGreen))) return;
        if (!secondSent.isCompleted) secondSent.complete();
        while (!conn.closed) {
          if (!await conn.sendRaw(buildMjpegPart(testJpegGreen))) break;
          await Future<void>.delayed(const Duration(milliseconds: 30));
        }
      });
    }))!;
    addTearDown(() async {
      await tester.runAsync(server.close);
    });

    // 测试环境下 flutter_test 默认拦截 HttpClient（全部返回 400），
    // 这里通过 HttpOverrides 区域注入真实 HttpClient 给 HttpRemoteControlService。
    final realClient = HttpOverrides.runZoned(
      () => HttpClient(),
      createHttpClient: (context) =>
          _RealHttpOverrides().createHttpClient(context),
    );
    addTearDown(() => realClient.close(force: true));

    tester.view.devicePixelRatio = 1.0;
    tester.view.physicalSize = const Size(420, 1400);
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final controller = AppController(
      configStore: InMemoryConfigStore(
        JetsonConfig(
          host: '127.0.0.1',
          port: server.port,
          authToken: 'e2e-token',
        ),
      ),
      serviceFactory: (config) => HttpRemoteControlService(
        config: config,
        cameraTimeout: const Duration(seconds: 2),
        pollInterval: const Duration(hours: 1),
        httpClient: realClient,
      ),
    );
    addTearDown(controller.dispose);
    await tester.runAsync(() async {
      await controller.initialize();
    });

    await tester.pumpWidget(XiaoyaoApp(controller: controller));
    await tester.pumpAndSettle();
    await tapVisible(tester, find.byKey(const Key('open-camera-page')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));

    // 等待真实网络把首帧送到页面（帧事件在真实事件循环中到达）。
    for (var i = 0; i < 150 && _renderedFrame(tester) != testJpegRed; i++) {
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await tester.pump();
    }
    expect(_statusLabel(tester), '已连接');
    expect(_renderedFrame(tester), testJpegRed);

    // 放行第二帧，验证页面持续刷新。
    await tester.runAsync(() async {
      gateGreen.complete();
      await secondSent.future.timeout(const Duration(seconds: 3));
    });
    for (var i = 0; i < 150 && _renderedFrame(tester) != testJpegGreen; i++) {
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await tester.pump();
    }
    expect(_renderedFrame(tester), testJpegGreen);

    final recorded = server.requests.single;
    expect(recorded.method, 'GET');
    expect(recorded.uri.path, '/api/v1/camera/stream');
    expect(recorded.uri.query, isEmpty);
    expect(
      recorded.header(HttpHeaders.authorizationHeader),
      'Bearer e2e-token',
    );
    expect(recorded.uri.toString(), isNot(contains('e2e-token')));

    // 退出页面 → 关闭流连接（服务端读到 socket 关闭）。
    await tester.tap(find.byKey(const Key('exit-camera')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('exit-camera')), findsNothing);
    await tester.runAsync(() async {
      await server.clientGone.timeout(const Duration(seconds: 4));
    });
    expect(server.clientDisconnected, isTrue);
    expect(tester.takeException(), isNull);

    controller.dispose();
  });
}

/// 使用 dart:io 默认实现（真实网络）的 HttpOverrides，绕过 flutter_test 的 400 拦截。
class _RealHttpOverrides extends HttpOverrides {}
