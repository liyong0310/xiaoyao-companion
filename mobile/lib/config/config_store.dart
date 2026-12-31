import 'dart:convert';
import 'dart:io';

import '../models/jetson_config.dart';

/// 连接配置的本地存储抽象，便于测试与后续替换为 shared_preferences / 安全存储。
abstract class ConfigStore {
  Future<JetsonConfig?> load();

  Future<void> save(JetsonConfig config);

  Future<void> clear();
}

/// 内存实现，主要用于单元测试与 widget 测试。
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

/// 基于 `dart:io` 的本地 JSON 文件实现（第一阶段不引入额外依赖）。
///
/// 默认写入系统临时/缓存目录下的 `xiaoyao_mobile/config.json`；后续若需更可靠的持久化，
/// 可替换为 shared_preferences 或 platform 应用文档目录，只需实现 [ConfigStore] 接口。
class FileConfigStore implements ConfigStore {
  FileConfigStore({File? file}) : _file = file ?? _defaultFile();

  final File _file;

  static File _defaultFile() {
    final separator = Platform.pathSeparator;
    final directory = '${Directory.systemTemp.path}${separator}xiaoyao_mobile';
    return File('$directory${separator}config.json');
  }

  @override
  Future<JetsonConfig?> load() async {
    try {
      if (!await _file.exists()) return null;
      final raw = await _file.readAsString();
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) return null;
      return JetsonConfig.fromJson(decoded);
    } catch (_) {
      // 文件损坏或不可读时视为未配置，避免阻塞应用启动。
      return null;
    }
  }

  @override
  Future<void> save(JetsonConfig config) async {
    await _file.parent.create(recursive: true);
    await _file.writeAsString(jsonEncode(config.toJson()), flush: true);
  }

  @override
  Future<void> clear() async {
    if (await _file.exists()) {
      await _file.delete();
    }
  }
}
