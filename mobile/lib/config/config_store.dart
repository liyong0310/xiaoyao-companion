import 'dart:convert';
import 'dart:io';

import '../domain/jetson_config.dart';
import 'secret_store.dart';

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
      base = parsed;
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

  @override
  Future<void> save(JetsonConfig config) async {
    final file = await _configFile();
    await file.parent.create(recursive: true);
    // 先写临时文件再 rename，避免写入中断导致配置文件损坏（POSIX 上 rename 为原子替换）。
    final tempFile = File('${file.path}.tmp');
    final publicJson = config.copyWith(clearAuthToken: true).toJson();
    await tempFile.writeAsString(jsonEncode(publicJson), flush: true);
    try {
      await tempFile.rename(file.path);
    } catch (_) {
      if (await file.exists()) {
        await file.delete();
      }
      await tempFile.rename(file.path);
    }
    if (config.hasAuthToken) {
      await secretStore.write(authTokenKey, config.authToken!.trim());
    } else {
      await secretStore.delete(authTokenKey);
    }
  }

  @override
  Future<void> clear() async {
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
