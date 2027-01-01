import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:xiaoyao_mobile/update/app_update_controller.dart';
import 'package:xiaoyao_mobile/update/update_exceptions.dart';
import 'package:xiaoyao_mobile/update/update_settings.dart';

import 'test_helpers.dart';
import 'update_test_helpers.dart';

/// widget 测试不进行真实文件 IO：提供一个不会被创建/读取的目录路径
/// （初始化时的旧包清理已在 runAsync 中执行）。
Directory _uiBaseDirectory() => Directory(
  '${Directory.systemTemp.path}${Platform.pathSeparator}xiaoyao_ui_update_none',
);

Future<void> _pumpAppWithUpdate(
  WidgetTester tester,
  AppUpdateController updateController,
) async {
  await pumpXiaoyaoApp(tester, updateController: updateController);
}

Future<void> _openUpdatePage(WidgetTester tester) async {
  await tapVisible(tester, find.byKey(const Key('open-update-page')));
  await tester.pumpAndSettle();
  expect(find.text('应用更新'), findsOneWidget);
}

AppUpdateController _manualController({
  FakeAppUpdatePlatform? platform,
  FakeManifestFetcher? fetcher,
  FakeApkDownloader? downloader,
  UpdateSettings settings = const UpdateSettings(autoCheck: false),
}) {
  return buildUpdateController(
    platform: platform ?? FakeAppUpdatePlatform(),
    fetcher: fetcher,
    downloader: downloader ?? FakeApkDownloader(chunks: 2, persistFiles: false),
    settingsStore: InMemoryUpdateSettingsStore(settings),
    baseDirectoryProvider: () async => _uiBaseDirectory(),
    cleanupOnInitialize: false,
  );
}

class _DelayedUpdateSettingsStore implements UpdateSettingsStore {
  final Completer<UpdateSettings?> completer = Completer<UpdateSettings?>();
  int saveCount = 0;

  @override
  Future<UpdateSettings?> load() => completer.future;

  @override
  Future<void> save(UpdateSettings settings) async {
    saveCount++;
  }
}

Future<void> _openNewVersionDialog(WidgetTester tester) async {
  await tapVisible(tester, find.byKey(const Key('check-update-button')));
  await tester.pumpAndSettle();
  expect(find.byKey(const Key('update-dialog')), findsOneWidget);
}

void main() {
  testWidgets('首页提供更新入口；非 Android 平台显示不支持且不崩溃', (tester) async {
    await pumpXiaoyaoApp(tester);
    await _openUpdatePage(tester);
    expect(find.byKey(const Key('update-unsupported-notice')), findsOneWidget);
    expect(find.text('当前平台不支持应用内更新'), findsOneWidget);
    final checkButton = tester.widget<FilledButton>(
      find.byKey(const Key('check-update-button')),
    );
    expect(checkButton.onPressed, isNull);
    expect(find.byKey(const Key('update-current-version')), findsNothing);
  });

  testWidgets('更新设置页显示当前版本，手动检查已是最新版本', (tester) async {
    final fetcher = FakeManifestFetcher(
      manifest: sampleManifest(versionCode: 1),
    );
    final controller = _manualController(fetcher: fetcher);
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);

    expect(find.text('v1.0.0（1）'), findsOneWidget);
    await tapVisible(tester, find.byKey(const Key('check-update-button')));
    await tester.pumpAndSettle();
    expect(find.text('已是最新版本（v1.0.0）'), findsOneWidget);
    expect(find.byKey(const Key('update-dialog')), findsNothing);
    expect(fetcher.fetchCount, 1);
  });

  testWidgets('手动检查失败时展示失败原因', (tester) async {
    final controller = _manualController(
      fetcher: FakeManifestFetcher(
        error: const UpdateNetworkException('无法连接更新服务器'),
      ),
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);

    await tapVisible(tester, find.byKey(const Key('check-update-button')));
    await tester.pumpAndSettle();
    expect(find.text('检查更新失败：无法连接更新服务器'), findsOneWidget);
    expect(find.byKey(const Key('update-dialog')), findsNothing);
  });

  testWidgets('发现新版本弹窗展示版本/大小/截断说明，「稍后」关闭不下载', (tester) async {
    final downloader = FakeApkDownloader(chunks: 2, persistFiles: false);
    final longNotes = '更新说明' * 100;
    final controller = _manualController(
      fetcher: FakeManifestFetcher(
        manifest: sampleManifest(
          versionName: '1.2.3',
          versionCode: 4,
          size: 12345678,
          releaseNotes: longNotes,
        ),
      ),
      downloader: downloader,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    expect(
      find.descendant(
        of: find.byKey(const Key('update-dialog')),
        matching: find.text('发现新版本 v1.2.3'),
      ),
      findsOneWidget,
    );
    expect(find.text('更新包大小：11.8 MB'), findsOneWidget);
    final notesText = tester.widget<Text>(
      find.byKey(const Key('update-release-notes')),
    );
    expect(notesText.data!.length, 301);
    expect(notesText.data!.endsWith('…'), isTrue);
    expect(find.byKey(const Key('update-later')), findsOneWidget);
    expect(find.byKey(const Key('update-download')), findsOneWidget);

    await tester.tap(find.byKey(const Key('update-later')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update-dialog')), findsNothing);
    expect(downloader.downloadCount, 0);
    expect(controller.promptManifest, isNull);
  });

  testWidgets('启动后自动检查发现新版本时自动弹出更新弹窗', (tester) async {
    final fetcher = FakeManifestFetcher(manifest: sampleManifest());
    final controller = buildUpdateController(
      platform: FakeAppUpdatePlatform(),
      fetcher: fetcher,
      downloader: FakeApkDownloader(chunks: 2, persistFiles: false),
      settingsStore: InMemoryUpdateSettingsStore(),
      baseDirectoryProvider: () async => _uiBaseDirectory(),
      cleanupOnInitialize: false,
    );
    await pumpXiaoyaoApp(tester, updateController: controller);
    await tester.pumpAndSettle();

    expect(fetcher.fetchCount, 1);
    expect(find.byKey(const Key('update-dialog')), findsOneWidget);
    expect(find.text('发现新版本 v1.0.1'), findsOneWidget);
    // 不点击「下载更新」，直接关闭避免测试结束时仍有弹窗。
    await tester.tap(find.byKey(const Key('update-later')));
    await tester.pumpAndSettle();
  });

  testWidgets('下载显示进度，校验通过后拉起系统安装器并断言 Intent 参数', (tester) async {
    final platform = FakeAppUpdatePlatform(canInstall: true);
    final downloader = FakeApkDownloader(
      chunks: 4,
      chunkDelay: const Duration(milliseconds: 100),
      persistFiles: false,
    );
    final controller = _manualController(
      platform: platform,
      fetcher: FakeManifestFetcher(
        manifest: sampleManifest(
          versionName: '1.0.1',
          versionCode: 2,
          size: 400,
        ),
      ),
      downloader: downloader,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 150));
    expect(
      find.byKey(const Key('update-download-progress-text')),
      findsOneWidget,
    );
    expect(find.textContaining('%'), findsOneWidget);
    expect(find.byKey(const Key('update-cancel-download')), findsOneWidget);

    await tester.pump(const Duration(seconds: 1));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('update-dialog')), findsNothing);
    expect(platform.launchedSpecs, hasLength(1));
    final spec = platform.launchedSpecs.single;
    final expectedFile = downloader.fileNames.single;
    expect(
      spec.uri,
      'content://com.xiaoyao.xiaoyao_mobile.fileprovider/update_apks/$expectedFile',
    );
    expect(spec.authority, 'com.xiaoyao.xiaoyao_mobile.fileprovider');
    expect(spec.mimeType, 'application/vnd.android.package-archive');
    expect(
      spec.flags,
      containsAll(<String>[
        'FLAG_GRANT_READ_URI_PERMISSION',
        'FLAG_ACTIVITY_NEW_TASK',
      ]),
    );
    expect(expectedFile, contains('v2'));
    expect(find.text('已打开系统安装器，请按提示完成安装'), findsOneWidget);
  });

  testWidgets('移动网络 + 仅 Wi-Fi：先提示确认，取消不下载，继续后正常下载', (tester) async {
    final platform = FakeAppUpdatePlatform(onWifi: false, canInstall: true);
    final downloader = FakeApkDownloader(chunks: 2, persistFiles: false);
    final controller = _manualController(
      platform: platform,
      fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      downloader: downloader,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pumpAndSettle();
    expect(
      find.descendant(
        of: find.byKey(const Key('update-dialog')),
        matching: find.textContaining('当前正在使用移动网络'),
      ),
      findsOneWidget,
    );
    expect(find.byKey(const Key('update-mobile-cancel')), findsOneWidget);
    expect(find.byKey(const Key('update-mobile-continue')), findsOneWidget);
    expect(downloader.downloadCount, 0);

    // 取消：不下载并关闭弹窗
    await tester.tap(find.byKey(const Key('update-mobile-cancel')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update-dialog')), findsNothing);
    expect(downloader.downloadCount, 0);

    // 再次检查并选择继续下载
    await _openNewVersionDialog(tester);
    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('update-mobile-continue')));
    await tester.pumpAndSettle();
    expect(downloader.downloadCount, 1);
    expect(platform.launchedSpecs, hasLength(1));
  });

  testWidgets('校验失败提示「更新包校验失败」，可手动重试', (tester) async {
    final platform = FakeAppUpdatePlatform(canInstall: true);
    final downloader = FakeApkDownloader(
      behavior: FakeDownloadBehavior.checksumMismatch,
      chunks: 2,
      persistFiles: false,
    );
    final controller = _manualController(
      platform: platform,
      fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      downloader: downloader,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update-download-error')), findsOneWidget);
    expect(find.text('更新包校验失败'), findsOneWidget);
    expect(find.byKey(const Key('update-retry')), findsOneWidget);
    expect(platform.launchedSpecs, isEmpty);
    expect(downloader.downloadCount, 1);

    downloader.behavior = FakeDownloadBehavior.success;
    await tester.tap(find.byKey(const Key('update-retry')));
    await tester.pumpAndSettle();
    expect(downloader.downloadCount, 2);
    expect(find.byKey(const Key('update-dialog')), findsNothing);
    expect(platform.launchedSpecs, hasLength(1));
  });

  testWidgets('下载中断失败后弹窗展示错误并可重试', (tester) async {
    final platform = FakeAppUpdatePlatform(canInstall: true);
    final downloader = FakeApkDownloader(
      behavior: FakeDownloadBehavior.networkError,
      chunks: 2,
      persistFiles: false,
    );
    final controller = _manualController(
      platform: platform,
      fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      downloader: downloader,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pumpAndSettle();
    expect(find.text('下载失败：网络连接中断'), findsOneWidget);
    expect(find.byKey(const Key('update-retry')), findsOneWidget);
    expect(platform.launchedSpecs, isEmpty);
  });

  testWidgets('下载中取消：显示已取消并可关闭弹窗', (tester) async {
    final downloader = FakeApkDownloader(
      chunks: 20,
      chunkDelay: const Duration(milliseconds: 100),
      persistFiles: false,
    );
    final controller = _manualController(
      downloader: downloader,
      fetcher: FakeManifestFetcher(manifest: sampleManifest(size: 2048)),
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 150));
    expect(find.byKey(const Key('update-cancel-download')), findsOneWidget);

    await tester.tap(find.byKey(const Key('update-cancel-download')));
    await tester.pump(const Duration(milliseconds: 200));
    await tester.pumpAndSettle();
    expect(find.text('已取消下载，未完成的文件已清理。'), findsOneWidget);
    expect(find.byKey(const Key('update-cancelled-close')), findsOneWidget);

    await tester.tap(find.byKey(const Key('update-cancelled-close')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update-dialog')), findsNothing);
  });

  testWidgets('未授权安装未知应用：弹权限引导，去设置后回到前台自动继续安装', (tester) async {
    final platform = FakeAppUpdatePlatform(onWifi: true, canInstall: false);
    final downloader = FakeApkDownloader(chunks: 2, persistFiles: false);
    final controller = _manualController(
      platform: platform,
      fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      downloader: downloader,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('update-permission-dialog')), findsOneWidget);
    expect(find.text('需要安装权限'), findsOneWidget);
    expect(platform.launchedSpecs, isEmpty);
    expect(controller.pendingInstallPath, isNotNull);

    await tester.tap(find.byKey(const Key('update-permission-settings')));
    await tester.pumpAndSettle();
    expect(platform.permissionSettingsOpenCount, 1);
    expect(find.byKey(const Key('update-permission-dialog')), findsNothing);

    // 用户在系统设置中授权后返回前台
    platform.canInstall = true;
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(platform.launchedSpecs, hasLength(1));
    expect(controller.pendingInstallPath, isNull);
    expect(find.text('已打开系统安装器，请按提示完成安装'), findsOneWidget);
  });

  testWidgets('权限引导弹窗点取消：放弃待安装状态', (tester) async {
    final platform = FakeAppUpdatePlatform(onWifi: true, canInstall: false);
    final controller = _manualController(
      platform: platform,
      fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      downloader: FakeApkDownloader(chunks: 2, persistFiles: false),
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);
    await _openNewVersionDialog(tester);

    await tester.tap(find.byKey(const Key('update-download')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update-permission-dialog')), findsOneWidget);

    await tester.tap(find.byKey(const Key('update-permission-cancel')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('update-permission-dialog')), findsNothing);
    expect(controller.pendingInstallPath, isNull);
    expect(controller.downloadedApkPath, isNull);
    expect(platform.launchedSpecs, isEmpty);
  });

  testWidgets('设置开关与更新源地址可修改、持久化并恢复默认', (tester) async {
    final store = InMemoryUpdateSettingsStore(
      const UpdateSettings(autoCheck: false),
    );
    final controller = buildUpdateController(
      platform: FakeAppUpdatePlatform(),
      fetcher: FakeManifestFetcher(),
      downloader: FakeApkDownloader(chunks: 2, persistFiles: false),
      settingsStore: store,
      baseDirectoryProvider: () async => _uiBaseDirectory(),
      cleanupOnInitialize: false,
    );
    await _pumpAppWithUpdate(tester, controller);
    await _openUpdatePage(tester);

    expect(store.snapshot!.autoCheck, isFalse);
    await tapVisible(tester, find.byKey(const Key('auto-check-switch')));
    await tester.pumpAndSettle();
    expect(store.snapshot!.autoCheck, isTrue);

    await tapVisible(tester, find.byKey(const Key('wifi-only-switch')));
    await tester.pumpAndSettle();
    expect(store.snapshot!.wifiOnly, isFalse);

    // 非法 URL 被拒绝且不保存
    await tester.enterText(
      find.byKey(const Key('manifest-url-field')),
      'http://example.com/latest.json',
    );
    await tapVisible(tester, find.byKey(const Key('save-manifest-url-button')));
    await tester.pumpAndSettle();
    expect(find.textContaining('必须为 https 链接'), findsOneWidget);
    expect(store.snapshot!.manifestUrl, defaultUpdateManifestUrl);

    // 合法 URL 保存成功
    await tester.enterText(
      find.byKey(const Key('manifest-url-field')),
      'https://example.com/update/latest.json',
    );
    await tapVisible(tester, find.byKey(const Key('save-manifest-url-button')));
    await tester.pumpAndSettle();
    expect(find.text('更新源地址已保存'), findsOneWidget);
    expect(
      store.snapshot!.manifestUrl,
      'https://example.com/update/latest.json',
    );

    // 恢复默认
    await tapVisible(
      tester,
      find.byKey(const Key('reset-manifest-url-button')),
    );
    await tester.pumpAndSettle();
    expect(find.text('已恢复默认更新源地址'), findsOneWidget);
    expect(store.snapshot!.manifestUrl, defaultUpdateManifestUrl);
    final field = tester.widget<TextField>(
      find.byKey(const Key('manifest-url-field')),
    );
    expect(field.controller!.text, defaultUpdateManifestUrl);
  });

  testWidgets('页面在 initialize 完成前打开：完成后回填已保存的更新源地址', (tester) async {
    final store = _DelayedUpdateSettingsStore();
    final controller = buildUpdateController(
      platform: FakeAppUpdatePlatform(),
      fetcher: FakeManifestFetcher(),
      downloader: FakeApkDownloader(chunks: 2, persistFiles: false),
      settingsStore: store,
      baseDirectoryProvider: () async => _uiBaseDirectory(),
      cleanupOnInitialize: false,
    );
    await pumpXiaoyaoApp(
      tester,
      updateController: controller,
      initializeUpdateController: false,
    );
    await _openUpdatePage(tester);

    final fieldFinder = find.byKey(const Key('manifest-url-field'));
    expect(
      tester.widget<TextField>(fieldFinder).controller!.text,
      defaultUpdateManifestUrl,
    );

    store.completer.complete(
      const UpdateSettings(
        autoCheck: false,
        manifestUrl: 'https://saved.example.com/update/latest.json',
      ),
    );
    await tester.pumpAndSettle();
    expect(
      tester.widget<TextField>(fieldFinder).controller!.text,
      'https://saved.example.com/update/latest.json',
    );
    expect(
      controller.settings.manifestUrl,
      'https://saved.example.com/update/latest.json',
    );
  });

  testWidgets('页面在 initialize 完成前用户已编辑地址：完成后不覆盖用户输入', (tester) async {
    final store = _DelayedUpdateSettingsStore();
    final controller = buildUpdateController(
      platform: FakeAppUpdatePlatform(),
      fetcher: FakeManifestFetcher(),
      downloader: FakeApkDownloader(chunks: 2, persistFiles: false),
      settingsStore: store,
      baseDirectoryProvider: () async => _uiBaseDirectory(),
      cleanupOnInitialize: false,
    );
    await pumpXiaoyaoApp(
      tester,
      updateController: controller,
      initializeUpdateController: false,
    );
    await _openUpdatePage(tester);

    const typedUrl = 'https://typed.example.com/latest.json';
    await tester.enterText(
      find.byKey(const Key('manifest-url-field')),
      typedUrl,
    );
    await tester.pump();

    store.completer.complete(
      const UpdateSettings(
        autoCheck: false,
        manifestUrl: 'https://saved.example.com/update/latest.json',
      ),
    );
    await tester.pumpAndSettle();
    expect(
      tester
          .widget<TextField>(find.byKey(const Key('manifest-url-field')))
          .controller!
          .text,
      typedUrl,
    );
  });
}
