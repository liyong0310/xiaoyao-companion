import 'dart:convert';
import 'dart:io';

import '../domain/jetson_config.dart';
import 'token_store.dart';

/// 连接配置的本地存储抽象，便于测试与后续替换实现。
abstract class ConfigStore {
  Future<JetsonConfig?> load();

  Future<void> save(JetsonConfig config);

  Future<void> clear();
}

/// 内存实现，主要用于单元测试与 widget 测试（令牌同样仅保存在内存中）。
class InMemoryConfigStore implements ConfigStore {
  InMemoryConfigStore([this._config]);

  JetsonConfig? _config;

  @override
  Future<JetsonConfig?> load() async => _config;

  @override
  Future<void> save(JetsonConfig config) async {
    _config = config;
  }

  @override
  Future<void> clear() async {
    _config = null;
  }
}

/// 文件实现：非敏感配置写入应用支持目录的 JSON 文件，访问令牌单独存入 [SecretStore]。
///
/// - 目录由 [directoryProvider] 注入（正式运行使用 `path_provider` 的
///   `getApplicationSupportDirectory()`，测试使用临时目录），避免写入 `Directory.systemTemp` 缓存目录。
/// - 令牌默认使用 [SecureSecretStore]（`flutter_secure_storage`：Android Keystore / iOS Keychain），
///   不会出现在 JSON 文件中；测试注入 [InMemorySecretStore]。
class FileConfigStore implements ConfigStore {
  FileConfigStore({
    required this.directoryProvider,
    SecretStore? secretStore,
    this.fileName = 'config.json',
  }) : secretStore = secretStore ?? SecureSecretStore();

  final Future<Directory> Function() directoryProvider;
  final SecretStore secretStore;
  final String fileName;

  static const String authTokenKey = 'xiaoyao_jetson_auth_token';

  Future<File> _configFile() async {
    final directory = await directoryProvider();
    return File('${directory.path}${Platform.pathSeparator}$fileName');
  }

  @override
  Future<JetsonConfig?> load() async {
    final JetsonConfig base;
    try {
      final file = await _configFile();
      if (!await file.exists()) return null;
      final raw = await file.readAsString();
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) return null;
      final parsed = JetsonConfig.fromJson(decoded);
      if (parsed == null) return null;
      // 磁盘 JSON 中可能残留旧版本或被篡改的明文令牌，先剥离；令牌只信任安全存储。
      base = parsed.copyWith(clearAuthToken: true);
    } catch (_) {
      // 文件损坏或不可读时视为未配置，避免阻塞应用启动。
      return null;
    }
    try {
      final token = await secretStore.read(authTokenKey);
      if (token == null || token.trim().isEmpty) return base;
      return base.copyWith(authToken: token.trim());
    } catch (_) {
      // 安全存储暂不可用时仍返回非敏感配置，令牌视为未配置。
      return base;
    }
  }

  static int _tempCounter = 0;

  /// 同一实例上的 save/clear 串行执行，避免并发调用导致配置文件与安全存储不一致。
  Future<void> _pending = Future<void>.value();

  Future<T> _serialize<T>(Future<T> Function() action) {
    final result = _pending.then((_) => action());
    _pending = result.then<void>((_) {}, onError: (Object _) {});
    return result;
  }

  @override
  Future<void> save(JetsonConfig config) => _serialize(() => _save(config));

  Future<void> _save(JetsonConfig config) async {
    final file = await _configFile();
    await file.parent.create(recursive: true);
    final newToken = config.hasAuthToken ? config.authToken!.trim() : null;

    // 先写安全存储：若其失败，普通配置文件保持原样，避免出现「新配置 + 旧令牌」的半更新状态。
    String? previousToken;
    var previousTokenLoaded = false;
    try {
      previousToken = await secretStore.read(authTokenKey);
      previousTokenLoaded = true;
    } catch (_) {
      // 读取失败时无法得知原令牌，回滚阶段不主动写入或删除令牌，避免误删旧令牌。
      previousToken = null;
    }
    if (newToken != null) {
      await secretStore.write(authTokenKey, newToken);
    } else {
      await secretStore.delete(authTokenKey);
    }

    // 临时文件与备份文件共用同一次生成的唯一后缀（进程号 + 时间戳 + 递增序号）。
    final suffix =
        '$pid.${DateTime.now().microsecondsSinceEpoch}.${_tempCounter++}';
    final tempFile = File('${file.path}.$suffix.tmp');
    try {
      // 默认 toJson() 不包含 authToken；先写临时文件再 rename，避免写入中断导致配置文件损坏。
      await tempFile.writeAsString(jsonEncode(config.toJson()), flush: true);
      try {
        await tempFile.rename(file.path);
      } catch (_) {
        // Windows 等平台无法直接覆盖目标文件：先备份旧文件再替换，替换失败时还原。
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
      // 配置文件写入/替换失败时清理临时文件；仅在成功读取过旧令牌时回滚安全存储。
      try {
        if (await tempFile.exists()) {
          await tempFile.delete();
        }
      } catch (_) {}
      if (previousTokenLoaded) {
        try {
          if (previousToken != null && previousToken.trim().isNotEmpty) {
            await secretStore.write(authTokenKey, previousToken.trim());
          } else {
            await secretStore.delete(authTokenKey);
          }
        } catch (_) {}
      }
      rethrow;
    }
  }

  @override
  Future<void> clear() => _serialize(_clear);

  Future<void> _clear() async {
    try {
      final file = await _configFile();
      if (await file.exists()) {
        await file.delete();
      }
    } finally {
      await secretStore.delete(authTokenKey);
    }
  }
}
