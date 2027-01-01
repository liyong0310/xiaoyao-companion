import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/update/update_exceptions.dart';
import 'package:xiaoyao_mobile/update/update_format.dart';
import 'package:xiaoyao_mobile/update/update_manifest.dart';
import 'package:xiaoyao_mobile/update/update_url_policy.dart';

Map<String, Object?> _validJson({Map<String, Object?>? overrides}) {
  final base = <String, Object?>{
    'versionName': '1.0.1',
    'versionCode': 2,
    'apkUrl': 'https://github.com/liyong0310/xiaoyao-companion/releases/download/v1.0.1/xiaoyao-mobile-v1.0.1.apk',
    'sha256': List<String>.filled(64, 'a').join(),
    'size': 12345678,
    'releaseNotes': '修复若干问题',
    'publishedAt': '2027-01-02T00:00:00Z',
  };
  if (overrides != null) base.addAll(overrides);
  return base;
}

void main() {
  group('UpdateManifest.parse', () {
    test('解析合法清单的全部字段', () {
      final manifest = UpdateManifest.parse(jsonEncode(_validJson()));
      expect(manifest.versionName, '1.0.1');
      expect(manifest.versionCode, 2);
      expect(
        manifest.apkUrl,
        'https://github.com/liyong0310/xiaoyao-companion/releases/download/v1.0.1/xiaoyao-mobile-v1.0.1.apk',
      );
      expect(manifest.sha256, List<String>.filled(64, 'a').join());
      expect(manifest.size, 12345678);
      expect(manifest.releaseNotes, '修复若干问题');
      expect(manifest.publishedAt, '2027-01-02T00:00:00Z');
    });

    test('可选字段缺失时使用空字符串与 0 大小', () {
      final json = _validJson()
        ..remove('size')
        ..remove('releaseNotes')
        ..remove('publishedAt');
      final manifest = UpdateManifest.parse(jsonEncode(json));
      expect(manifest.size, 0);
      expect(manifest.releaseNotes, '');
      expect(manifest.publishedAt, '');
    });

    test('versionName 前后空白会被 trim', () {
      final manifest = UpdateManifest.parse(
        jsonEncode(_validJson(overrides: {'versionName': ' 1.0.2 '})),
      );
      expect(manifest.versionName, '1.0.2');
    });

    test('非法 JSON 或顶层不是对象时报格式错误', () {
      expect(
        () => UpdateManifest.parse('{not json'),
        throwsA(
          isA<UpdateFormatException>().having(
            (e) => e.message,
            'message',
            contains('JSON'),
          ),
        ),
      );
      expect(
        () => UpdateManifest.parse('[]'),
        throwsA(isA<UpdateFormatException>()),
      );
    });

    test('versionName 为空或类型错误时报错', () {
      for (final value in <Object?>['', '   ', null, 123]) {
        expect(
          () => UpdateManifest.parse(
            jsonEncode(_validJson(overrides: {'versionName': value})),
          ),
          throwsA(isA<UpdateFormatException>()),
          reason: 'versionName=$value',
        );
      }
    });

    test('versionCode 必须为正整数', () {
      for (final value in <Object?>[0, -1, '2', 2.5, null]) {
        expect(
          () => UpdateManifest.parse(
            jsonEncode(_validJson(overrides: {'versionCode': value})),
          ),
          throwsA(
            isA<UpdateFormatException>().having(
              (e) => e.message,
              'message',
              contains('versionCode'),
            ),
          ),
          reason: 'versionCode=$value',
        );
      }
    });

    test('apkUrl 必须为非空 https 链接', () {
      for (final value in <Object?>[
        '',
        '   ',
        null,
        'http://example.com/a.apk',
        'ftp://example.com/a.apk',
        'not-a-url',
        123,
      ]) {
        expect(
          () => UpdateManifest.parse(
            jsonEncode(_validJson(overrides: {'apkUrl': value})),
          ),
          throwsA(isA<UpdateFormatException>()),
          reason: 'apkUrl=$value',
        );
      }
    });

    test('sha256 必须为 64 位小写十六进制', () {
      final invalid = <Object?>[
        '',
        'abc',
        List<String>.filled(64, 'A').join(),
        List<String>.filled(63, 'a').join(),
        List<String>.filled(64, 'g').join(),
        List<String>.filled(65, 'a').join(),
        null,
      ];
      for (final value in invalid) {
        expect(
          () => UpdateManifest.parse(
            jsonEncode(_validJson(overrides: {'sha256': value})),
          ),
          throwsA(
            isA<UpdateFormatException>().having(
              (e) => e.message,
              'message',
              contains('sha256'),
            ),
          ),
          reason: 'sha256=$value',
        );
      }
    });

    test('size 必须为非负整数', () {
      for (final value in <Object?>[-1, '123', 1.5]) {
        expect(
          () => UpdateManifest.parse(
            jsonEncode(_validJson(overrides: {'size': value})),
          ),
          throwsA(isA<UpdateFormatException>()),
          reason: 'size=$value',
        );
      }
      expect(
        UpdateManifest.parse(jsonEncode(_validJson(overrides: {'size': 0})))
            .size,
        0,
      );
    });

    test('releaseNotes/publishedAt 类型错误时报错', () {
      expect(
        () => UpdateManifest.parse(
          jsonEncode(_validJson(overrides: {'releaseNotes': 123})),
        ),
        throwsA(isA<UpdateFormatException>()),
      );
      expect(
        () => UpdateManifest.parse(
          jsonEncode(_validJson(overrides: {'publishedAt': true})),
        ),
        throwsA(isA<UpdateFormatException>()),
      );
    });

    test('测试策略只对 loopback 放行 http', () {
      final manifest = UpdateManifest.parse(
        jsonEncode(
          _validJson(overrides: {'apkUrl': 'http://127.0.0.1:8080/a.apk'}),
        ),
        policy: const UpdateUrlPolicy(allowInsecureLoopback: true),
      );
      expect(manifest.apkUrl, 'http://127.0.0.1:8080/a.apk');
      expect(
        () => UpdateManifest.parse(
          jsonEncode(
            _validJson(overrides: {'apkUrl': 'http://example.com/a.apk'}),
          ),
          policy: const UpdateUrlPolicy(allowInsecureLoopback: true),
        ),
        throwsA(isA<UpdateFormatException>()),
      );
    });
  });

  group('versionCode 比较', () {
    final manifest = UpdateManifest.parse(
      jsonEncode(_validJson(overrides: {'versionCode': 2})),
    );

    test('更高 versionCode 视为新版本', () {
      expect(manifest.isNewerThan(1), isTrue);
    });

    test('相同 versionCode 不视为新版本', () {
      expect(manifest.isNewerThan(2), isFalse);
    });

    test('更低 versionCode 不视为新版本', () {
      expect(manifest.isNewerThan(3), isFalse);
    });
  });

  group('UpdateUrlPolicy', () {
    test('严格策略仅允许 https', () {
      const policy = UpdateUrlPolicy.strict;
      expect(
        policy.validate('https://example.com/latest.json', field: '更新源地址'),
        Uri.parse('https://example.com/latest.json'),
      );
      expect(
        () => policy.validate('http://example.com/latest.json', field: '更新源地址'),
        throwsA(
          isA<UpdateFormatException>().having(
            (e) => e.message,
            'message',
            contains('必须为 https 链接'),
          ),
        ),
      );
      expect(
        () => policy.validate(
          'http://127.0.0.1:8080/latest.json',
          field: '更新源地址',
        ),
        throwsA(isA<UpdateFormatException>()),
      );
      expect(
        () => policy.validate('', field: '更新源地址'),
        throwsA(isA<UpdateFormatException>()),
      );
      expect(
        () => policy.validate('https://', field: '更新源地址'),
        throwsA(isA<UpdateFormatException>()),
      );
    });

    test('测试策略只放行 loopback http', () {
      const policy = UpdateUrlPolicy(allowInsecureLoopback: true);
      expect(policy.isValid('http://127.0.0.1:1/a', field: 'x'), isTrue);
      expect(policy.isValid('http://localhost:1/a', field: 'x'), isTrue);
      expect(policy.isValid('http://[::1]:1/a', field: 'x'), isTrue);
      expect(policy.isValid('http://192.168.1.5/a', field: 'x'), isFalse);
      expect(policy.isValid('https://example.com/a', field: 'x'), isTrue);
    });
  });

  group('格式化工具', () {
    test('formatBytes', () {
      expect(formatBytes(0), '0 B');
      expect(formatBytes(512), '512 B');
      expect(formatBytes(1024), '1.0 KB');
      expect(formatBytes(12345678), '11.8 MB');
      expect(formatBytes(2 * 1024 * 1024 * 1024), '2.0 GB');
    });

    test('truncateReleaseNotes 截断长说明', () {
      expect(truncateReleaseNotes('  短说明  '), '短说明');
      expect(truncateReleaseNotes(''), '');
      final long = 'a' * 400;
      final truncated = truncateReleaseNotes(long);
      expect(truncated.length, 301);
      expect(truncated.endsWith('…'), isTrue);
    });

    test('downloadPercent', () {
      expect(downloadPercent(50, 0), 0);
      expect(downloadPercent(50, 100), 50);
      expect(downloadPercent(120, 100), 100);
      expect(downloadPercent(-1, 100), 0);
    });
  });
}
