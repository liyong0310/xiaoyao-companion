import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';

import 'apk_downloader.dart';
import 'update_exceptions.dart';
import 'update_http_client.dart';
import 'update_manifest.dart';
import 'update_platform.dart';
import 'update_settings.dart';
import 'update_url_policy.dart';

enum UpdateCheckOutcome {
  upToDate,
  updateAvailable,
  failed,
  unsupported,
  skipped,
}

/// 一次检查更新的结果；[message] 为可直接展示的中文提示（自动检查失败时为 null）。
class UpdateCheckResult {
  const UpdateCheckResult(this.outcome, {this.message, this.manifest});

  final UpdateCheckOutcome outcome;
  final String? message;
  final UpdateManifest? manifest;

  bool get isUpdateAvailable => outcome == UpdateCheckOutcome.updateAvailable;
}

enum DownloadPhase { idle, downloading, verifying, ready, failed, cancelled }

enum DownloadStartOutcome {
  started,
  needsMobileConfirm,
  unsupported,
  unavailable,
  busy,
}

enum InstallOutcome { launched, needsPermission, failed, unsupported }

class UpdateNotice {
  const UpdateNotice({required this.sequence, required this.message});

  final int sequence;
  final String message;
}

/// 应用更新状态控制器：检查更新、下载、SHA-256 校验、安装引导与设置持久化。
///
/// - 自动检查失败静默；手动检查返回失败原因；
/// - 下载/校验期间不阻塞 UI，取消或失败会清理临时文件；
/// - 不自动重试，由用户手动重试；
/// - 仅 Android 支持应用内更新，其他平台安全降级为提示。
class AppUpdateController extends ChangeNotifier {
  AppUpdateController({
    required this.platform,
    required this.settingsStore,
    required this.httpClient,
    required this.downloader,
    required this.baseDirectoryProvider,
    UpdateClock? clock,
    this.cleanupOnInitialize = true,
  }) : _clock = clock ?? DateTime.now;

  final AppUpdatePlatform platform;
  final UpdateSettingsStore settingsStore;
  final UpdateManifestFetcher httpClient;
  final UpdateApkDownloader downloader;

  /// 应用缓存/临时目录（Android 为 `getTemporaryDirectory()`），
  /// 实际下载文件写入其下的 `update_apks/` 子目录。
  final Future<Directory> Function() baseDirectoryProvider;

  /// 启动初始化时是否清理旧的更新 APK；widget 测试可关闭以避免真实文件 IO。
  final bool cleanupOnInitialize;

  final UpdateClock _clock;

  bool _initialized = false;
  bool _disposed = false;
  bool _checking = false;
  bool _startedTriggered = false;
  Future<void>? _initializeFuture;
  AppVersionInfo? _currentVersion;
  UpdateSettings _settings = const UpdateSettings();
  UpdateManifest? _availableUpdate;
  UpdateManifest? _promptManifest;
  DownloadPhase _downloadPhase = DownloadPhase.idle;
  UpdateManifest? _downloadManifest;
  int _receivedBytes = 0;
  int _totalBytes = 0;
  String? _downloadError;
  String? _downloadedApkPath;
  String? _pendingInstallPath;
  UpdateCancelToken? _cancelToken;
  Future<void>? _downloadFuture;
  String? _notice;
  int _noticeSeq = 0;
  int _fileNameSequence = 0;

  bool get initialized => _initialized;
  bool get isSupported => platform.isSupported;
  bool get isChecking => _checking;
  AppVersionInfo? get currentVersion => _currentVersion;
  UpdateSettings get settings => _settings;
  UpdateManifest? get availableUpdate => _availableUpdate;
  UpdateManifest? get promptManifest => _promptManifest;
  DownloadPhase get downloadPhase => _downloadPhase;
  UpdateManifest? get downloadManifest => _downloadManifest;
  int get receivedBytes => _receivedBytes;
  int get totalBytes => _totalBytes;
  String? get downloadError => _downloadError;
  String? get downloadedApkPath => _downloadedApkPath;
  String? get pendingInstallPath => _pendingInstallPath;
  Future<void>? get activeDownload => _downloadFuture;
  String? get notice => _notice;
  int get noticeSeq => _noticeSeq;

  double? get downloadProgress {
    if (_totalBytes <= 0) return null;
    final ratio = _receivedBytes / _totalBytes;
    if (ratio < 0) return 0;
    if (ratio > 1) return 1;
    return ratio;
  }

  bool get _isDownloadBusy =>
      _downloadPhase == DownloadPhase.downloading ||
      _downloadPhase == DownloadPhase.verifying;

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  void _emitNotice(String message) {
    _notice = message;
    _noticeSeq++;
    _notify();
  }

  /// 取出待展示的一次性提示（取出后清空，避免重复弹 SnackBar）。
  UpdateNotice? takeNotice() {
    final message = _notice;
    if (message == null) return null;
    final notice = UpdateNotice(sequence: _noticeSeq, message: message);
    _notice = null;
    return notice;
  }

  Future<void> initialize() => _initializeFuture ??= _doInitialize();

  Future<void> _doInitialize() async {
    UpdateSettings loaded = const UpdateSettings();
    try {
      loaded = await settingsStore.load() ?? const UpdateSettings();
    } catch (_) {
      loaded = const UpdateSettings();
    }
    if (_disposed) return;
    _settings = loaded;
    if (platform.isSupported) {
      try {
        _currentVersion = await platform.getAppVersion();
      } catch (_) {
        _currentVersion = null;
      }
      if (cleanupOnInitialize) {
        await _cleanupOldDownloads();
      }
    }
    if (_disposed) return;
    _initialized = true;
    _notify();
  }

  Future<Directory> _updateDirectory() async {
    final base = await baseDirectoryProvider();
    return Directory(
      '${base.path}${Platform.pathSeparator}$apkDownloadDirectoryName',
    );
  }

  Future<void> _cleanupOldDownloads() async {
    try {
      final directory = await _updateDirectory();
      await cleanupOldApks(directory);
    } catch (_) {
      // 清理失败不影响启动与更新功能。
    }
  }

  /// APP 启动后调用：若开启自动检查则检查一次（受设置开关控制）。
  Future<void> onAppStarted() async {
    await initialize();
    if (_disposed || !platform.isSupported) return;
    if (_startedTriggered) return;
    _startedTriggered = true;
    if (_settings.autoCheck) {
      unawaited(checkForUpdate());
    }
  }

  /// 回到前台时调用：重试待授权后的安装；若开启自动检查且距上次检查超过 6 小时则再次检查。
  Future<void> onAppResumed() async {
    await initialize();
    if (_disposed || !platform.isSupported) return;
    if (_pendingInstallPath != null) {
      await _retryPendingInstall();
    }
    if (_disposed || !_settings.autoCheck) return;
    if (_isDownloadBusy || _checking) return;
    final last = _settings.lastCheckedAtMs;
    final nowMs = _clock().millisecondsSinceEpoch;
    if (last == null ||
        nowMs - last >= updateResumeCheckInterval.inMilliseconds) {
      unawaited(checkForUpdate());
    }
  }

  Future<void> _recordCheckedAt() async {
    final updated = _settings.copyWith(
      lastCheckedAtMs: _clock().millisecondsSinceEpoch,
    );
    _settings = updated;
    try {
      await settingsStore.save(updated);
    } catch (_) {
      // 保存失败不影响本次检查结果。
    }
  }

  void _resetDownloadForNewPrompt() {
    if (_isDownloadBusy) return;
    _downloadPhase = DownloadPhase.idle;
    _downloadManifest = null;
    _receivedBytes = 0;
    _totalBytes = 0;
    _downloadError = null;
    _downloadedApkPath = null;
  }

  /// 检查更新。[manual] 为 true 时返回明确提示与失败原因；自动检查失败静默。
  Future<UpdateCheckResult> checkForUpdate({bool manual = false}) async {
    await initialize();
    if (_disposed) return const UpdateCheckResult(UpdateCheckOutcome.skipped);
    if (!platform.isSupported) {
      return const UpdateCheckResult(
        UpdateCheckOutcome.unsupported,
        message: '当前平台不支持应用内更新',
      );
    }
    if (!manual && !_settings.autoCheck) {
      return const UpdateCheckResult(UpdateCheckOutcome.skipped);
    }
    if (_checking) {
      return manual
          ? const UpdateCheckResult(
              UpdateCheckOutcome.failed,
              message: '正在检查更新，请稍候',
            )
          : const UpdateCheckResult(UpdateCheckOutcome.skipped);
    }
    final current = _currentVersion;
    if (current == null) {
      return manual
          ? const UpdateCheckResult(
              UpdateCheckOutcome.failed,
              message: '无法读取当前应用版本',
            )
          : const UpdateCheckResult(UpdateCheckOutcome.skipped);
    }

    _checking = true;
    _notify();
    try {
      final manifest = await httpClient.fetchManifest(_settings.manifestUrl);
      if (_disposed) return const UpdateCheckResult(UpdateCheckOutcome.skipped);
      if (manifest.isNewerThan(current.versionCode)) {
        _resetDownloadForNewPrompt();
        _availableUpdate = manifest;
        _promptManifest = manifest;
        // 仅在成功拿到清单并完成版本比较后记录检查时间；失败/超时不记录，
        // 避免短暂断网后 6 小时内回前台不再自动重试。
        await _recordCheckedAt();
        if (_disposed) {
          return const UpdateCheckResult(UpdateCheckOutcome.skipped);
        }
        _notify();
        return UpdateCheckResult(
          UpdateCheckOutcome.updateAvailable,
          manifest: manifest,
          message: manual ? '发现新版本 v${manifest.versionName}' : null,
        );
      }
      await _recordCheckedAt();
      if (_disposed) return const UpdateCheckResult(UpdateCheckOutcome.skipped);
      return UpdateCheckResult(
        UpdateCheckOutcome.upToDate,
        message: manual ? '已是最新版本（v${current.versionName}）' : null,
      );
    } on UpdateException catch (e) {
      // 检查失败/超时不更新 lastCheckedAtMs，回到前台（或下次自动检查）会重试。
      if (_disposed) return const UpdateCheckResult(UpdateCheckOutcome.skipped);
      return UpdateCheckResult(
        UpdateCheckOutcome.failed,
        message: manual ? '检查更新失败：${e.message}' : null,
      );
    } catch (_) {
      if (_disposed) return const UpdateCheckResult(UpdateCheckOutcome.skipped);
      return UpdateCheckResult(
        UpdateCheckOutcome.failed,
        message: manual ? '检查更新失败，请稍后重试' : null,
      );
    } finally {
      _checking = false;
      _notify();
    }
  }

  Future<void> _persistSettings(UpdateSettings updated) async {
    _settings = updated;
    _notify();
    try {
      await settingsStore.save(updated);
    } catch (_) {
      // 设置保存失败仅影响下次启动，不影响当前会话。
    }
  }

  Future<void> setAutoCheck(bool value) {
    return _persistSettings(_settings.copyWith(autoCheck: value));
  }

  Future<void> setWifiOnly(bool value) {
    return _persistSettings(_settings.copyWith(wifiOnly: value));
  }

  /// 修改更新源地址；仅接受合法 https 链接，失败返回错误文案且不保存。
  Future<String?> setManifestUrl(String raw) async {
    final trimmed = raw.trim();
    try {
      UpdateUrlPolicy.strict.validate(trimmed, field: '更新源地址');
    } on UpdateFormatException catch (e) {
      return e.message;
    }
    _clearPromptState();
    await _persistSettings(_settings.copyWith(manifestUrl: trimmed));
    return null;
  }

  Future<void> resetManifestUrl() async {
    _clearPromptState();
    await _persistSettings(
      _settings.copyWith(manifestUrl: defaultUpdateManifestUrl),
    );
  }

  void _clearPromptState() {
    _availableUpdate = null;
    _promptManifest = null;
    if (!_isDownloadBusy) {
      _resetDownloadForNewPrompt();
    }
  }

  /// 关闭新版本弹窗（「稍后」/下载流程结束）。
  void dismissPrompt() {
    _availableUpdate = null;
    _promptManifest = null;
    _notify();
  }

  /// 丢弃当前下载状态（用户关闭失败/取消弹窗）；下载进行中时忽略。
  void clearDownloadState() {
    if (_isDownloadBusy) return;
    _resetDownloadForNewPrompt();
    _pendingInstallPath = null;
    _notify();
  }

  /// 放弃待授权安装（权限弹窗点「取消」）。
  void abandonPendingInstall() {
    _pendingInstallPath = null;
    _downloadedApkPath = null;
    _resetDownloadForNewPrompt();
    _notify();
  }

  /// 开始下载当前可用更新。
  ///
  /// 已开启「仅 Wi-Fi 下载」且当前为移动网络时返回
  /// [DownloadStartOutcome.needsMobileConfirm]，由 UI 提示用户确认后再以
  /// `allowMobile: true` 重试；不会自动重试任何失败。
  Future<DownloadStartOutcome> startDownload({bool allowMobile = false}) async {
    await initialize();
    if (_disposed) return DownloadStartOutcome.unavailable;
    if (!platform.isSupported) return DownloadStartOutcome.unsupported;
    final manifest = _promptManifest ?? _availableUpdate;
    if (manifest == null) return DownloadStartOutcome.unavailable;
    if (_isDownloadBusy) return DownloadStartOutcome.busy;

    if (_settings.wifiOnly && !allowMobile) {
      bool onWifi;
      try {
        onWifi = await platform.isOnWifi();
      } catch (_) {
        onWifi = false;
      }
      if (!onWifi) return DownloadStartOutcome.needsMobileConfirm;
    }

    _resetDownloadForNewPrompt();
    _downloadManifest = manifest;
    _downloadPhase = DownloadPhase.downloading;
    _receivedBytes = 0;
    _totalBytes = manifest.size;
    _downloadError = null;
    final token = UpdateCancelToken();
    _cancelToken = token;
    _notify();
    _downloadFuture = _runDownload(manifest, token);
    return DownloadStartOutcome.started;
  }

  int _nextSequence() {
    _fileNameSequence++;
    return _fileNameSequence;
  }

  Future<void> _runDownload(
    UpdateManifest manifest,
    UpdateCancelToken token,
  ) async {
    final Directory directory;
    try {
      directory = await _updateDirectory();
    } catch (_) {
      _finishDownloadFailure('无法访问下载目录');
      if (identical(_cancelToken, token)) _cancelToken = null;
      return;
    }
    if (_disposed || token.isCancelled) {
      if (!_disposed) {
        _downloadPhase = token.isCancelled
            ? DownloadPhase.cancelled
            : DownloadPhase.idle;
        _notify();
      }
      if (identical(_cancelToken, token)) _cancelToken = null;
      return;
    }

    final fileName = buildUniqueApkFileName(
      versionCode: manifest.versionCode,
      versionName: manifest.versionName,
      timestampMs: _clock().millisecondsSinceEpoch,
      sequence: _nextSequence(),
    );

    try {
      final file = await downloader.downloadAndVerify(
        manifest: manifest,
        directory: directory,
        fileName: fileName,
        cancelToken: token,
        onProgress: (received, total) {
          if (_disposed || token.isCancelled) return;
          _receivedBytes = received;
          if (total > 0) _totalBytes = total;
          _notify();
        },
        onVerifying: () {
          if (_disposed || token.isCancelled) return;
          _downloadPhase = DownloadPhase.verifying;
          _notify();
        },
      );
      if (_disposed) return;
      if (token.isCancelled) {
        _downloadPhase = DownloadPhase.cancelled;
        _notify();
        return;
      }
      _downloadedApkPath = file.path;
      _downloadPhase = DownloadPhase.ready;
      _notify();
    } on UpdateCancelledException {
      if (_disposed) return;
      _downloadPhase = DownloadPhase.cancelled;
      _downloadError = null;
      _downloadedApkPath = null;
      _notify();
    } on UpdateChecksumException {
      _finishDownloadFailure('更新包校验失败');
    } on UpdateException catch (e) {
      _finishDownloadFailure(e.message);
    } catch (_) {
      _finishDownloadFailure('下载失败，请重试');
    } finally {
      if (identical(_cancelToken, token)) _cancelToken = null;
    }
  }

  void _finishDownloadFailure(String message) {
    if (_disposed) return;
    _downloadPhase = DownloadPhase.failed;
    _downloadError = message;
    _downloadedApkPath = null;
    _notify();
  }

  /// 取消进行中的下载/校验；底层连接会被中止并删除临时文件。
  void cancelDownload() {
    final token = _cancelToken;
    if (token == null) return;
    token.cancel();
  }

  /// 调起系统安装器；未授权「安装未知应用」时返回 needsPermission 并记录待安装包。
  Future<InstallOutcome> installDownloaded() async {
    final path = _downloadedApkPath;
    if (path == null) return InstallOutcome.failed;
    return _launchInstall(path);
  }

  Future<InstallOutcome> _launchInstall(String path) async {
    if (_disposed) return InstallOutcome.failed;
    if (!platform.isSupported) return InstallOutcome.unsupported;
    bool allowed;
    try {
      allowed = await platform.canRequestPackageInstalls();
    } catch (_) {
      allowed = false;
    }
    if (!allowed) {
      _pendingInstallPath = path;
      return InstallOutcome.needsPermission;
    }
    final ApkInstallSpec spec;
    try {
      spec = buildApkInstallSpec(path);
    } on UpdatePlatformException {
      _pendingInstallPath = null;
      return InstallOutcome.failed;
    }
    bool launched;
    try {
      launched = await platform.launchInstaller(spec);
    } catch (_) {
      launched = false;
    }
    if (!launched) {
      // 仅「未授权安装未知应用」才保留待安装路径以便回前台重试；
      // 其他启动安装器失败不设置待安装路径，避免每次回前台反复重试/弹失败提示。
      _pendingInstallPath = null;
      return InstallOutcome.failed;
    }
    _pendingInstallPath = null;
    _downloadedApkPath = null;
    _downloadPhase = DownloadPhase.idle;
    _downloadManifest = null;
    _receivedBytes = 0;
    _totalBytes = 0;
    _downloadError = null;
    _emitNotice('已打开系统安装器，请按提示完成安装');
    return InstallOutcome.launched;
  }

  Future<bool> openInstallPermissionSettings() async {
    if (!platform.isSupported) return false;
    try {
      return await platform.openInstallPermissionSettings();
    } catch (_) {
      return false;
    }
  }

  Future<void> _retryPendingInstall() async {
    final path = _pendingInstallPath;
    if (path == null) return;
    bool allowed;
    try {
      allowed = await platform.canRequestPackageInstalls();
    } catch (_) {
      allowed = false;
    }
    if (!allowed) {
      _emitNotice('尚未允许「安装未知应用」，请授权后再试');
      return;
    }
    final outcome = await _launchInstall(path);
    if (outcome == InstallOutcome.failed) {
      _emitNotice('无法启动系统安装器，请重试');
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _cancelToken?.cancel();
    super.dispose();
  }
}

typedef UpdateClock = DateTime Function();
