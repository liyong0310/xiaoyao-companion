import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_store.dart';
import 'package:xiaoyao_mobile/models/jetson_config.dart';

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

    test('文件不存在时返回 null', () async {
      final store = FileConfigStore(
        file: File('${tempDir.path}${Platform.pathSeparator}config.json'),
      );
      expect(await store.load(), isNull);
    });

    test('保存后可重新读取，清空后删除文件', () async {
      final file = File('${tempDir.path}${Platform.pathSeparator}sub${Platform.pathSeparator}config.json');
      final store = FileConfigStore(file: file);
      const config = JetsonConfig(
        host: 'jetson.local',
        port: 8181,
        streamPath: '/stream',
        authToken: 'local-token',
      );
      await store.save(config);
      expect(await file.exists(), isTrue);

      final reloadedStore = FileConfigStore(file: file);
      expect(await reloadedStore.load(), config);

      await reloadedStore.clear();
      expect(await file.exists(), isFalse);
      expect(await reloadedStore.load(), isNull);
    });

    test('文件内容损坏时返回 null 而不抛异常', () async {
      final file = File('${tempDir.path}${Platform.pathSeparator}broken.json');
      await file.writeAsString('{not-valid-json');
      final store = FileConfigStore(file: file);
      expect(await store.load(), isNull);
    });
  });
}
