import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/update/app_update_controller.dart';
import 'package:xiaoyao_mobile/update/update_exceptions.dart';
import 'package:xiaoyao_mobile/update/update_platform.dart';
import 'package:xiaoyao_mobile/update/update_settings.dart';

import 'update_test_helpers.dart';

Future<void> _waitFor(
  bool Function() condition, {
  Duration timeout = const Duration(seconds: 3),
}) async {
  final deadline = DateTime.now().add(timeout);
  while (!condition()) {
    if (DateTime.now().isAfter(deadline)) {
      fail('等待条件超时');
    }
    await Future<void>.delayed(const Duration(milliseconds: 5));
  }
}

Directory _updateSubdir(Directory base) =>
    Directory('${base.path}${Platform.pathSeparator}$apkDownloadDirectoryName');

void main() {
  group('检查更新', () {
    test('发现新版本：versionCode 更大时设置提示并记录检查时间', () async {
      final platform = FakeAppUpdatePlatform(versionCode: 1);
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final store = InMemoryUpdateSettingsStore();
      final controller = buildUpdateController(
        platform: platform,
        fetcher: fetcher,
        settingsStore: store,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.currentVersion?.versionName, '1.0.0');
      expect(controller.currentVersion?.versionCode, 1);

      final result = await controller.checkForUpdate(manual: true);
      expect(result.outcome, UpdateCheckOutcome.updateAvailable);
      expect(result.isUpdateAvailable, isTrue);
      expect(result.message, contains('1.0.1'));
      expect(controller.promptManifest?.versionCode, 2);
      expect(controller.availableUpdate?.versionCode, 2);
      expect(fetcher.requestedUrls, <String>[defaultUpdateManifestUrl]);
      expect(controller.settings.lastCheckedAtMs, isNotNull);
      expect(store.snapshot?.lastCheckedAtMs, isNotNull);
    });

    test('相同或更旧 versionCode 提示已是最新版本，不弹更新提示', () async {
      for (final versionCode in <int>[1, 0]) {
        final platform = FakeAppUpdatePlatform(versionCode: 1);
        final fetcher = FakeManifestFetcher(
          manifest: sampleManifest(versionCode: versionCode),
        );
        final controller = buildUpdateController(
          platform: platform,
          fetcher: fetcher,
        );
        addTearDown(controller.dispose);
        final result = await controller.checkForUpdate(manual: true);
        expect(result.outcome, UpdateCheckOutcome.upToDate);
        expect(result.message, '已是最新版本（v1.0.0）');
        expect(controller.promptManifest, isNull);
      }
    });

    test('自动检查网络失败静默；手动检查返回失败原因', () async {
      final platform = FakeAppUpdatePlatform();
      final fetcher = FakeManifestFetcher(
        error: const UpdateNetworkException('无法连接更新服务器'),
      );
      final controller = buildUpdateController(
        platform: platform,
        fetcher: fetcher,
      );
      addTearDown(controller.dispose);

      final autoResult = await controller.checkForUpdate();
      expect(autoResult.outcome, UpdateCheckOutcome.failed);
      expect(autoResult.message, isNull);
      expect(controller.promptManifest, isNull);

      final manualResult = await controller.checkForUpdate(manual: true);
      expect(manualResult.outcome, UpdateCheckOutcome.failed);
      expect(manualResult.message, '检查更新失败：无法连接更新服务器');
    });

    test('清单格式错误在手动检查时展示具体原因', () async {
      final fetcher = FakeManifestFetcher(
        error: const UpdateFormatException('sha256 必须为 64 位小写十六进制字符串'),
      );
      final controller = buildUpdateController(fetcher: fetcher);
      addTearDown(controller.dispose);
      final result = await controller.checkForUpdate(manual: true);
      expect(result.outcome, UpdateCheckOutcome.failed);
      expect(result.message, '检查更新失败：sha256 必须为 64 位小写十六进制字符串');
    });

    test('不支持平台：不访问网络/目录，手动检查提示不支持且不崩溃', () async {
      var directoryAccessed = false;
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final controller = buildUpdateController(
        platform: const UnsupportedUpdatePlatform(),
        fetcher: fetcher,
        baseDirectoryProvider: () async {
          directoryAccessed = true;
          return Directory.systemTemp;
        },
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.isSupported, isFalse);
      expect(controller.currentVersion, isNull);
      expect(directoryAccessed, isFalse);

      final result = await controller.checkForUpdate(manual: true);
      expect(result.outcome, UpdateCheckOutcome.unsupported);
      expect(result.message, '当前平台不支持应用内更新');
      expect(fetcher.fetchCount, 0);
    });

    test('读取版本失败时手动检查报错、自动检查静默', () async {
      final platform = FakeAppUpdatePlatform()..versionReadFails = true;
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final controller = buildUpdateController(
        platform: platform,
        fetcher: fetcher,
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.currentVersion, isNull);

      final autoResult = await controller.checkForUpdate();
      expect(autoResult.outcome, UpdateCheckOutcome.skipped);
      final manualResult = await controller.checkForUpdate(manual: true);
      expect(manualResult.outcome, UpdateCheckOutcome.failed);
      expect(manualResult.message, '无法读取当前应用版本');
      expect(fetcher.fetchCount, 0);
    });
  });

  group('检查时机与节流', () {
    test('启动自动检查一次（受开关控制），重复启动不重复检查', () async {
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final controller = buildUpdateController(fetcher: fetcher);
      addTearDown(controller.dispose);

      await controller.onAppStarted();
      await _waitFor(() => fetcher.fetchCount == 1);
      await controller.onAppStarted();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(fetcher.fetchCount, 1);
    });

    test('关闭自动检查后启动/回前台都不检查', () async {
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final store = InMemoryUpdateSettingsStore(
        const UpdateSettings(autoCheck: false),
      );
      final controller = buildUpdateController(
        fetcher: fetcher,
        settingsStore: store,
      );
      addTearDown(controller.dispose);
      await controller.onAppStarted();
      await controller.onAppResumed();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(fetcher.fetchCount, 0);
    });

    test('回到前台：距上次检查不足 6 小时不查，超过 6 小时再查', () async {
      var now = DateTime.utc(2027, 1, 1, 8, 0, 0);
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final controller = buildUpdateController(
        fetcher: fetcher,
        clock: () => now,
      );
      addTearDown(controller.dispose);

      await controller.onAppStarted();
      await _waitFor(() => fetcher.fetchCount == 1);
      await _waitFor(() => controller.settings.lastCheckedAtMs != null);

      // 5 小时后回前台：不检查
      now = now.add(const Duration(hours: 5));
      await controller.onAppResumed();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(fetcher.fetchCount, 1);

      // 超过 6 小时后回前台：再检查一次
      now = now.add(const Duration(hours: 1, seconds: 1));
      await controller.onAppResumed();
      await _waitFor(() => fetcher.fetchCount == 2);
    });

    test('检查失败/超时不更新 lastCheckedAtMs，回到前台会自动重试', () async {
      final fetcher = FakeManifestFetcher(
        error: const UpdateNetworkException('检查更新超时，请稍后重试'),
      );
      final controller = buildUpdateController(fetcher: fetcher);
      addTearDown(controller.dispose);

      await controller.onAppStarted();
      await _waitFor(() => fetcher.fetchCount == 1 && !controller.isChecking);
      expect(controller.settings.lastCheckedAtMs, isNull);

      // 失败未记录检查时间，回前台应再次自动尝试（而不是等 6 小时）
      await controller.onAppResumed();
      await _waitFor(() => fetcher.fetchCount == 2 && !controller.isChecking);
      expect(controller.settings.lastCheckedAtMs, isNull);

      // 手动检查失败同样不更新
      final manual = await controller.checkForUpdate(manual: true);
      expect(manual.outcome, UpdateCheckOutcome.failed);
      expect(controller.settings.lastCheckedAtMs, isNull);
    });
  });

  group('设置持久化', () {
    test('开关与更新源地址可修改、校验并持久化，可恢复默认', () async {
      final store = InMemoryUpdateSettingsStore();
      final controller = buildUpdateController(settingsStore: store);
      addTearDown(controller.dispose);
      await controller.initialize();

      expect(controller.settings.autoCheck, isTrue);
      expect(controller.settings.wifiOnly, isTrue);
      expect(controller.settings.manifestUrl, defaultUpdateManifestUrl);

      await controller.setAutoCheck(false);
      await controller.setWifiOnly(false);
      expect(controller.settings.autoCheck, isFalse);
      expect(controller.settings.wifiOnly, isFalse);
      expect(store.snapshot?.autoCheck, isFalse);
      expect(store.snapshot?.wifiOnly, isFalse);

      final invalid = await controller.setManifestUrl(
        'http://example.com/latest.json',
      );
      expect(invalid, contains('https'));
      expect(controller.settings.manifestUrl, defaultUpdateManifestUrl);

      final valid = await controller.setManifestUrl(
        '  https://example.com/update/latest.json  ',
      );
      expect(valid, isNull);
      expect(
        controller.settings.manifestUrl,
        'https://example.com/update/latest.json',
      );
      expect(
        store.snapshot?.manifestUrl,
        'https://example.com/update/latest.json',
      );

      await controller.resetManifestUrl();
      expect(controller.settings.manifestUrl, defaultUpdateManifestUrl);
      expect(store.snapshot?.manifestUrl, defaultUpdateManifestUrl);
    });

    test('保存失败不影响当前会话设置', () async {
      final controller = buildUpdateController(
        settingsStore: _FailingUpdateSettingsStore(),
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      await controller.setAutoCheck(false);
      expect(controller.settings.autoCheck, isFalse);
    });
  });

  group('下载与校验', () {
    test('仅 Wi-Fi 下载开启且为移动网络时先要求确认，确认后才下载', () async {
      final platform = FakeAppUpdatePlatform(onWifi: false);
      final fetcher = FakeManifestFetcher(manifest: sampleManifest());
      final downloader = FakeApkDownloader();
      final controller = buildUpdateController(
        platform: platform,
        fetcher: fetcher,
        downloader: downloader,
      );
      addTearDown(controller.dispose);
      await controller.checkForUpdate(manual: true);

      final blocked = await controller.startDownload();
      expect(blocked, DownloadStartOutcome.needsMobileConfirm);
      expect(downloader.downloadCount, 0);
      expect(controller.downloadPhase, DownloadPhase.idle);

      final started = await controller.startDownload(allowMobile: true);
      expect(started, DownloadStartOutcome.started);
      await controller.activeDownload;
      expect(downloader.downloadCount, 1);
      expect(controller.downloadPhase, DownloadPhase.ready);
      expect(controller.downloadedApkPath, isNotNull);
      expect(File(controller.downloadedApkPath!).existsSync(), isTrue);
    });

    test('Wi-Fi 下或关闭仅 Wi-Fi 时直接下载', () async {
      // Wi-Fi 下直接下载
      final wifiController = buildUpdateController(
        platform: FakeAppUpdatePlatform(onWifi: true),
        fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      );
      addTearDown(wifiController.dispose);
      await wifiController.checkForUpdate(manual: true);
      expect(
        await wifiController.startDownload(),
        DownloadStartOutcome.started,
      );
      await wifiController.activeDownload;
      expect(wifiController.downloadPhase, DownloadPhase.ready);

      // 关闭仅 Wi-Fi 后，移动网络也直接下载
      final mobileController = buildUpdateController(
        platform: FakeAppUpdatePlatform(onWifi: false),
        settingsStore: InMemoryUpdateSettingsStore(
          const UpdateSettings(wifiOnly: false),
        ),
        fetcher: FakeManifestFetcher(manifest: sampleManifest()),
      );
      addTearDown(mobileController.dispose);
      await mobileController.checkForUpdate(manual: true);
      expect(
        await mobileController.startDownload(),
        DownloadStartOutcome.started,
      );
      await mobileController.activeDownload;
      expect(mobileController.downloadPhase, DownloadPhase.ready);
    });

    test('下载进度回调更新 received/total，文件名含 versionCode 且唯一', () async {
      final downloader = FakeApkDownloader(chunks: 4);
      final controller = buildUpdateController(
        fetcher: FakeManifestFetcher(
          manifest: sampleManifest(versionCode: 9, size: 400),
        ),
        downloader: downloader,
      );
      addTearDown(controller.dispose);
      await controller.checkForUpdate(manual: true);
      expect(await controller.startDownload(), DownloadStartOutcome.started);
      await controller.activeDownload;
      expect(controller.receivedBytes, 400);
      expect(controller.totalBytes, 400);
      expect(controller.downloadProgress, 1.0);
      expect(controller.downloadPhase, DownloadPhase.ready);
      expect(downloader.fileNames.single, contains('v9'));

      // 再次下载（同一时钟毫秒）仍生成不同文件名
      expect(await controller.startDownload(), DownloadStartOutcome.started);
      await controller.activeDownload;
      expect(downloader.fileNames.length, 2);
      expect(downloader.fileNames[0], isNot(downloader.fileNames[1]));
      expect(downloader.fileNames[1], contains('v9'));
    });

    test('校验失败：进入失败态并提示「更新包校验失败」，不自动重试', () async {
      final downloader = FakeApkDownloader(
        behavior: FakeDownloadBehavior.checksumMismatch,
      );
      final controller = buildUpdateController(
        fetcher: FakeManifestFetcher(manifest: sampleManifest()),
        downloader: downloader,
      );
      addTearDown(controller.dispose);
      await controller.checkForUpdate(manual: true);
      expect(await controller.startDownload(), DownloadStartOutcome.started);
      await controller.activeDownload;
      expect(controller.downloadPhase, DownloadPhase.failed);
      expect(controller.downloadError, '更新包校验失败');
      expect(controller.downloadedApkPath, isNull);
      expect(downloader.downloadCount, 1);

      // 手动重试可成功
      downloader.behavior = FakeDownloadBehavior.success;
      expect(await controller.startDownload(), DownloadStartOutcome.started);
      await controller.activeDownload;
      expect(controller.downloadPhase, DownloadPhase.ready);
      expect(downloader.downloadCount, 2);
    });

    test('下载中断失败提示并可手动重试', () async {
      final downloader = FakeApkDownloader(
        behavior: FakeDownloadBehavior.networkError,
      );
      final controller = buildUpdateController(
        fetcher: FakeManifestFetcher(manifest: sampleManifest()),
        downloader: downloader,
      );
      addTearDown(controller.dispose);
      await controller.checkForUpdate(manual: true);
      expect(await controller.startDownload(), DownloadStartOutcome.started);
      await controller.activeDownload;
      expect(controller.downloadPhase, DownloadPhase.failed);
      expect(controller.downloadError, '下载失败：网络连接中断');
      expect(downloader.downloadCount, 1);
    });

    test('取消下载：进入 cancelled 状态且不保留残留文件', () async {
      final baseDir = await createTempUpdateDir();
      final downloader = FakeApkDownloader(
        chunks: 30,
        chunkDelay: const Duration(milliseconds: 10),
      );
      final controller = buildUpdateController(
        fetcher: FakeManifestFetcher(manifest: sampleManifest()),
        downloader: downloader,
        baseDirectoryProvider: () async => baseDir,
      );
      addTearDown(controller.dispose);
      await controller.checkForUpdate(manual: true);
      expect(await controller.startDownload(), DownloadStartOutcome.started);
      await _waitFor(() => controller.receivedBytes > 0);
      controller.cancelDownload();
      await controller.activeDownload;
      expect(controller.downloadPhase, DownloadPhase.cancelled);
      expect(controller.downloadedApkPath, isNull);
      final subdir = _updateSubdir(baseDir);
      if (subdir.existsSync()) {
        expect(subdir.listSync(), isEmpty);
      }
    });

    test('没有可下载更新时返回 unavailable', () async {
      final controller = buildUpdateController();
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(
        await controller.startDownload(),
        DownloadStartOutcome.unavailable,
      );
    });

    test('不支持平台开始下载返回 unsupported', () async {
      final controller = buildUpdateController(
        platform: const UnsupportedUpdatePlatform(),
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(
        await controller.startDownload(),
        DownloadStartOutcome.unsupported,
      );
    });
  });

  group('安装引导', () {
    Future<AppUpdateController> readyController({
      required FakeAppUpdatePlatform platform,
      FakeApkDownloader? downloader,
    }) async {
      final controller = buildUpdateController(
        platform: platform,
        settingsStore: InMemoryUpdateSettingsStore(
          const UpdateSettings(autoCheck: false),
        ),
        fetcher: FakeManifestFetcher(manifest: sampleManifest(versionCode: 2)),
        downloader: downloader ?? FakeApkDownloader(chunks: 2),
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      await controller.checkForUpdate(manual: true);
      await controller.startDownload();
      await controller.activeDownload;
      expect(controller.downloadPhase, DownloadPhase.ready);
      return controller;
    }

    test('已授权时拉起安装器：断言 FileProvider uri / MIME / flags', () async {
      final platform = FakeAppUpdatePlatform(canInstall: true);
      final controller = await readyController(platform: platform);
      final path = controller.downloadedApkPath!;
      final fileName = path.split(Platform.pathSeparator).last;

      final outcome = await controller.installDownloaded();
      expect(outcome, InstallOutcome.launched);
      expect(platform.launchedSpecs, hasLength(1));
      final spec = platform.launchedSpecs.single;
      expect(spec.apkPath, path);
      expect(
        spec.uri,
        'content://com.xiaoyao.xiaoyao_mobile.fileprovider/update_apks/$fileName',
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
      expect(controller.downloadedApkPath, isNull);
      expect(controller.downloadPhase, DownloadPhase.idle);
      final notice = controller.takeNotice();
      expect(notice?.message, contains('已打开系统安装器'));
    });

    test('未授权「安装未知应用」：返回 needsPermission，不拉起安装器', () async {
      final platform = FakeAppUpdatePlatform(canInstall: false);
      final controller = await readyController(platform: platform);

      final outcome = await controller.installDownloaded();
      expect(outcome, InstallOutcome.needsPermission);
      expect(platform.launchedSpecs, isEmpty);
      expect(controller.pendingInstallPath, isNotNull);

      // 打开系统授权设置
      expect(await controller.openInstallPermissionSettings(), isTrue);
      expect(platform.permissionSettingsOpenCount, 1);

      // 授权后回到前台：自动重试安装
      platform.canInstall = true;
      await controller.onAppResumed();
      expect(platform.launchedSpecs, hasLength(1));
      expect(controller.pendingInstallPath, isNull);
      expect(controller.takeNotice()?.message, contains('已打开系统安装器'));
    });

    test('返回前台时仍未授权：不拉起安装器并提示', () async {
      final platform = FakeAppUpdatePlatform(canInstall: false);
      final controller = await readyController(platform: platform);
      await controller.installDownloaded();
      await controller.onAppResumed();
      expect(platform.launchedSpecs, isEmpty);
      expect(controller.takeNotice()?.message, contains('尚未允许'));

      // 用户取消权限弹窗：放弃待安装状态
      controller.abandonPendingInstall();
      expect(controller.pendingInstallPath, isNull);
      expect(controller.downloadedApkPath, isNull);
    });

    test('拉起安装器非权限失败：返回 failed，不保留待安装路径且回前台不重试/不提示', () async {
      final platform = FakeAppUpdatePlatform(
        canInstall: true,
        launchResult: false,
      );
      final controller = await readyController(platform: platform);
      final outcome = await controller.installDownloaded();
      expect(outcome, InstallOutcome.failed);
      expect(controller.pendingInstallPath, isNull);
      expect(platform.launchAttempts, 1);
      expect(controller.takeNotice(), isNull);

      await controller.onAppResumed();
      expect(platform.launchAttempts, 1);
      expect(controller.takeNotice(), isNull);
    });
  });

  group('旧 APK 清理', () {
    test('启动初始化时清理已下载的旧 APK 与 part 文件', () async {
      final baseDir = await createTempUpdateDir();
      final updateDir = _updateSubdir(baseDir);
      await updateDir.create(recursive: true);
      await File(
        '${updateDir.path}${Platform.pathSeparator}xiaoyao-mobile-v1-1-1.apk',
      ).writeAsString('old apk');
      await File('${updateDir.path}${Platform.pathSeparator}old.apk.part')
          .writeAsString('partial');
      await File('${updateDir.path}${Platform.pathSeparator}keep.txt')
          .writeAsString('keep');

      final controller = buildUpdateController(
        baseDirectoryProvider: () async => baseDir,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      final names = updateDir
          .listSync()
          .map((e) => e.uri.pathSegments.last)
          .toList();
      expect(names, <String>['keep.txt']);
    });
  });
}

class _FailingUpdateSettingsStore implements UpdateSettingsStore {
  @override
  Future<UpdateSettings?> load() async => null;

  @override
  Future<void> save(UpdateSettings settings) async =>
      throw const FileSystemException('disk full');
}
