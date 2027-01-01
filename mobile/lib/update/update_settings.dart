import 'dart:convert';
import 'dart:io';

import 'update_url_policy.dart';

/// 默认更新清单地址（GitHub Releases 最新正式 Release 的 latest.json 资产）。
const String defaultUpdateManifestUrl =
    'https://github.com/liyong0310/xiaoyao-companion/releases/latest/download/latest.json';

/// 回到前台后自动检查更新的最小间隔（6 小时）。
const Duration updateResumeCheckInterval = Duration(hours: 6);

/// 更新功能本地设置。
class UpdateSettings {
  const UpdateSettings({
    this.autoCheck = true,
    this.wifiOnly = true,
    this.manifestUrl = defaultUpdateManifestUrl,
    this.lastCheckedAtMs,
  });

  /// 自动检查更新（默认开）。
  final bool autoCheck;

  /// 仅 Wi-Fi 下载（默认开）。
  final bool wifiOnly;

  /// 更新清单地址（默认 [defaultUpdateManifestUrl]）。
  final String manifestUrl;

  /// 上次检查更新时间（毫秒时间戳），用于回到前台后 6 小时节流。
  final int? lastCheckedAtMs;

  static UpdateSettings fromJson(Map<String, dynamic> json) {
    final rawAuto = json['autoCheck'];
    final rawWifi = json['wifiOnly'];
    final rawUrl = json['manifestUrl'];
    final rawLast = json['lastCheckedAtMs'];

    String resolvedUrl = defaultUpdateManifestUrl;
    if (rawUrl is String) {
      final trimmed = rawUrl.trim();
      if (UpdateUrlPolicy.strict.isValid(trimmed, field: '更新源地址')) {
        resolvedUrl = trimmed;
      }
    }

    return UpdateSettings(
      autoCheck: rawAuto is bool ? rawAuto : true,
      wifiOnly: rawWifi is bool ? rawWifi : true,
      manifestUrl: resolvedUrl,
      lastCheckedAtMs: rawLast is int && rawLast > 0 ? rawLast : null,
    );
  }

  Map<String, Object?> toJson() => <String, Object?>{
    'autoCheck': autoCheck,
    'wifiOnly': wifiOnly,
    'manifestUrl': manifestUrl,
    'lastCheckedAtMs': lastCheckedAtMs,
  };

  UpdateSettings copyWith({
    bool? autoCheck,
    bool? wifiOnly,
    String? manifestUrl,
    int? lastCheckedAtMs,
  }) {
    return UpdateSettings(
      autoCheck: autoCheck ?? this.autoCheck,
      wifiOnly: wifiOnly ?? this.wifiOnly,
      manifestUrl: manifestUrl ?? this.manifestUrl,
      lastCheckedAtMs: lastCheckedAtMs ?? this.lastCheckedAtMs,
    );
  }
}

/// 更新设置的本地存储抽象，便于测试注入内存实现。
abstract class UpdateSettingsStore {
  Future<UpdateSettings?> load();

  Future<void> save(UpdateSettings settings);
}

/// 内存实现（单元测试与 widget 测试使用）。
class InMemoryUpdateSettingsStore implements UpdateSettingsStore {
  InMemoryUpdateSettingsStore([this._settings]);

  UpdateSettings? _settings;

  UpdateSettings? get snapshot => _settings;

  @override
  Future<UpdateSettings?> load() async => _settings;

  @override
  Future<void> save(UpdateSettings settings) async {
    _settings = settings;
  }
}

/// 文件实现：写入应用支持目录的 JSON 文件（复用已有 `path_provider`，不新增
/// `shared_preferences` 依赖）。非敏感数据，采用临时文件 + rename 原子替换；
/// 同一实例上的写入串行执行。
class FileUpdateSettingsStore implements UpdateSettingsStore {
  FileUpdateSettingsStore({
    required this.directoryProvider,
    this.fileName = 'update_settings.json',
  });

  final Future<Directory> Function() directoryProvider;
  final String fileName;

  static int _tempCounter = 0;
  Future<void> _pending = Future<void>.value();

  Future<T> _serialize<T>(Future<T> Function() action) {
    final result = _pending.then((_) => action());
    _pending = result.then<void>((_) {}, onError: (Object _) {});
    return result;
  }

  Future<File> _file() async {
    final directory = await directoryProvider();
    return File('${directory.path}${Platform.pathSeparator}$fileName');
  }

  @override
  Future<UpdateSettings?> load() async {
    try {
      final file = await _file();
      if (!await file.exists()) return null;
      final raw = await file.readAsString();
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) return null;
      return UpdateSettings.fromJson(decoded);
    } catch (_) {
      // 文件损坏或不可读时回退默认设置，不阻塞启动。
      return null;
    }
  }

  @override
  Future<void> save(UpdateSettings settings) =>
      _serialize(() => _save(settings));

  Future<void> _save(UpdateSettings settings) async {
    final file = await _file();
    await file.parent.create(recursive: true);
    final suffix =
        '$pid.${DateTime.now().microsecondsSinceEpoch}.${_tempCounter++}';
    final tempFile = File('${file.path}.$suffix.tmp');
    try {
      await tempFile.writeAsString(jsonEncode(settings.toJson()), flush: true);
      try {
        await tempFile.rename(file.path);
      } catch (_) {
        // Windows 等平台无法直接覆盖目标文件：先备份旧文件再替换，失败时还原。
        final backup = File('${file.path}.$suffix.bak');
        final hadExisting = await file.exists();
        if (hadExisting) {
          await file.rename(backup.path);
        }
        try {
          await tempFile.rename(file.path);
        } catch (_) {
          if (hadExisting && await backup.exists()) {
            try {
              await backup.rename(file.path);
            } catch (_) {}
          }
          rethrow;
        }
        if (hadExisting && await backup.exists()) {
          try {
            await backup.delete();
          } catch (_) {}
        }
      }
    } catch (_) {
      try {
        if (await tempFile.exists()) {
          await tempFile.delete();
        }
      } catch (_) {}
      rethrow;
    }
  }
}
