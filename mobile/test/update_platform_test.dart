import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/update/update_exceptions.dart';
import 'package:xiaoyao_mobile/update/update_platform.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('com.xiaoyao.xiaoyao_mobile/app_update');
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() {
    messenger.setMockMethodCallHandler(channel, null);
  });

  test('MethodChannel 平台实现：读取版本/网络/权限并传递安装 Intent 参数', () async {
    final calls = <MethodCall>[];
    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add(call);
      switch (call.method) {
        case 'getAppVersion':
          return <String, Object?>{'versionName': '1.2.3', 'versionCode': 7};
        case 'isOnWifi':
          return false;
        case 'canRequestPackageInstalls':
          return false;
        case 'openInstallPermissionSettings':
          return true;
        case 'installApk':
          return true;
      }
      return null;
    });

    final platform = MethodChannelAppUpdatePlatform();
    final version = await platform.getAppVersion();
    expect(version.versionName, '1.2.3');
    expect(version.versionCode, 7);
    expect(await platform.isOnWifi(), isFalse);
    expect(await platform.canRequestPackageInstalls(), isFalse);
    expect(await platform.openInstallPermissionSettings(), isTrue);

    final spec = buildApkInstallSpec(
      '/data/user/0/com.xiaoyao.xiaoyao_mobile/cache/update_apks/xiaoyao-mobile-v7-1.2.3-1000-1.apk',
    );
    expect(await platform.launchInstaller(spec), isTrue);

    final installCall = calls.firstWhere((c) => c.method == 'installApk');
    final args = Map<String, Object?>.from(installCall.arguments as Map);
    expect(args['path'], spec.apkPath);
    expect(args['authority'], 'com.xiaoyao.xiaoyao_mobile.fileprovider');
    expect(args['mimeType'], 'application/vnd.android.package-archive');
    expect(args['flags'], <String>[
      'FLAG_GRANT_READ_URI_PERMISSION',
      'FLAG_ACTIVITY_NEW_TASK',
    ]);
  });

  test('buildApkInstallSpec 生成 FileProvider content uri 与 MIME/flags', () {
    final spec = buildApkInstallSpec(
      r'C:\cache\update_apks\xiaoyao-mobile-v2-1.0.1-1-1.apk',
    );
    expect(
      spec.uri,
      'content://com.xiaoyao.xiaoyao_mobile.fileprovider/update_apks/xiaoyao-mobile-v2-1.0.1-1-1.apk',
    );
    expect(spec.authority, 'com.xiaoyao.xiaoyao_mobile.fileprovider');
    expect(spec.mimeType, 'application/vnd.android.package-archive');
    expect(spec.flags, <String>[
      'FLAG_GRANT_READ_URI_PERMISSION',
      'FLAG_ACTIVITY_NEW_TASK',
    ]);
    expect(
      () => buildApkInstallUri('/tmp/update_apks/..'),
      throwsA(isA<UpdatePlatformException>()),
    );
  });

  test('原生通道异常/缺失时安全返回默认值', () async {
    messenger.setMockMethodCallHandler(channel, (call) async {
      if (call.method == 'getAppVersion') {
        throw PlatformException(code: 'ERR');
      }
      throw MissingPluginException();
    });
    final platform = MethodChannelAppUpdatePlatform();
    await expectLater(
      platform.getAppVersion(),
      throwsA(isA<UpdatePlatformException>()),
    );
    expect(await platform.isOnWifi(), isFalse);
    expect(await platform.canRequestPackageInstalls(), isFalse);
    expect(await platform.openInstallPermissionSettings(), isFalse);
  });
}
