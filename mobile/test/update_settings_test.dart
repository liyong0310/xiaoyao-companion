import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/update/update_settings.dart';

void main() {
  group('UpdateSettings', () {
    test('默认值：自动检查开、仅 Wi-Fi 下载开、默认清单地址', () {
      const settings = UpdateSettings();
      expect(settings.autoCheck, isTrue);
      expect(settings.wifiOnly, isTrue);
      expect(settings.manifestUrl, defaultUpdateManifestUrl);
      expect(settings.lastCheckedAtMs, isNull);
    });

    test('JSON 往返', () {
      const settings = UpdateSettings(
        autoCheck: false,
        wifiOnly: false,
        manifestUrl: 'https://example.com/latest.json',
        lastCheckedAtMs: 123456,
      );
      final restored = UpdateSettings.fromJson(settings.toJson());
      expect(restored.autoCheck, isFalse);
      expect(restored.wifiOnly, isFalse);
      expect(restored.manifestUrl, 'https://example.com/latest.json');
      expect(restored.lastCheckedAtMs, 123456);
    });

    test('非法字段回退默认值', () {
      final restored = UpdateSettings.fromJson(<String, dynamic>{
        'autoCheck': 'yes',
        'wifiOnly': 1,
        'manifestUrl': 'http://insecure.example.com/latest.json',
        'lastCheckedAtMs': -5,
      });
      expect(restored.autoCheck, isTrue);
      expect(restored.wifiOnly, isTrue);
      expect(restored.manifestUrl, defaultUpdateManifestUrl);
      expect(restored.lastCheckedAtMs, isNull);
    });

    test('copyWith 保留未修改字段', () {
      const base = UpdateSettings(lastCheckedAtMs: 42);
      final updated = base.copyWith(wifiOnly: false);
      expect(updated.autoCheck, isTrue);
      expect(updated.wifiOnly, isFalse);
      expect(updated.manifestUrl, defaultUpdateManifestUrl);
      expect(updated.lastCheckedAtMs, 42);
    });
  });

  group('FileUpdateSettingsStore', () {
    late Directory directory;
    late FileUpdateSettingsStore store;

    setUp(() async {
      directory = await Directory.systemTemp.createTemp(
        'xiaoyao_update_settings_',
      );
      addTearDown(() async {
        if (await directory.exists()) {
          await directory.delete(recursive: true);
        }
      });
      store = FileUpdateSettingsStore(directoryProvider: () async => directory);
    });

    test('文件不存在时返回 null', () async {
      expect(await store.load(), isNull);
    });

    test('保存后可读回，且不残留临时文件', () async {
      const settings = UpdateSettings(
        autoCheck: false,
        wifiOnly: false,
        manifestUrl: 'https://example.com/update/latest.json',
        lastCheckedAtMs: 1700000000000,
      );
      await store.save(settings);
      final loaded = await store.load();
      expect(loaded, isNotNull);
      expect(loaded!.autoCheck, isFalse);
      expect(loaded.wifiOnly, isFalse);
      expect(loaded.manifestUrl, 'https://example.com/update/latest.json');
      expect(loaded.lastCheckedAtMs, 1700000000000);
      final names = await directory
          .list()
          .map((e) => e.uri.pathSegments.last)
          .toList();
      expect(names, <String>['update_settings.json']);
    });

    test('连续保存串行执行，最后一次生效', () async {
      await Future.wait([
        store.save(const UpdateSettings(autoCheck: false)),
        store.save(const UpdateSettings(autoCheck: true, wifiOnly: false)),
        store.save(const UpdateSettings(wifiOnly: false)),
      ]);
      final loaded = await store.load();
      expect(loaded, isNotNull);
      expect(loaded!.wifiOnly, isFalse);
    });

    test('文件损坏时返回 null 不抛异常', () async {
      final file = File(
        '${directory.path}${Platform.pathSeparator}update_settings.json',
      );
      await file.writeAsString('{broken json');
      expect(await store.load(), isNull);
    });

    test('存储中非法 URL 回退默认地址', () async {
      final file = File(
        '${directory.path}${Platform.pathSeparator}update_settings.json',
      );
      await file.writeAsString(
        '{"autoCheck":false,"wifiOnly":false,"manifestUrl":"http://evil.example.com/latest.json"}',
      );
      final loaded = await store.load();
      expect(loaded, isNotNull);
      expect(loaded!.manifestUrl, defaultUpdateManifestUrl);
      expect(loaded.autoCheck, isFalse);
    });
  });

  test('InMemoryUpdateSettingsStore 往返', () async {
    final store = InMemoryUpdateSettingsStore();
    expect(await store.load(), isNull);
    await store.save(const UpdateSettings(wifiOnly: false));
    expect((await store.load())!.wifiOnly, isFalse);
  });
}
