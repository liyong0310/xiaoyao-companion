import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:xiaoyao_mobile/services/mjpeg_stream_parser.dart';

import 'mjpeg_test_helpers.dart';

void main() {
  group('MjpegFrameParser', () {
    test('单个 chunk 内解析多帧并按顺序输出完整 JPEG 字节', () {
      final parser = MjpegFrameParser();
      final input = BytesBuilder(copy: false)
        ..add(buildMjpegPart(testJpegRed))
        ..add(buildMjpegPart(testJpegGreen))
        ..add(buildMjpegPart(testJpegBlue));
      final frames = parser.addChunk(input.takeBytes());
      expect(frames, hasLength(3));
      expect(frames[0], testJpegRed);
      expect(frames[1], testJpegGreen);
      expect(frames[2], testJpegBlue);
    });

    test('跨 chunk 任意拆分（含分隔符/头部/帧体中间）仍正确拼帧', () {
      final parser = MjpegFrameParser();
      final all = (BytesBuilder(copy: false)
            ..add(buildMjpegPart(testJpegRed))
            ..add(buildMjpegPart(testJpegGreen)))
          .takeBytes();
      final frames = <Uint8List>[];
      // 1 字节一组喂入，覆盖所有跨 chunk 边界。
      for (final byte in all) {
        frames.addAll(parser.addChunk(<int>[byte]));
      }
      expect(frames, hasLength(2));
      expect(frames[0], testJpegRed);
      expect(frames[1], testJpegGreen);
    });

    test('跨 chunk 拆帧：帧体被分成多段仍完整', () {
      final parser = MjpegFrameParser();
      final part = buildMjpegPart(testJpegRed);
      final frames = <Uint8List>[];
      frames.addAll(parser.addChunk(part.sublist(0, 10)));
      frames.addAll(parser.addChunk(part.sublist(10, 70)));
      frames.addAll(parser.addChunk(part.sublist(70, 200)));
      frames.addAll(parser.addChunk(part.sublist(200)));
      expect(frames, hasLength(1));
      expect(frames.single, testJpegRed);
    });

    test('二进制安全：帧体包含 CRLF/--frame 字节时按 Content-Length 精确切分', () {
      final payload = Uint8List.fromList(<int>[
        0xFF,
        0xD8,
        ...utf8.encode('\r\n--frame\r\nContent-Length: 3\r\n\r\n'),
        ...utf8.encode('\r\n--frame\r\n'),
        0xFF,
        0xD9,
      ]);
      final parser = MjpegFrameParser();
      final part = buildMjpegPart(payload);
      final frames = <Uint8List>[];
      for (var i = 0; i < part.length; i += 3) {
        final end = i + 3 > part.length ? part.length : i + 3;
        frames.addAll(parser.addChunk(part.sublist(i, end)));
      }
      expect(frames, hasLength(1));
      expect(frames.single, payload);
    });

    test('缺少 Content-Length 时按下一个 boundary 回退切分', () {
      final parser = MjpegFrameParser();
      final header = utf8.encode(
        '--frame\r\nContent-Type: image/jpeg\r\n\r\n',
      );
      final input = <int>[
        ...header,
        ...testJpegRed,
        ...utf8.encode('\r\n'),
        ...header,
        ...testJpegGreen,
        ...utf8.encode('\r\n--frame\r\n'),
      ];
      final frames = parser.addChunk(input.sublist(0, 120));
      frames.addAll(parser.addChunk(input.sublist(120)));
      expect(frames, hasLength(2));
      expect(frames[0], testJpegRed);
      expect(frames[1], testJpegGreen);
    });

    test('支持自定义 boundary 与前导垃圾字节', () {
      final parser = MjpegFrameParser(boundary: 'myboundary');
      final input = <int>[
        ...utf8.encode('preamble garbage\r\n'),
        ...buildMjpegPart(testJpegRed, boundary: 'myboundary'),
      ];
      expect(parser.addChunk(input).single, testJpegRed);
    });

    test('单帧超过上限（默认 4MB / 自定义）抛出 MjpegFormatException', () {
      final parser = MjpegFrameParser(maxFrameBytes: 32);
      final part = buildMjpegPart(testJpegRed); // 632 字节 > 32
      expect(
        () => parser.addChunk(part),
        throwsA(isA<MjpegFormatException>()),
      );
      expect(MjpegFrameParser.defaultMaxFrameBytes, 4 * 1024 * 1024);
    });

    test('非完整 JPEG（缺 SOI/EOI）抛出 MjpegFormatException', () {
      final parser = MjpegFrameParser();
      final bad = Uint8List.fromList(<int>[0x00, 0x01, 0x02, 0x03]);
      expect(
        () => parser.addChunk(buildMjpegPart(bad)),
        throwsA(isA<MjpegFormatException>()),
      );
    });

    test('无 Content-Length 且长时间无分隔符时超过上限抛出格式异常', () {
      final parser = MjpegFrameParser(maxFrameBytes: 64);
      final input = <int>[
        ...utf8.encode('--frame\r\nContent-Type: image/jpeg\r\n\r\n'),
        ...List<int>.filled(4096, 0x41),
      ];
      expect(
        () => parser.addChunk(input),
        throwsA(isA<MjpegFormatException>()),
      );
    });
  });
}
