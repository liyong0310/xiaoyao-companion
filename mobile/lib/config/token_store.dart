import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// 敏感信息存储抽象（当前用于保存 Jetson 访问令牌）。
///
/// 非敏感连接配置（host/port/streamPath）由 `ConfigStore` 写入普通文件，
/// 访问令牌单独通过 [SecretStore] 保存，避免明文落盘。
abstract class SecretStore {
  Future<String?> read(String key);

  Future<void> write(String key, String value);

  Future<void> delete(String key);
}

/// 内存实现，用于单元测试与 widget 测试。
class InMemorySecretStore implements SecretStore {
  InMemorySecretStore([Map<String, String>? initialValues])
    : _values = <String, String>{...?initialValues};

  final Map<String, String> _values;

  @override
  Future<String?> read(String key) async => _values[key];

  @override
  Future<void> write(String key, String value) async {
    _values[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    _values.remove(key);
  }

  Map<String, String> snapshot() => Map<String, String>.unmodifiable(_values);
}

/// 基于 `flutter_secure_storage` 的实现：
/// Android 使用 Keystore 加密存储，iOS/macOS 使用 Keychain。
class SecureSecretStore implements SecretStore {
  SecureSecretStore({FlutterSecureStorage? storage})
    : _storage = storage ?? const FlutterSecureStorage();

  final FlutterSecureStorage _storage;

  @override
  Future<String?> read(String key) => _storage.read(key: key);

  @override
  Future<void> write(String key, String value) =>
      _storage.write(key: key, value: value);

  @override
  Future<void> delete(String key) => _storage.delete(key: key);
}
