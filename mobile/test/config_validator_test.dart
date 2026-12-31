import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/config/config_validator.dart';

void main() {
  group('ConfigValidator.validateHost', () {
    test('接受合法 IPv4 与主机名', () {
      for (final host in <String>[
        '192.168.1.50',
        '127.0.0.1',
        '10.0.0.255',
        'localhost',
        'jetson',
        'jetson.local',
        'my-jetson-01.lan',
        ' 192.168.1.50 ',
      ]) {
        expect(
          ConfigValidator.validateHost(host),
          isNull,
          reason: 'host=$host 应通过校验',
        );
      }
    });

    test('拒绝空值与非法格式', () {
      expect(ConfigValidator.validateHost(null), isNotNull);
      expect(ConfigValidator.validateHost(''), isNotNull);
      expect(ConfigValidator.validateHost('   '), isNotNull);
      expect(ConfigValidator.validateHost('http://192.168.1.50'), isNotNull);
      expect(ConfigValidator.validateHost('192.168.1.50:8080'), isNotNull);
      expect(ConfigValidator.validateHost('192.168.1.50/stream'), isNotNull);
      expect(ConfigValidator.validateHost('192.168.1'), isNotNull);
      expect(ConfigValidator.validateHost('999.1.1.1'), isNotNull);
      expect(ConfigValidator.validateHost('192.168.01.1'), isNotNull);
      expect(ConfigValidator.validateHost('host name'), isNotNull);
      expect(ConfigValidator.validateHost('-bad.local'), isNotNull);
      expect(ConfigValidator.validateHost('bad-.local'), isNotNull);
      expect(ConfigValidator.validateHost('bad..local'), isNotNull);
      expect(ConfigValidator.validateHost('bad_host.local'), isNotNull);
      expect(ConfigValidator.validateHost('a' * 254), isNotNull);
    });

    test('错误提示明确', () {
      expect(
        ConfigValidator.validateHost('http://192.168.1.50'),
        contains('http://'),
      );
      expect(ConfigValidator.validateHost('999.1.1.1'), contains('0-255'));
    });
  });

  group('ConfigValidator.validatePort', () {
    test('接受 1-65535 的整数', () {
      for (final port in <String>['1', '80', '8080', '65535', ' 8080 ']) {
        expect(
          ConfigValidator.validatePort(port),
          isNull,
          reason: 'port=$port 应通过校验',
        );
      }
    });

    test('拒绝空值、非数字与越界值', () {
      for (final port in <String>[
        '',
        '   ',
        '0',
        '65536',
        '-1',
        'abc',
        '80.5',
        '1e3',
        '+80',
        '999999999999999999999',
      ]) {
        expect(
          ConfigValidator.validatePort(port),
          isNotNull,
          reason: 'port=$port 应被拒绝',
        );
      }
    });
  });

  group('ConfigValidator.validateStreamPath', () {
    test('允许留空或以 / 开头的路径', () {
      expect(ConfigValidator.validateStreamPath(null), isNull);
      expect(ConfigValidator.validateStreamPath(''), isNull);
      expect(ConfigValidator.validateStreamPath('/stream'), isNull);
      expect(ConfigValidator.validateStreamPath('/video/mjpeg'), isNull);
    });

    test('拒绝未以 / 开头或含非法字符的路径', () {
      expect(ConfigValidator.validateStreamPath('stream'), isNotNull);
      expect(ConfigValidator.validateStreamPath('/stream?x=1'), isNotNull);
      expect(ConfigValidator.validateStreamPath('/stream#a'), isNotNull);
      expect(ConfigValidator.validateStreamPath('/my stream'), isNotNull);
    });
  });

  group('ConfigValidator.validateAuthToken', () {
    test('允许留空，拒绝空白字符与超长令牌', () {
      expect(ConfigValidator.validateAuthToken(null), isNull);
      expect(ConfigValidator.validateAuthToken(''), isNull);
      expect(ConfigValidator.validateAuthToken('abc-123_XYZ'), isNull);
      expect(ConfigValidator.validateAuthToken('has space'), isNotNull);
      expect(ConfigValidator.validateAuthToken('a' * 513), isNotNull);
    });
  });
}
