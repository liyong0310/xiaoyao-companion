import 'dart:async';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/update/apk_downloader.dart';
import 'package:xiaoyao_mobile/update/update_exceptions.dart';
import 'package:xiaoyao_mobile/update/update_http_client.dart';
import 'package:xiaoyao_mobile/update/update_manifest.dart';
import 'package:xiaoyao_mobile/update/update_url_policy.dart';

import 'update_test_helpers.dart';

List<int> _sampleApkBytes([int length = 8192]) =>
    List<int>.generate(length, (index) => index % 251);

void main() {
  group('UpdateHttpClient（本地假更新源）', () {
    late FakeUpdateServer server;

    setUp(() async {
      server = await FakeUpdateServer.start();
      server.manifestBody = buildManifestJson(
        apkBytes: _sampleApkBytes(),
        apkUrl: server.apkUrl,
      );
    });

    test('拉取并解析清单', () async {
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
      );
      final manifest = await client.fetchManifest(server.manifestUrl);
      expect(manifest.versionName, '1.0.1');
      expect(manifest.versionCode, 2);
      expect(manifest.apkUrl, server.apkUrl);
      expect(manifest.size, _sampleApkBytes().length);
      expect(server.manifestRequestCount, 1);
    });

    test('严格策略拒绝非 https 的清单地址（不发请求）', () async {
      final client = UpdateHttpClient(
        policy: UpdateUrlPolicy.strict,
        httpClientFactory: createRealHttpClient,
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(
          isA<UpdateFormatException>().having(
            (e) => e.message,
            'message',
            contains('必须为 https 链接'),
          ),
        ),
      );
      expect(server.manifestRequestCount, 0);
    });

    test('允许重定向到 https/loopback，并最终解析清单', () async {
      server.manifestRedirectStatus = 302;
      server.manifestRedirectLocation = '/redirected.json';
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
      );
      final manifest = await client.fetchManifest(server.manifestUrl);
      expect(manifest.versionCode, 2);
      expect(server.requestedPaths, <String>[
        '/latest.json',
        '/redirected.json',
      ]);
    });

    test('拒绝重定向到非白名单 http 链接', () async {
      server.manifestRedirectStatus = 302;
      server.manifestRedirectLocation = 'http://example.com/latest.json';
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(
          isA<UpdateFormatException>().having(
            (e) => e.message,
            'message',
            contains('重定向地址 必须为 https 链接'),
          ),
        ),
      );
    });

    test('重定向次数过多时报错', () async {
      server.manifestRedirectStatus = 302;
      server.manifestRedirectLocation = '/latest.json';
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
        maxRedirects: 2,
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(
          isA<UpdateNetworkException>().having(
            (e) => e.message,
            'message',
            contains('重定向次数过多'),
          ),
        ),
      );
      expect(server.manifestRequestCount, 3);
    });

    test('非 200 状态码报网络错误', () async {
      server.manifestStatus = 500;
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(
          isA<UpdateNetworkException>().having(
            (e) => e.message,
            'message',
            contains('状态码 500'),
          ),
        ),
      );
    });

    test('清单格式错误报格式异常', () async {
      server.manifestBody = '{"versionName":"1.0.1","versionCode":0}';
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(isA<UpdateFormatException>()),
      );
    });

    test('清单过大时报格式异常', () async {
      server.manifestBody = 'x' * 2048;
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
        maxManifestBytes: 256,
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(
          isA<UpdateFormatException>().having(
            (e) => e.message,
            'message',
            contains('过大'),
          ),
        ),
      );
    });

    test('超时报检查超时错误', () async {
      server.delayManifestResponse = true;
      final gate = Completer<void>();
      server.manifestGate = gate;
      addTearDown(() {
        if (!gate.isCompleted) gate.complete();
      });
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
        checkTimeout: const Duration(milliseconds: 150),
      );
      await expectLater(
        client.fetchManifest(server.manifestUrl),
        throwsA(
          isA<UpdateNetworkException>().having(
            (e) => e.message,
            'message',
            contains('超时'),
          ),
        ),
      );
      gate.complete();
    });

    test('连接被拒绝时报无法连接', () async {
      final deadServer = await FakeUpdateServer.start();
      final deadUrl = deadServer.manifestUrl;
      await deadServer.close();
      final client = UpdateHttpClient(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
      );
      await expectLater(
        client.fetchManifest(deadUrl),
        throwsA(
          isA<UpdateNetworkException>().having(
            (e) => e.message,
            'message',
            contains('无法连接'),
          ),
        ),
      );
    });
  });

  group('ApkDownloader（本地假更新源）', () {
    late FakeUpdateServer server;
    late Directory baseDir;

    setUp(() async {
      server = await FakeUpdateServer.start();
      baseDir = await createTempUpdateDir();
    });

    ApkDownloader buildDownloader({UpdateUrlPolicy? policy}) => ApkDownloader(
      policy: policy ?? testLoopbackPolicy,
      httpClientFactory: createRealHttpClient,
      connectTimeout: const Duration(seconds: 3),
    );

    UpdateManifest manifestFor(
      List<int> bytes, {
      String? sha256Override,
      int? size,
      String? apkUrl,
    }) {
      return sampleManifest(
        apkUrl: apkUrl ?? server.apkUrl,
        sha256: sha256Override ?? sha256.convert(bytes).toString(),
        size: size ?? bytes.length,
      );
    }

    test('下载成功、进度回调单调且最终校验通过', () async {
      final bytes = _sampleApkBytes(16384);
      server.apkBytes = bytes;
      server.apkChunkSize = 2048;
      final progress = <String>[];
      final downloader = buildDownloader();
      final file = await downloader.downloadAndVerify(
        manifest: manifestFor(bytes),
        directory: baseDir,
        fileName: 'xiaoyao-mobile-v2-1.0.1-1000-1.apk',
        cancelToken: UpdateCancelToken(),
        onProgress: (received, total) => progress.add('$received/$total'),
      );
      expect(file.existsSync(), isTrue);
      expect(await file.readAsBytes(), bytes);
      expect(file.path.endsWith('xiaoyao-mobile-v2-1.0.1-1000-1.apk'), isTrue);
      expect(progress, isNotEmpty);
      expect(progress.last, '${bytes.length}/${bytes.length}');
      final names = baseDir
          .listSync()
          .map((e) => e.uri.pathSegments.last)
          .toList();
      expect(names, <String>['xiaoyao-mobile-v2-1.0.1-1000-1.apk']);
    });

    test('跟随 302 重定向下载（loopback 策略）', () async {
      final bytes = _sampleApkBytes(4096);
      server.apkBytes = bytes;
      server.apkRedirectStatus = 302;
      server.apkRedirectLocation = '/redirected.apk';
      final downloader = buildDownloader();
      final file = await downloader.downloadAndVerify(
        manifest: manifestFor(bytes),
        directory: baseDir,
        fileName: 'redirected.apk',
        cancelToken: UpdateCancelToken(),
        onProgress: (_, _) {},
      );
      expect(await file.readAsBytes(), bytes);
      expect(server.requestedPaths, <String>[
        '/xiaoyao-mobile-v1.0.1.apk',
        '/redirected.apk',
      ]);
    });

    test('下载重定向到非 https 链接被拒绝', () async {
      final bytes = _sampleApkBytes(4096);
      server.apkBytes = bytes;
      server.apkRedirectStatus = 302;
      server.apkRedirectLocation = 'http://example.com/evil.apk';
      final downloader = buildDownloader();
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes),
          directory: baseDir,
          fileName: 'evil.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(
          isA<UpdateDownloadException>().having(
            (e) => e.message,
            'message',
            contains('必须为 https 链接'),
          ),
        ),
      );
      expect(baseDir.listSync(), isEmpty);
    });

    test('SHA-256 不匹配时删除文件并抛校验异常', () async {
      final bytes = _sampleApkBytes(8192);
      server.apkBytes = bytes;
      final wrongSha = List<String>.filled(64, '0').join();
      final downloader = buildDownloader();
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes, sha256Override: wrongSha),
          directory: baseDir,
          fileName: 'bad.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(
          isA<UpdateChecksumException>().having(
            (e) => e.message,
            'message',
            '更新包校验失败',
          ),
        ),
      );
      expect(baseDir.listSync(), isEmpty);
    });

    test('严格策略拒绝非 https apkUrl（不发请求）', () async {
      final bytes = _sampleApkBytes(1024);
      server.apkBytes = bytes;
      final downloader = buildDownloader(policy: UpdateUrlPolicy.strict);
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes),
          directory: baseDir,
          fileName: 'insecure.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(
          isA<UpdateDownloadException>().having(
            (e) => e.message,
            'message',
            contains('必须为 https 链接'),
          ),
        ),
      );
      expect(server.apkRequestCount, 0);
      expect(baseDir.listSync(), isEmpty);
    });

    test('响应流中途卡死触发读取空闲超时，失败并清理 .part 文件', () async {
      final bytes = _sampleApkBytes(8192);
      server.apkBytes = bytes;
      server.apkChunkSize = 1024;
      final gate = Completer<void>();
      server.apkHangAfterBytes = 4096;
      server.apkHangGate = gate;
      addTearDown(() {
        if (!gate.isCompleted) gate.complete();
      });
      final downloader = ApkDownloader(
        policy: testLoopbackPolicy,
        httpClientFactory: createRealHttpClient,
        connectTimeout: const Duration(seconds: 3),
        readTimeout: const Duration(milliseconds: 200),
      );
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes),
          directory: baseDir,
          fileName: 'stalled.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(
          isA<UpdateDownloadException>().having(
            (e) => e.message,
            'message',
            contains('超时'),
          ),
        ),
      );
      expect(baseDir.listSync(), isEmpty);
      gate.complete();
    });

    test('下载中取消会中止连接并清理残留文件', () async {
      final bytes = _sampleApkBytes(64 * 1024);
      server.apkBytes = bytes;
      server.apkChunkSize = 1024;
      server.apkChunkDelay = const Duration(milliseconds: 15);
      final token = UpdateCancelToken();
      var cancelled = false;
      final downloader = buildDownloader();
      final future = downloader.downloadAndVerify(
        manifest: manifestFor(bytes),
        directory: baseDir,
        fileName: 'cancelled.apk',
        cancelToken: token,
        onProgress: (received, total) {
          if (!cancelled) {
            cancelled = true;
            token.cancel();
          }
        },
      );
      await expectLater(future, throwsA(isA<UpdateCancelledException>()));
      expect(baseDir.listSync(), isEmpty);
    });

    test('下载中断（大小与清单不一致）报错并清理残留文件', () async {
      final bytes = _sampleApkBytes(4096);
      server.apkBytes = bytes;
      final downloader = buildDownloader();
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes, size: bytes.length + 100),
          directory: baseDir,
          fileName: 'incomplete.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(
          isA<UpdateDownloadException>().having(
            (e) => e.message,
            'message',
            contains('下载中断'),
          ),
        ),
      );
      expect(baseDir.listSync(), isEmpty);
    });

    test('HTTP 404 报下载失败并清理残留文件', () async {
      final bytes = _sampleApkBytes(1024);
      server.apkBytes = bytes;
      server.apkStatus = 404;
      final downloader = buildDownloader();
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes),
          directory: baseDir,
          fileName: 'notfound.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(
          isA<UpdateDownloadException>().having(
            (e) => e.message,
            'message',
            contains('状态码 404'),
          ),
        ),
      );
      expect(baseDir.listSync(), isEmpty);
    });

    test('连接被拒绝报下载失败并清理残留文件', () async {
      final bytes = _sampleApkBytes(1024);
      final deadServer = await FakeUpdateServer.start();
      final deadApkUrl = deadServer.apkUrl;
      await deadServer.close();
      final downloader = buildDownloader();
      await expectLater(
        downloader.downloadAndVerify(
          manifest: manifestFor(bytes, apkUrl: deadApkUrl),
          directory: baseDir,
          fileName: 'dead.apk',
          cancelToken: UpdateCancelToken(),
          onProgress: (_, _) {},
        ),
        throwsA(isA<UpdateDownloadException>()),
      );
      expect(baseDir.listSync(), isEmpty);
    });
  });

  group('文件名唯一性与旧 APK 清理', () {
    test('文件名包含 versionCode 且同毫秒不同序号不冲突', () {
      final first = buildUniqueApkFileName(
        versionCode: 7,
        versionName: '1.0.6',
        timestampMs: 1000,
        sequence: 1,
      );
      final second = buildUniqueApkFileName(
        versionCode: 7,
        versionName: '1.0.6',
        timestampMs: 1000,
        sequence: 2,
      );
      expect(first, contains('v7'));
      expect(first, contains('1.0.6'));
      expect(first, isNot(second));
      expect(first.endsWith('.apk'), isTrue);
      final sanitized = buildUniqueApkFileName(
        versionCode: 8,
        versionName: '2.0.0 beta/测试',
        timestampMs: 1,
        sequence: 1,
      );
      expect(sanitized, contains('v8'));
      expect(sanitized, isNot(contains('/')));
    });

    test('cleanupOldApks 只删除 apk/part 并保留 keepPath', () async {
      final dir = await createTempUpdateDir();
      final oldApk = File('${dir.path}${Platform.pathSeparator}old.apk');
      final oldPart = File('${dir.path}${Platform.pathSeparator}old.apk.part');
      final keepApk = File('${dir.path}${Platform.pathSeparator}keep.apk');
      final other = File('${dir.path}${Platform.pathSeparator}notes.txt');
      await oldApk.writeAsString('old');
      await oldPart.writeAsString('part');
      await keepApk.writeAsString('keep');
      await other.writeAsString('other');

      final removed = await cleanupOldApks(dir, keepPath: keepApk.path);
      expect(removed, 2);
      expect(await oldApk.exists(), isFalse);
      expect(await oldPart.exists(), isFalse);
      expect(await keepApk.exists(), isTrue);
      expect(await other.exists(), isTrue);
    });

    test('cleanupOldApks 目录不存在时返回 0', () async {
      final dir = await createTempUpdateDir();
      final missing = Directory('${dir.path}${Platform.pathSeparator}missing');
      expect(await cleanupOldApks(missing), 0);
    });
  });
}
