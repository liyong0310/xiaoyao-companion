import 'dart:convert';
import 'dart:typed_data';

/// MJPEG `multipart/x-mixed-replace` 帧格式异常。
class MjpegFormatException implements Exception {
  const MjpegFormatException(this.message);

  final String message;

  @override
  String toString() => 'MjpegFormatException: $message';
}

/// 增量式 MJPEG multipart 解析器（契约 v1.2）。
///
/// 输入为 HTTP 响应体的任意分块（chunk 边界可与帧/头部边界任意错开，二进制安全），
/// 输出为每个完整帧的 JPEG 字节（`Uint8List`）。帧格式：
///
/// ```text
/// --frame\r\n
/// Content-Type: image/jpeg\r\n
/// Content-Length: N\r\n
/// \r\n
/// <N 字节完整 JPEG>\r\n
/// ```
///
/// 优先按 `Content-Length` 切帧；缺失 `Content-Length` 时回退为按下一个
/// `--boundary` 分隔符切分。单帧超过 [maxFrameBytes]（默认 4MB）或帧不是完整
/// JPEG（SOI `FF D8` 开头、EOI `FF D9` 结尾）时抛出 [MjpegFormatException]，
/// 由调用方终止流。
class MjpegFrameParser {
  MjpegFrameParser({
    this.boundary = 'frame',
    this.maxFrameBytes = defaultMaxFrameBytes,
  }) : _delimiter = utf8.encode('--$boundary');

  static const int defaultMaxFrameBytes = 4 * 1024 * 1024;

  /// multipart 分隔符（不含前缀 `--`）。
  final String boundary;

  /// 单帧上限（默认 4MB）。
  final int maxFrameBytes;

  final List<int> _delimiter;
  final List<int> _buffer = <int>[];

  /// 无 Content-Length 回退路径：已解析头部、等待下一个边界时的帧体起点。
  int _fallbackBodyStart = -1;

  /// 从响应流追加一段字节，返回本次能解析出的全部完整 JPEG 帧。
  List<Uint8List> addChunk(List<int> chunk) {
    if (chunk.isEmpty) return const <Uint8List>[];
    _buffer.addAll(chunk);
    final frames = <Uint8List>[];
    while (true) {
      final frame = _parseNextFrame();
      if (frame == null) break;
      frames.add(frame);
    }
    _guardBufferGrowth();
    return frames;
  }

  Uint8List? _parseNextFrame() {
    if (_fallbackBodyStart >= 0) {
      final bodyStart = _fallbackBodyStart;
      final nextDelim = _indexOf(_delimiter, bodyStart);
      if (nextDelim < 0) {
        if (_buffer.length - bodyStart > maxFrameBytes + 2) {
          throw MjpegFormatException('MJPEG 单帧超过上限 $maxFrameBytes 字节');
        }
        return null;
      }
      return _emitFallbackFrame(bodyStart, nextDelim);
    }

    // 1. 定位分隔符 `--boundary`（允许首帧前有前导内容）。
    final delimIndex = _indexOf(_delimiter, 0);
    if (delimIndex < 0) {
      // 首帧前的前导垃圾：只保留末尾可能被截断的分隔符前缀。
      final keepFrom = _buffer.length - (_delimiter.length - 1);
      if (keepFrom > 0) {
        _buffer.removeRange(0, keepFrom);
      }
      return null;
    }
    if (delimIndex > 0) {
      _buffer.removeRange(0, delimIndex);
    }

    // 2. 分隔符之后：`--` 表示结束，否则应为 CRLF/LF 后接 part 头部。
    var pos = _delimiter.length;
    if (pos + 2 <= _buffer.length &&
        _buffer[pos] == 0x2D &&
        _buffer[pos + 1] == 0x2D) {
      // 结束标记 `--boundary--`：不再有帧。
      _buffer.clear();
      return null;
    }
    if (pos + 2 <= _buffer.length &&
        _buffer[pos] == 0x0D &&
        _buffer[pos + 1] == 0x0A) {
      pos += 2;
    } else if (pos + 1 <= _buffer.length && _buffer[pos] == 0x0A) {
      pos += 1;
    } else if (pos + 2 > _buffer.length) {
      // 分隔符尾部还在下一个 chunk，等待更多数据。
      return null;
    } else {
      // 不是合法分隔符（例如 `--frameX`），跳过该分隔符重新查找。
      _buffer.removeRange(0, _delimiter.length);
      return null;
    }

    // 3. 解析 part 头部直到空行 `\r\n\r\n`（或 `\n\n`）。
    final headerEnd = _findHeaderEnd(pos);
    if (headerEnd == null) {
      if (_buffer.length - pos > _maxHeaderBytes) {
        throw const MjpegFormatException('MJPEG part 头部过长');
      }
      return null;
    }
    final headerBytes = _buffer.sublist(pos, headerEnd.start);
    final headers = _parseHeaders(headerBytes);
    final bodyStart = headerEnd.end;
    final contentLength = headers['content-length'];

    if (contentLength != null) {
      final length = int.tryParse(contentLength);
      if (length == null || length <= 0) {
        throw const MjpegFormatException('MJPEG 帧 Content-Length 非法');
      }
      if (length > maxFrameBytes) {
        throw MjpegFormatException('MJPEG 单帧超过上限 $maxFrameBytes 字节');
      }
      if (_buffer.length < bodyStart + length) {
        return null;
      }
      final frame = Uint8List.fromList(
        _buffer.sublist(bodyStart, bodyStart + length),
      );
      _consume(bodyStart + length);
      _validateJpeg(frame);
      return frame;
    }

    // 无 Content-Length：丢弃已解析的头部，保留帧体并按下一个分隔符切分。
    _consume(bodyStart);
    _fallbackBodyStart = 0;
    return _parseNextFrame();
  }

  Uint8List? _emitFallbackFrame(int bodyStart, int nextDelim) {
    var bodyEnd = nextDelim;
    if (bodyEnd >= 2 &&
        _buffer[bodyEnd - 2] == 0x0D &&
        _buffer[bodyEnd - 1] == 0x0A) {
      bodyEnd -= 2;
    } else if (bodyEnd >= 1 && _buffer[bodyEnd - 1] == 0x0A) {
      bodyEnd -= 1;
    }
    if (bodyEnd <= bodyStart) {
      // 空 part，丢弃并继续。
      _consume(nextDelim);
      _fallbackBodyStart = -1;
      return _parseNextFrame();
    }
    final length = bodyEnd - bodyStart;
    if (length > maxFrameBytes) {
      throw MjpegFormatException('MJPEG 单帧超过上限 $maxFrameBytes 字节');
    }
    final frame = Uint8List.fromList(_buffer.sublist(bodyStart, bodyEnd));
    _consume(nextDelim);
    _fallbackBodyStart = -1;
    _validateJpeg(frame);
    return frame;
  }

  static const int _maxHeaderBytes = 16 * 1024;

  void _consume(int count) {
    _buffer.removeRange(0, count);
  }

  void _guardBufferGrowth() {
    // 长时间未出现分隔符/完整帧时避免无限累积；上限为单帧 + 头部余量。
    if (_buffer.length > maxFrameBytes + _maxHeaderBytes + 4096) {
      throw MjpegFormatException('MJPEG 流缓冲区超过上限');
    }
  }

  int _indexOf(List<int> pattern, int start) {
    final maxStart = _buffer.length - pattern.length;
    if (maxStart < start) return -1;
    final first = pattern[0];
    for (var i = start; i <= maxStart; i++) {
      if (_buffer[i] != first) continue;
      var matched = true;
      for (var j = 1; j < pattern.length; j++) {
        if (_buffer[i + j] != pattern[j]) {
          matched = false;
          break;
        }
      }
      if (matched) return i;
    }
    return -1;
  }

  ({int start, int end})? _findHeaderEnd(int from) {
    // 无头部（空行直接结束）：`\r\n` 或 `\n`。
    // 返回值：start 为头部内容结束位置（不含空行），end 为 body 起始位置。
    if (from + 1 < _buffer.length &&
        _buffer[from] == 0x0D &&
        _buffer[from + 1] == 0x0A) {
      return (start: from, end: from + 2);
    }
    if (from < _buffer.length && _buffer[from] == 0x0A) {
      return (start: from, end: from + 1);
    }
    for (var i = from; i < _buffer.length; i++) {
      if (_buffer[i] != 0x0A) continue;
      // `\n\n`：i 处为第二个 `\n`；头部内容不含该空行。
      if (i >= from + 1 && _buffer[i - 1] == 0x0A) {
        return (start: i, end: i + 1);
      }
      // `\r\n\r\n`：i 处为最后一个 `\n`，i-1 为 `\r`，i-2 为前一行结尾的 `\n`。
      if (i >= from + 2 &&
          _buffer[i - 1] == 0x0D &&
          _buffer[i - 2] == 0x0A) {
        return (start: i - 1, end: i + 1);
      }
    }
    return null;
  }

  Map<String, String> _parseHeaders(List<int> bytes) {
    final text = latin1.decode(bytes, allowInvalid: true);
    final headers = <String, String>{};
    for (final rawLine in text.split('\n')) {
      final line = rawLine.endsWith('\r')
          ? rawLine.substring(0, rawLine.length - 1)
          : rawLine;
      final colon = line.indexOf(':');
      if (colon <= 0) continue;
      final name = line.substring(0, colon).trim().toLowerCase();
      final value = line.substring(colon + 1).trim();
      headers[name] = value;
    }
    return headers;
  }

  void _validateJpeg(Uint8List frame) {
    if (frame.length < 4 ||
        frame[0] != 0xFF ||
        frame[1] != 0xD8 ||
        frame[frame.length - 2] != 0xFF ||
        frame[frame.length - 1] != 0xD9) {
      throw const MjpegFormatException('MJPEG 帧不是完整 JPEG');
    }
  }
}
