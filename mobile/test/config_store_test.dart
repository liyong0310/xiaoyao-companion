import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/config/secret_store.dart';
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

void main() {
  group('JetsonConfig', () {
    test('toJson/fromJson 往返保持字段一致', () {
      const config = JetsonConfig(
        host: '192.168.1.50',
        port: 8080,
        streamPath: '/video',
        authToken: 'token-123',
      );
      final restored = JetsonConfig.fromJson(config.toJson());
      expect(restored, config);
      expect(restored!.hasAuthToken, isTrue);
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
        useTls: true,
      );
      expect(config.scheme, 'https');
      expect(config.baseUrl, 'https://jetson.local:9443');
      expect(
        config.streamEndpoint.toString(),
        'https://jetson.local:9443/stream',
      );
      final restored = JetsonConfig.fromJson(config.toJson());
      expect(restored, config);
      expect(restored!.useTls, isTrue);
      final legacy = JetsonConfig.fromJson(<String, dynamic>{
        'host': '192.168.1.50',
        'port': 8080,
      });
      expect(legacy!.useTls, isFalse);
      expect(config.copyWith(useTls: false).useTls, isFalse);
      expect(config.toString(), isNot(contains('secret')));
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
  });
}
