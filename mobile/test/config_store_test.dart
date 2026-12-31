import 'dart:convert';
import 'dart:io';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/config/token_store.dart';
import 'package:xiaoyao_mobile/domain/camera_stream_info.dart';
import 'package:xiaoyao_mobile/domain/jetson_config.dart';

class _ThrowingSecretStore implements SecretStore {
  @override
  Future<String?> read(String key) async => throw StateError('unavailable');

  @override
  Future<void> write(String key, String value) async =>
      throw StateError('unavailable');

  @override
  Future<void> delete(String key) async => throw StateError('unavailable');
}

class _ThrowingWriteSecretStore implements SecretStore {
  _ThrowingWriteSecretStore([Map<String, String>? initialValues])
    : _values = <String, String>{...?initialValues};

  final Map<String, String> _values;

  @override
  Future<String?> read(String key) async => _values[key];

  @override
  Future<void> write(String key, String value) async =>
      throw StateError('write failed');

  @override
  Future<void> delete(String key) async {
    _values.remove(key);
  }
}

class _ReadThrowingSecretStore implements SecretStore {
  _ReadThrowingSecretStore([Map<String, String>? initialValues])
    : values = <String, String>{...?initialValues};

  final Map<String, String> values;

  @override
  Future<String?> read(String key) async => throw StateError('read failed');

  @override
  Future<void> write(String key, String value) async {
    values[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    values.remove(key);
  }
}

class _DelayedWriteSecretStore implements SecretStore {
  final Map<String, String> values = <String, String>{};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async {
    if (value == 'token-a') {
      await Future<void>.delayed(const Duration(milliseconds: 40));
    }
    values[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    values.remove(key);
  }
}

void main() {
  group('JetsonConfig', () {
    test('toJson/fromJson 往返保持字段一致', () {
      const config = JetsonConfig(
        host: '192.168.1.50',
        port: 8080,
        streamPath: '/video',
        authToken: 'token-123',
      );
      final restored = JetsonConfig.fromJson(
        config.toJson(includeAuthToken: true),
      );
      expect(restored, config);
      expect(restored!.hasAuthToken, isTrue);
    });

    test('toJson 默认不输出 authToken，显式 includeAuthToken 才包含', () {
      const config = JetsonConfig(
        host: 'jetson.local',
        port: 8080,
        streamPath: '/stream',
        authToken: 'secret-token',
      );
      final publicJson = config.toJson();
      expect(publicJson.containsKey('authToken'), isFalse);
      expect(jsonEncode(publicJson), isNot(contains('secret-token')));
      expect(JetsonConfig.fromJson(publicJson)?.authToken, isNull);

      final fullJson = config.toJson(includeAuthToken: true);
      expect(fullJson['authToken'], 'secret-token');
      expect(JetsonConfig.fromJson(fullJson), config);

      // 全空格令牌视为未配置，不输出 authToken；带首尾空白的令牌按 trim 后输出。
      const blankToken = JetsonConfig(
        host: 'jetson.local',
        port: 8080,
        authToken: '   ',
      );
      expect(
        blankToken.toJson(includeAuthToken: true).containsKey('authToken'),
        isFalse,
      );
      const paddedToken = JetsonConfig(
        host: 'jetson.local',
        port: 8080,
        authToken: '  secret-token  ',
      );
      expect(
        paddedToken.toJson(includeAuthToken: true)['authToken'],
        'secret-token',
      );
    });

    test('streamPath 允许留空，不会回填 /stream', () {
      const config = JetsonConfig(host: '192.168.1.50', port: 8080);
      expect(config.streamPath, '');
      final restored = JetsonConfig.fromJson(<String, dynamic>{
        'host': '192.168.1.50',
        'port': 8080,
      });
      expect(restored, isNotNull);
      expect(restored!.streamPath, '');
      expect(restored.streamEndpoint.toString(), 'http://192.168.1.50:8080');
      expect(
        JetsonConfig.fromJson(<String, dynamic>{
          'host': '192.168.1.50',
          'port': 8080,
          'streamPath': '',
        })!.streamPath,
        '',
      );
    });

    test('fromJson 对非法数据返回 null', () {
      expect(JetsonConfig.fromJson(<String, dynamic>{}), isNull);
      expect(
        JetsonConfig.fromJson(<String, dynamic>{
          'host': '',
          'port': 8080,
        }),
        isNull,
      );
      expect(
        JetsonConfig.fromJson(<String, dynamic>{
          'host': '192.168.1.50',
          'port': 0,
        }),
        isNull,
      );
      expect(
        JetsonConfig.fromJson(<String, dynamic>{
          'host': '192.168.1.50',
          'port': 70000,
        }),
        isNull,
      );
      expect(
        JetsonConfig.fromJson(<String, dynamic>{
          'host': '192.168.1.50',
          'port': '8080',
        }),
        isNull,
      );
    });

    test('streamEndpoint 由配置拼接且不含令牌', () {
      const config = JetsonConfig(
        host: 'jetson.local',
        port: 9000,
        streamPath: '/camera/stream',
        authToken: 'secret',
      );
      expect(
        config.streamEndpoint.toString(),
        'http://jetson.local:9000/camera/stream',
      );
      expect(config.streamEndpoint.query, isEmpty);
      expect(config.baseUrl, 'http://jetson.local:9000');
      expect(config.displayAddress, 'jetson.local:9000');
    });

    test('useTls 预留开关切换 http/https 并随 JSON 往返', () {
      const config = JetsonConfig(
        host: 'jetson.local',
        port: 9443,
        streamPath: '/stream',
        authToken: 'secret-token',
        useTls: true,
      );
      expect(config.scheme, 'https');
      expect(config.baseUrl, 'https://jetson.local:9443');
      expect(
        config.streamEndpoint.toString(),
        'https://jetson.local:9443/stream',
      );
      final restored = JetsonConfig.fromJson(
        config.toJson(includeAuthToken: true),
      );
      expect(restored, config);
      expect(restored!.useTls, isTrue);
      final legacy = JetsonConfig.fromJson(<String, dynamic>{
        'host': '192.168.1.50',
        'port': 8080,
      });
      expect(legacy!.useTls, isFalse);
      expect(config.copyWith(useTls: false).useTls, isFalse);
      expect(config.toString(), isNot(contains('secret-token')));
      expect(config.toString(), contains('hasAuthToken: true'));
    });
  });

  group('CameraStreamInfo', () {
    test('toString 对 authToken 脱敏，仅输出 hasAuthToken', () {
      final info = CameraStreamInfo(
        endpoint: Uri.parse('http://jetson.local:8080/stream'),
        protocol: 'MJPEG',
        authToken: 'secret-token',
      );
      final text = info.toString();
      expect(text, isNot(contains('secret-token')));
      expect(text, contains('hasAuthToken: true'));
      expect(text, contains('http://jetson.local:8080/stream'));
      expect(text, contains('MJPEG'));

      final noToken = CameraStreamInfo(
        endpoint: Uri.parse('http://jetson.local:8080/stream'),
        protocol: 'MJPEG',
      );
      expect(noToken.toString(), contains('hasAuthToken: false'));
    });
  });

  group('SecureSecretStore', () {
    test('默认在 macOS 使用传统 Keychain，不依赖 keychain-access-groups', () {
      final store = SecureSecretStore();
      final options = store.storage.mOptions;
      expect(options, isA<MacOsOptions>());
      expect((options as MacOsOptions).usesDataProtectionKeychain, isFalse);
    });

    test('支持注入自定义 FlutterSecureStorage', () {
      const custom = FlutterSecureStorage();
      expect(SecureSecretStore(storage: custom).storage, same(custom));
    });
  });

  group('InMemoryConfigStore', () {
    test('保存、读取与清空', () async {
      final store = InMemoryConfigStore();
      expect(await store.load(), isNull);
      const config = JetsonConfig(host: '192.168.1.50', port: 8080);
      await store.save(config);
      expect(await store.load(), config);
      await store.clear();
      expect(await store.load(), isNull);
    });
  });

  group('FileConfigStore', () {
    late Directory tempDir;

    setUp(() async {
      tempDir = await Directory.systemTemp.createTemp('xiaoyao_config_test_');
    });

    tearDown(() async {
      if (await tempDir.exists()) {
        await tempDir.delete(recursive: true);
      }
    });

    FileConfigStore buildStore({
      SecretStore? secretStore,
      String fileName = 'config.json',
    }) {
      return FileConfigStore(
        directoryProvider: () async => tempDir,
        secretStore: secretStore ?? InMemorySecretStore(),
        fileName: fileName,
      );
    }

    test('文件不存在时返回 null', () async {
      final store = buildStore();
      expect(await store.load(), isNull);
    });

    test('配置写入支持目录文件，令牌写入安全存储且不落盘明文', () async {
      final secretStore = InMemorySecretStore();
      final store = buildStore(secretStore: secretStore);
      const config = JetsonConfig(
        host: 'jetson.local',
        port: 8181,
        streamPath: '/stream',
        authToken: 'local-token',
      );
      await store.save(config);

      final file = File(
        '${tempDir.path}${Platform.pathSeparator}config.json',
      );
      expect(await file.exists(), isTrue);
      final raw = await file.readAsString();
      expect(raw.contains('local-token'), isFalse);
      expect(raw.contains('authToken'), isFalse);
      final decoded = jsonDecode(raw) as Map<String, dynamic>;
      expect(decoded['host'], 'jetson.local');
      expect(decoded['port'], 8181);
      expect(decoded['streamPath'], '/stream');
      expect(
        secretStore.snapshot()[FileConfigStore.authTokenKey],
        'local-token',
      );

      final reloadedSecret = InMemorySecretStore(secretStore.snapshot());
      final reloadedStore = buildStore(secretStore: reloadedSecret);
      expect(await reloadedStore.load(), config);

      await reloadedStore.clear();
      expect(await file.exists(), isFalse);
      expect(await reloadedStore.load(), isNull);
      expect(reloadedSecret.snapshot(), isEmpty);
    });

    test('保存无令牌配置会删除旧令牌', () async {
      final secretStore = InMemorySecretStore();
      final store = buildStore(secretStore: secretStore);
      await store.save(
        const JetsonConfig(
          host: '192.168.1.50',
          port: 8080,
          authToken: 'old-token',
        ),
      );
      expect(secretStore.snapshot(), isNotEmpty);

      await store.save(const JetsonConfig(host: '192.168.1.50', port: 8080));
      expect(secretStore.snapshot(), isEmpty);
      final loaded = await buildStore(
        secretStore: InMemorySecretStore(secretStore.snapshot()),
      ).load();
      expect(loaded?.hasAuthToken, isFalse);
      expect(loaded?.streamPath, '');
    });

    test('安全存储不可用时仍可读取基础配置（不含令牌）', () async {
      final store = buildStore(secretStore: InMemorySecretStore());
      await store.save(
        const JetsonConfig(
          host: '192.168.1.50',
          port: 8080,
          streamPath: '/stream',
        ),
      );
      final degraded = buildStore(secretStore: _ThrowingSecretStore());
      final loaded = await degraded.load();
      expect(loaded, isNotNull);
      expect(loaded!.host, '192.168.1.50');
      expect(loaded.authToken, isNull);
    });

    test('文件内容损坏时返回 null 而不抛异常', () async {
      final file = File('${tempDir.path}${Platform.pathSeparator}broken.json');
      await file.writeAsString('{not-valid-json');
      final store = buildStore(fileName: 'broken.json');
      expect(await store.load(), isNull);
    });

    test('load 会剥离磁盘 JSON 中残留的明文 authToken', () async {
      final file = File('${tempDir.path}${Platform.pathSeparator}config.json');
      await file.writeAsString(
        jsonEncode(<String, dynamic>{
          'host': 'jetson.local',
          'port': 8080,
          'streamPath': '/stream',
          'authToken': 'legacy-plaintext-token',
        }),
      );
      final store = buildStore(secretStore: InMemorySecretStore());
      final loaded = await store.load();
      expect(loaded, isNotNull);
      expect(loaded!.host, 'jetson.local');
      expect(loaded.authToken, isNull);
      expect(loaded.hasAuthToken, isFalse);
      expect(loaded.toString(), isNot(contains('legacy-plaintext-token')));
    });

    test('load 叠加安全存储令牌，安全存储优先于磁盘残留令牌', () async {
      final file = File('${tempDir.path}${Platform.pathSeparator}config.json');
      await file.writeAsString(
        jsonEncode(<String, dynamic>{
          'host': 'jetson.local',
          'port': 8080,
          'authToken': 'legacy-plaintext-token',
        }),
      );
      final store = buildStore(
        secretStore: InMemorySecretStore(<String, String>{
          FileConfigStore.authTokenKey: 'secure-token',
        }),
      );
      final loaded = await store.load();
      expect(loaded, isNotNull);
      expect(loaded!.authToken, 'secure-token');
    });

    test('安全存储写入失败时不覆盖已有配置文件，且不残留临时文件', () async {
      final secretStore = InMemorySecretStore();
      final store = buildStore(secretStore: secretStore);
      await store.save(const JetsonConfig(host: 'old.local', port: 8080));

      final failing = buildStore(
        secretStore: _ThrowingWriteSecretStore(secretStore.snapshot()),
      );
      await expectLater(
        failing.save(
          const JetsonConfig(
            host: 'new.local',
            port: 9000,
            authToken: 'new-token',
          ),
        ),
        throwsA(isA<StateError>()),
      );

      final file = File('${tempDir.path}${Platform.pathSeparator}config.json');
      final decoded =
          jsonDecode(await file.readAsString()) as Map<String, dynamic>;
      expect(decoded['host'], 'old.local');
      expect(decoded['port'], 8080);
      expect(secretStore.snapshot(), isEmpty);
      expect(
        tempDir.listSync().where((e) => e.path.endsWith('.tmp')),
        isEmpty,
      );
    });

    test('保存后不残留临时/备份文件，多次保存结果正确', () async {
      final store = buildStore(secretStore: InMemorySecretStore());
      await store.save(const JetsonConfig(host: 'a.local', port: 8080));
      await store.save(const JetsonConfig(host: 'b.local', port: 8081));

      final names = tempDir
          .listSync()
          .map((e) => e.uri.pathSegments.last)
          .toList();
      expect(names, <String>['config.json']);
      final file = File('${tempDir.path}${Platform.pathSeparator}config.json');
      final decoded =
          jsonDecode(await file.readAsString()) as Map<String, dynamic>;
      expect(decoded['host'], 'b.local');
      expect(decoded['port'], 8081);
    });

    test('clear 会同时清理文件与令牌', () async {
      final secretStore = InMemorySecretStore();
      final store = buildStore(secretStore: secretStore);
      await store.save(
        const JetsonConfig(
          host: '192.168.1.50',
          port: 8080,
          authToken: 'token',
        ),
      );
      await store.clear();
      expect(secretStore.snapshot(), isEmpty);
      expect(await store.load(), isNull);
    });

    test('文件替换失败时清理临时文件并回滚为旧令牌', () async {
      final secretStore = InMemorySecretStore(<String, String>{
        FileConfigStore.authTokenKey: 'old-token',
      });
      final store = buildStore(secretStore: secretStore);
      // 预先把配置路径占为目录，使临时文件 rename 到配置路径必然失败。
      await Directory('${tempDir.path}${Platform.pathSeparator}config.json')
          .create();

      await expectLater(
        store.save(
          const JetsonConfig(
            host: 'new.local',
            port: 9000,
            authToken: 'new-token',
          ),
        ),
        throwsA(isA<FileSystemException>()),
      );

      expect(secretStore.snapshot()[FileConfigStore.authTokenKey], 'old-token');
      expect(tempDir.listSync().where((e) => e.path.endsWith('.tmp')), isEmpty);
    });

    test('文件替换失败且原本无令牌时，回滚清空新写入的令牌', () async {
      final secretStore = InMemorySecretStore();
      final store = buildStore(secretStore: secretStore);
      await Directory('${tempDir.path}${Platform.pathSeparator}config.json')
          .create();

      await expectLater(
        store.save(
          const JetsonConfig(
            host: 'new.local',
            port: 9000,
            authToken: 'new-token',
          ),
        ),
        throwsA(isA<FileSystemException>()),
      );

      expect(secretStore.snapshot(), isEmpty);
      expect(tempDir.listSync().where((e) => e.path.endsWith('.tmp')), isEmpty);
    });

    test('旧令牌读取失败时，文件替换失败不会误删新写入的令牌', () async {
      final secretStore = _ReadThrowingSecretStore();
      final store = buildStore(secretStore: secretStore);
      await Directory('${tempDir.path}${Platform.pathSeparator}config.json')
          .create();

      await expectLater(
        store.save(
          const JetsonConfig(
            host: 'new.local',
            port: 9000,
            authToken: 'new-token',
          ),
        ),
        throwsA(isA<FileSystemException>()),
      );

      expect(secretStore.values[FileConfigStore.authTokenKey], 'new-token');
      expect(tempDir.listSync().where((e) => e.path.endsWith('.tmp')), isEmpty);
    });

    test('并发 save 在实例内串行执行，磁盘配置与安全存储保持一致', () async {
      final secretStore = _DelayedWriteSecretStore();
      final store = buildStore(secretStore: secretStore);
      const configA = JetsonConfig(
        host: 'a.local',
        port: 8080,
        authToken: 'token-a',
      );
      const configB = JetsonConfig(
        host: 'b.local',
        port: 9000,
        authToken: 'token-b',
      );

      await Future.wait(<Future<void>>[
        store.save(configA),
        store.save(configB),
      ]);

      final file = File('${tempDir.path}${Platform.pathSeparator}config.json');
      final decoded =
          jsonDecode(await file.readAsString()) as Map<String, dynamic>;
      expect(decoded['host'], 'b.local');
      expect(secretStore.values[FileConfigStore.authTokenKey], 'token-b');
      expect(
        tempDir.listSync().map((e) => e.uri.pathSegments.last).toList(),
        <String>['config.json'],
      );
      final loaded = await buildStore(
        secretStore: InMemorySecretStore(secretStore.values),
      ).load();
      expect(loaded, configB);
    });
  });
}
