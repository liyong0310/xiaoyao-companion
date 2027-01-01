"""camera.py / remote.py 二期摄像头 MJPEG 离线单元测试（无硬件/外网依赖）。

覆盖：环境变量解析与非法值回落、后端 auto 探测顺序与缓存、JPEG 切帧状态机、
multipart 帧格式、采集命令构造、采集子进程停止流程与 stderr 尾部、
HTTP 流握手（200 头/首帧/503/409/401）、单客户端互斥、断连释放、服务关闭清理、
cameraReady 语义与隐私日志。
"""
from __future__ import annotations

import json
import logging
import os
import queue
import socket
import struct
import subprocess
import threading
import time

import pytest

from companion import camera
from companion.remote import RemoteController, RemoteService, start_remote_service

TOKEN = "camera-test-token-0123456789"


# ---------------------------------------------------------------------------
# 测试工具：假进程 / 假流 / HTTP 客户端
# ---------------------------------------------------------------------------
class FakeStdout:
    """线程安全的假子进程 stdout：按块投喂，b"" 表示 EOF。"""

    def __init__(self, chunks=None, *, eof=True):
        self._queue: queue.Queue = queue.Queue()
        self.closed = False
        for chunk in chunks or ():
            self._queue.put(chunk)
        if eof:
            self._queue.put(None)

    def feed(self, data: bytes) -> None:
        self._queue.put(data)

    def feed_eof(self) -> None:
        self._queue.put(None)

    def read(self, n: int = -1) -> bytes:
        item = self._queue.get()
        if item is None:
            return b""
        return item

    def close(self) -> None:
        self.closed = True
        self._queue.put(None)


class FakeStderr:
    def __init__(self, data: bytes = b""):
        self._data = data

    def read(self, n: int = -1) -> bytes:
        if not self._data:
            return b""
        if n and n > 0:
            chunk, self._data = self._data[:n], self._data[n:]
            return chunk
        chunk, self._data = self._data, b""
        return chunk


class FakeProcess:
    def __init__(self, stdout=None, stderr=None, *, ignore_terminate=False):
        self.stdout = stdout if stdout is not None else FakeStdout([], eof=True)
        self.stderr = stderr
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls: list[float | None] = []
        self.terminated = False
        self.returncode = None
        self._ignore_terminate = ignore_terminate
        self._killed = False

    def terminate(self) -> None:
        self.terminate_calls += 1
        if not self._ignore_terminate:
            self.terminated = True

    def kill(self) -> None:
        self.kill_calls += 1
        self._killed = True

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self._ignore_terminate and not self._killed:
            raise subprocess.TimeoutExpired("fake-camera", timeout)
        self.returncode = 0
        return 0


class SpawnRecorder:
    def __init__(self, processes):
        self._processes = list(processes)
        self.commands: list[list[str]] = []

    def __call__(self, command):
        self.commands.append(list(command))
        if not self._processes:
            raise AssertionError("意外的采集子进程启动")
        proc = self._processes.pop(0)
        if callable(proc):
            proc = proc(command)
        return proc


class ChunkedStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def read(self, n=-1):
        if self._chunks:
            return self._chunks.pop(0)
        return b""


def make_jpeg(payload: bytes = b"payload") -> bytes:
    return b"\xff\xd8" + payload + b"\xff\xd9"


def make_manager(
    settings=None,
    *,
    spawn=None,
    first_frame_timeout: float = 1.5,
    max_frame_bytes: int = camera.MAX_FRAME_BYTES,
    stop_grace_sec: float = 1.5,
    which=None,
    exists=None,
    access=None,
    capture_factory=None,
):
    if settings is None:
        settings = camera.CameraSettings(
            device="/dev/video0", width=640, height=480, fps=10, backend="ffmpeg"
        )
    return camera.CameraManager(
        settings,
        spawn=spawn,
        which=which if which is not None else (lambda name: f"/usr/bin/{name}"),
        exists=exists if exists is not None else (lambda path: True),
        access=access if access is not None else (lambda path, mode: True),
        first_frame_timeout=first_frame_timeout,
        max_frame_bytes=max_frame_bytes,
        stop_grace_sec=stop_grace_sec,
        capture_factory=capture_factory,
    )


def wait_until(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class RawHttpReader:
    """原始 socket HTTP 客户端：支持逐字节解析流式响应与 RST 断连。"""

    def __init__(self, port: int, path: str = "/api/v1/camera/stream",
                 token: str | None = TOKEN, extra_headers=None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = bytearray()
        self.status_line = b""
        lines = [f"GET {path} HTTP/1.0", "Host: 127.0.0.1"]
        if token is not None:
            lines.append(f"Authorization: Bearer {token}")
        for name, value in (extra_headers or {}).items():
            lines.append(f"{name}: {value}")
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def close_rst(self) -> None:
        try:
            self.sock.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
        except OSError:
            pass
        self.close()

    def _recv(self) -> bytes:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise EOFError("连接已关闭")
        return chunk

    def read_until(self, marker: bytes) -> bytes:
        while True:
            idx = self.buf.find(marker)
            if idx != -1:
                out = bytes(self.buf[: idx + len(marker)])
                del self.buf[: idx + len(marker)]
                return out
            self.buf.extend(self._recv())

    def read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            self.buf.extend(self._recv())
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def read_status_headers(self):
        head = self.read_until(b"\r\n\r\n")
        lines = head[:-4].split(b"\r\n")
        self.status_line = lines[0]
        status = int(lines[0].split(b" ", 2)[1])
        headers = {}
        for line in lines[1:]:
            if b":" in line:
                k, v = line.split(b":", 1)
                headers[k.decode("latin1").lower()] = v.decode("latin1").strip()
        return status, headers

    def read_json_body(self, headers: dict):
        length = int(headers["content-length"])
        body = self.read_exact(length)
        return json.loads(body.decode("utf-8"))


def read_multipart_part(reader: RawHttpReader) -> bytes:
    head = reader.read_until(b"\r\n\r\n")
    lines = head[:-4].split(b"\r\n")
    assert lines[0] == b"--frame"
    headers = {}
    for line in lines[1:]:
        name, value = line.split(b":", 1)
        headers[name.decode("latin1").lower()] = value.decode("latin1").strip()
    assert headers.get("content-type") == "image/jpeg"
    length = int(headers["content-length"])
    data = reader.read_exact(length)
    assert reader.read_exact(2) == b"\r\n"
    return data


def request_json(port: int, method: str, path: str, *, token: str | None = TOKEN,
                 body=None, headers=None):
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        lines = [f"{method} {path} HTTP/1.0", "Host: 127.0.0.1"]
        if token is not None:
            lines.append(f"Authorization: Bearer {token}")
        data = b""
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            lines.append("Content-Type: application/json")
            lines.append(f"Content-Length: {len(data)}")
        for name, value in (headers or {}).items():
            lines.append(f"{name}: {value}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + data)
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    head, _, raw_body = b"".join(chunks).partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n")[0]
    status = int(status_line.split(b" ", 2)[1])
    hdrs = {}
    for line in head.split(b"\r\n")[1:]:
        if b":" in line:
            k, v = line.split(b":", 1)
            hdrs[k.decode("latin1").lower()] = v.decode("latin1").strip()
    parsed = None
    try:
        parsed = json.loads(raw_body.decode("utf-8")) if raw_body else None
    except (UnicodeDecodeError, ValueError):
        parsed = None
    return status, hdrs, raw_body, parsed


def assert_error_json(status, headers, body, parsed, expected_status, expected_code):
    assert status == expected_status
    assert headers.get("content-type") == "application/json; charset=utf-8"
    assert "multipart" not in headers.get("content-type", "")
    assert "content-length" in headers
    assert int(headers["content-length"]) == len(body)
    assert "access-control-allow-origin" not in headers
    assert parsed["success"] is False
    assert parsed["error"]["code"] == expected_code
    assert parsed["error"]["message"] == parsed["message"]
    assert isinstance(parsed["message"], str) and parsed["message"]


@pytest.fixture
def make_camera_service():
    services: list[RemoteService] = []

    def _make(manager, *, max_connections=32, controller=None):
        if controller is None:
            controller = RemoteController(
                microphone_ready=lambda: True, speaker_ready=lambda: True
            )
        svc = RemoteService(
            controller,
            token=TOKEN,
            host="127.0.0.1",
            port=0,
            max_connections=max_connections,
            camera=manager,
        )
        svc.start()
        services.append(svc)
        return svc, controller

    yield _make
    for svc in services:
        svc.stop()


# ---------------------------------------------------------------------------
# 环境变量解析
# ---------------------------------------------------------------------------
def test_load_camera_settings_defaults_and_device():
    cfg = camera.load_camera_settings({})
    assert cfg == camera.CameraSettings(
        device=None, width=640, height=480, fps=10, backend="auto"
    )
    assert camera.load_camera_settings({camera.DEVICE_ENV: ""}).device is None
    assert camera.load_camera_settings({camera.DEVICE_ENV: "   "}).device is None
    cfg = camera.load_camera_settings({camera.DEVICE_ENV: "  /dev/video0  "})
    assert cfg.device == "/dev/video0"
    assert cfg.width == 640 and cfg.height == 480 and cfg.fps == 10
    assert cfg.backend == "auto"


def test_load_camera_settings_reads_process_environ(monkeypatch):
    monkeypatch.setenv(camera.DEVICE_ENV, "/dev/video2")
    monkeypatch.setenv(camera.WIDTH_ENV, "800")
    cfg = camera.load_camera_settings()
    assert cfg.device == "/dev/video2"
    assert cfg.width == 800


def test_load_camera_settings_valid_values():
    for backend in ("auto", "gstreamer", "v4l2ctl", "ffmpeg"):
        cfg = camera.load_camera_settings({
            camera.WIDTH_ENV: "1920",
            camera.HEIGHT_ENV: "1080",
            camera.FPS_ENV: "15",
            camera.BACKEND_ENV: f" {backend} ",
        })
        assert (cfg.width, cfg.height, cfg.fps, cfg.backend) == (
            1920, 1080, 15, backend
        )
    cfg = camera.load_camera_settings({
        camera.WIDTH_ENV: " 160 ",
        camera.HEIGHT_ENV: "120",
        camera.FPS_ENV: "1",
    })
    assert (cfg.width, cfg.height, cfg.fps) == (160, 120, 1)


def test_load_camera_settings_invalid_values_warn_and_fallback(caplog):
    caplog.set_level(logging.WARNING, logger="companion.camera")
    cfg = camera.load_camera_settings({
        camera.WIDTH_ENV: "abc",
        camera.HEIGHT_ENV: "121",  # 奇数
        camera.FPS_ENV: "16",  # 越界
        camera.BACKEND_ENV: "bogus",
    })
    assert (cfg.width, cfg.height, cfg.fps, cfg.backend) == (640, 480, 10, "auto")
    for name in (
        camera.WIDTH_ENV, camera.HEIGHT_ENV, camera.FPS_ENV, camera.BACKEND_ENV
    ):
        assert name in caplog.text
    assert "回落默认" in caplog.text

    for bad_width in ("159", "1930", "641", "-640", "640.0"):
        caplog.clear()
        cfg = camera.load_camera_settings({camera.WIDTH_ENV: bad_width})
        assert cfg.width == 640
        assert camera.WIDTH_ENV in caplog.text

    for bad_height in ("119", "1082", "481", "x"):
        caplog.clear()
        cfg = camera.load_camera_settings({camera.HEIGHT_ENV: bad_height})
        assert cfg.height == 480
        assert camera.HEIGHT_ENV in caplog.text

    for bad_fps in ("0", "-1", "100", "abc"):
        caplog.clear()
        cfg = camera.load_camera_settings({camera.FPS_ENV: bad_fps})
        assert cfg.fps == 10
        assert camera.FPS_ENV in caplog.text

    caplog.clear()
    cfg = camera.load_camera_settings({camera.BACKEND_ENV: "GSTREAMER"})
    assert cfg.backend == "auto"
    assert camera.BACKEND_ENV in caplog.text


# ---------------------------------------------------------------------------
# 后端探测与命令构造
# ---------------------------------------------------------------------------
def test_resolve_backend_auto_order_and_explicit():
    calls: list[str] = []

    def which_factory(available):
        def _which(name):
            calls.append(name)
            return f"/usr/bin/{name}" if name in available else None
        return _which

    settings = camera.CameraSettings(device="/dev/video0")
    assert camera.resolve_backend(
        settings, which_factory({"gst-launch-1.0", "v4l2-ctl", "ffmpeg"})
    ) == "gstreamer"
    assert calls == ["gst-launch-1.0"]

    calls.clear()
    assert camera.resolve_backend(
        settings, which_factory({"v4l2-ctl", "ffmpeg"})
    ) == "v4l2ctl"
    assert calls == ["gst-launch-1.0", "v4l2-ctl"]

    calls.clear()
    assert camera.resolve_backend(settings, which_factory({"ffmpeg"})) == "ffmpeg"
    assert calls == ["gst-launch-1.0", "v4l2-ctl", "ffmpeg"]

    calls.clear()
    assert camera.resolve_backend(settings, which_factory(set())) is None
    assert calls == ["gst-launch-1.0", "v4l2-ctl", "ffmpeg"]

    # 显式指定只探测该后端，不回退其他后端
    calls.clear()
    explicit = camera.CameraSettings(device="/dev/video0", backend="v4l2ctl")
    assert camera.resolve_backend(explicit, which_factory({"ffmpeg"})) is None
    assert calls == ["v4l2-ctl"]
    calls.clear()
    assert camera.resolve_backend(
        explicit, which_factory({"v4l2-ctl", "ffmpeg"})
    ) == "v4l2ctl"
    assert calls == ["v4l2-ctl"]


def test_camera_manager_caches_which_at_startup():
    calls: list[str] = []

    def which(name):
        calls.append(name)
        return f"/bin/{name}"

    manager = camera.CameraManager(
        camera.CameraSettings(device="/dev/video0", backend="auto"),
        which=which,
        exists=lambda path: True,
        access=lambda path, mode: True,
    )
    assert calls == ["gst-launch-1.0"]
    assert manager.backend == "gstreamer"
    for _ in range(3):
        assert manager.ready() is True
    # ready() 不再触发 which 探测
    assert calls == ["gst-launch-1.0"]


def test_build_commands_three_backends():
    settings = camera.CameraSettings(
        device="/dev/video0", width=320, height=240, fps=5
    )
    gst_cmds = camera.build_capture_commands("gstreamer", settings)
    assert len(gst_cmds) == 2
    native, fallback = gst_cmds
    assert native == [
        "gst-launch-1.0", "-q", "v4l2src", "device=/dev/video0", "!",
        "image/jpeg,width=320,height=240,framerate=5/1", "!", "fdsink", "fd=1",
    ]
    assert fallback == [
        "gst-launch-1.0", "-q", "v4l2src", "device=/dev/video0", "!",
        "video/x-raw,width=320,height=240,framerate=5/1", "!",
        "videoconvert", "!", "jpegenc", "!", "fdsink", "fd=1",
    ]
    v4l2 = camera.build_capture_commands("v4l2ctl", settings)
    assert v4l2 == [[
        "v4l2-ctl", "--device=/dev/video0",
        "--set-fmt-video=width=320,height=240,pixelformat=MJPG",
        "--set-parm=5",
        "--stream-mmap", "--stream-to=-",
    ]]
    ffmpeg = camera.build_capture_commands("ffmpeg", settings)
    assert ffmpeg == [[
        "ffmpeg", "-loglevel", "error", "-f", "v4l2",
        "-input_format", "mjpeg", "-video_size", "320x240",
        "-framerate", "5", "-i", "/dev/video0",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-",
    ]]
    with pytest.raises(ValueError):
        camera.build_capture_commands("bogus", settings)
    with pytest.raises(ValueError):
        camera.build_capture_commands("ffmpeg", camera.CameraSettings(device=None))


def test_build_v4l2ctl_cmd_includes_configured_fps():
    assert "--set-parm=10" in camera.build_v4l2ctl_cmd("/dev/video0")
    cmd = camera.build_v4l2ctl_cmd("/dev/video0", 800, 600, 7)
    assert "--set-parm=7" in cmd
    assert cmd.index("--set-parm=7") < cmd.index("--stream-mmap")
    settings = camera.CameraSettings(
        device="/dev/video0", width=800, height=600, fps=12, backend="v4l2ctl"
    )
    commands = camera.build_capture_commands("v4l2ctl", settings)
    assert commands == [[
        "v4l2-ctl", "--device=/dev/video0",
        "--set-fmt-video=width=800,height=600,pixelformat=MJPG",
        "--set-parm=12",
        "--stream-mmap", "--stream-to=-",
    ]]


# ---------------------------------------------------------------------------
# JPEG 切帧与 multipart 格式
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("payload", [b"", b"abc", b"A" * 5000])
def test_format_multipart_frame_exact_bytes(payload):
    jpeg = make_jpeg(payload)
    expected = (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        + f"Content-Length: {len(jpeg)}\r\n".encode("ascii")
        + b"\r\n"
        + jpeg
        + b"\r\n"
    )
    assert camera.format_multipart_frame(jpeg) == expected


def test_read_jpeg_frames_single_and_multiple():
    frame1 = make_jpeg(b"one")
    frame2 = make_jpeg(b"two")
    frames = list(camera.read_jpeg_frames(ChunkedStream([frame1])))
    assert frames == [frame1]
    frames = list(camera.read_jpeg_frames(ChunkedStream([frame1 + frame2])))
    assert frames == [frame1, frame2]
    # 前缀垃圾 + 两帧 + 尾部垃圾
    data = b"\x00\x01garbage" + frame1 + b"junk" + frame2 + b"tail"
    assert list(camera.read_jpeg_frames(ChunkedStream([data]))) == [frame1, frame2]


def test_read_jpeg_frames_cross_chunk_and_split_markers():
    frame = make_jpeg(b"chunked-data")
    chunks = [frame[:1], frame[1:2], frame[2:5], frame[5:-1], frame[-1:]]
    assert list(camera.read_jpeg_frames(ChunkedStream(chunks))) == [frame]
    # SOI 跨块（尾部 0xFF + 下块 0xD8），EOI 跨块（尾部 0xFF + 下块 0xD9）
    chunks = [b"junk\xff", b"\xd8ab", b"\xff", b"\xd9tail"]
    assert list(camera.read_jpeg_frames(ChunkedStream(chunks))) == [
        b"\xff\xd8ab\xff\xd9"
    ]
    # 逐字节投喂
    chunks = [bytes([b]) for b in frame]
    assert list(camera.read_jpeg_frames(ChunkedStream(chunks))) == [frame]


def test_read_jpeg_frames_resyncs_after_corrupt_frame():
    incomplete = b"\xff\xd8partial-without-eoi"
    good = make_jpeg(b"good")
    chunks = [incomplete, good]
    assert list(camera.read_jpeg_frames(ChunkedStream(chunks))) == [good]
    # 残帧 + 完整帧在同一块
    assert list(camera.read_jpeg_frames(ChunkedStream([incomplete + good]))) == [good]
    # 纯垃圾无帧
    assert list(camera.read_jpeg_frames(ChunkedStream([b"noise", b"more noise"]))) == []


def test_read_jpeg_frames_rejects_frame_over_limit():
    frame = make_jpeg(b"X" * 64)
    with pytest.raises(camera.FrameTooLargeError):
        list(camera.read_jpeg_frames(ChunkedStream([frame]), max_frame_bytes=32))
    # 无 EOI 的超长数据同样终止
    with pytest.raises(camera.FrameTooLargeError):
        list(camera.read_jpeg_frames(
            ChunkedStream([b"\xff\xd8" + b"A" * 200]), max_frame_bytes=32
        ))
    # 恰好等于上限允许
    assert list(camera.read_jpeg_frames(
        ChunkedStream([frame]), max_frame_bytes=len(frame)
    )) == [frame]


# ---------------------------------------------------------------------------
# CameraManager 能力判定（cameraReady）
# ---------------------------------------------------------------------------
def test_camera_ready_requires_device_backend_and_permissions():
    # 未配置设备
    manager = camera.CameraManager(
        camera.CameraSettings(device=None),
        which=lambda name: f"/bin/{name}",
        exists=lambda path: True,
        access=lambda path, mode: True,
    )
    assert manager.ready() is False
    assert manager.backend is None
    with pytest.raises(camera.CameraUnavailableError) as exc:
        manager.acquire()
    assert str(exc.value) == "摄像头未接入"

    # 设备节点不存在
    manager = make_manager(
        camera.CameraSettings(device="/dev/video9"),
        exists=lambda path: False,
    )
    assert manager.ready() is False
    with pytest.raises(camera.CameraUnavailableError) as exc:
        manager.acquire()
    assert str(exc.value) == "摄像头未接入"

    # 设备存在但无读写权限
    manager = make_manager(
        camera.CameraSettings(device="/dev/video0"),
        exists=lambda path: True,
        access=lambda path, mode: (mode & os.R_OK) and False,
    )
    assert manager.ready() is False
    with pytest.raises(camera.CameraUnavailableError) as exc:
        manager.acquire()
    assert str(exc.value) == "无权限访问摄像头"

    # 后端不可用
    manager = make_manager(
        camera.CameraSettings(device="/dev/video0"),
        which=lambda name: None,
        exists=lambda path: True,
        access=lambda path, mode: True,
    )
    assert manager.backend is None
    assert manager.ready() is False
    with pytest.raises(camera.CameraUnavailableError) as exc:
        manager.acquire()
    assert str(exc.value) == "摄像头未接入"

    # 路径检查异常（如孤立代理/非法路径）不抛出
    def raise_value_error(path):
        raise ValueError("embedded null byte")

    manager = make_manager(
        camera.CameraSettings(device="/dev/video\x00"),
        exists=raise_value_error,
    )
    assert manager.ready() is False

    # 真实文件 + 默认 exists/access 逻辑
    manager = camera.CameraManager(
        camera.CameraSettings(device=__file__),
        which=lambda name: f"/bin/{name}",
    )
    assert manager.ready() is True


# ---------------------------------------------------------------------------
# 采集子进程封装：停止流程与 stderr 尾部
# ---------------------------------------------------------------------------
class OrderStdout:
    def __init__(self, events):
        self._events = events
        self._frame = make_jpeg(b"x")

    def read(self, n=-1):
        if self._frame is not None:
            frame, self._frame = self._frame, None
            return frame
        return b""

    def close(self):
        self._events.append("close_stdout")


class OrderProcess:
    def __init__(self):
        self.events: list = []
        self.stdout = OrderStdout(self.events)
        self.stderr = None
        self.terminate_calls = 0
        self.kill_calls = 0

    def terminate(self):
        self.terminate_calls += 1
        self.events.append("terminate")

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        waits = [e for e in self.events if isinstance(e, tuple)]
        if len(waits) == 1:
            raise subprocess.TimeoutExpired("order-fake", timeout)
        return 0

    def kill(self):
        self.kill_calls += 1
        self.events.append("kill")


def test_capture_stop_order_kill_after_grace_and_idempotent():
    proc = OrderProcess()
    capture = camera.CameraCapture(
        [["fake"]], spawn=lambda command: proc, stop_grace_sec=1.5
    )
    assert capture.start_first_frame(1.0) == make_jpeg(b"x")
    capture.stop()
    assert proc.events[0] == "close_stdout"
    assert proc.events[1] == "terminate"
    assert proc.events[2] == ("wait", 1.5)
    assert proc.events[3] == "kill"
    assert proc.events[4] == ("wait", camera.KILL_WAIT_SEC)
    # 重复调用安全，不再操作进程
    events_after_first_stop = list(proc.events)
    capture.stop()
    capture.stop()
    assert proc.events == events_after_first_stop
    assert proc.terminate_calls == 1
    assert proc.kill_calls == 1


def test_capture_stderr_tail_is_bounded_and_reported_on_failure(caplog):
    caplog.set_level(logging.WARNING, logger="companion.camera")
    stderr = FakeStderr(b"0123456789" * 10)
    proc = FakeProcess(stdout=FakeStdout([], eof=True), stderr=stderr)
    capture = camera.CameraCapture(
        [["fake"]],
        spawn=lambda command: proc,
        stderr_limit=16,
    )
    with pytest.raises(camera.CameraUnavailableError) as exc:
        capture.start_first_frame(1.0)
    assert str(exc.value) == "摄像头采集失败"
    assert capture.stderr_tail() == "4567890123456789"
    assert len(capture.stderr_tail()) <= 16
    assert "4567890123456789" in caplog.text
    assert proc.terminate_calls >= 1


def test_capture_handles_spawn_failure_and_tries_fallback(caplog):
    caplog.set_level(logging.WARNING, logger="companion.camera")
    attempts = []

    def spawn(command):
        attempts.append(command)
        if len(attempts) == 1:
            raise FileNotFoundError("gst-launch-1.0 not found")
        return FakeProcess(stdout=FakeStdout([make_jpeg(b"ok")], eof=True))

    capture = camera.CameraCapture([["first"], ["second"]], spawn=spawn)
    assert capture.start_first_frame(1.0) == make_jpeg(b"ok")
    assert attempts == [["first"], ["second"]]
    assert "启动失败" in caplog.text
    capture.stop()


# ---------------------------------------------------------------------------
# M1：有界帧缓冲（丢旧帧）与终态传播
# ---------------------------------------------------------------------------
def test_frame_buffer_bounded_drops_oldest_and_keeps_terminal():
    buf = camera._FrameBuffer(max_frames=2)
    for i in range(4):
        buf.put_frame(f"f{i}".encode())
    assert buf.dropped == 2
    assert buf.pending == 2
    # 队列已满时写入终态不阻塞、不被丢弃；后续终态不覆盖、终态后帧被忽略
    buf.put_terminal("error", RuntimeError("boom"))
    buf.put_terminal("eof", None)
    buf.put_frame(b"late")
    assert buf.is_terminal is True
    assert buf.get(timeout=0.2) == ("frame", b"f2")
    assert buf.get(timeout=0.2) == ("frame", b"f3")
    kind, payload = buf.get(timeout=0.2)
    assert kind == "error" and str(payload) == "boom"
    # 终态粘滞：重复读取立即返回，不阻塞
    assert buf.get(timeout=0.2)[0] == "error"
    assert buf.get(timeout=0.2)[0] == "error"

    # 空缓冲超时抛出 queue.Empty
    empty = camera._FrameBuffer(max_frames=2)
    with pytest.raises(queue.Empty):
        empty.get(timeout=0.01)

    # 阻塞中的消费者可被终态唤醒（stop/eof/error 不被丢）
    blocked = camera._FrameBuffer(max_frames=2)
    result: dict = {}

    def consume():
        result["item"] = blocked.get()

    consumer = threading.Thread(target=consume, daemon=True)
    consumer.start()
    time.sleep(0.02)
    blocked.put_terminal("eof", None)
    consumer.join(timeout=1.0)
    assert not consumer.is_alive()
    assert result["item"] == ("eof", None)


def test_capture_slow_consumer_drops_oldest_and_keeps_latest_frames():
    frames = [make_jpeg(f"f{i}".encode()) for i in range(1, 6)]
    stdout = FakeStdout([], eof=False)
    proc = FakeProcess(stdout=stdout)
    capture = camera.CameraCapture(
        [["fake"]],
        spawn=lambda command: proc,
        max_queued_frames=2,
    )
    stdout.feed(frames[0])
    try:
        assert capture.start_first_frame(1.0) == frames[0]
        # 消费者不读取期间持续来帧：仅保留最新 2 帧，旧帧被丢弃
        for frame in frames[1:]:
            stdout.feed(frame)
        stdout.feed_eof()
        assert wait_until(lambda: capture.dropped_frames == 2, timeout=2.0)
        assert wait_until(lambda: capture._buffer.is_terminal, timeout=2.0)
        assert capture._buffer.pending == 2
        assert list(capture.frames()) == frames[3:]  # 最新两帧 f4、f5
        assert capture.dropped_frames == 2
        # eof 终态正确传播且粘滞
        assert capture._buffer.get(timeout=0.1) == ("eof", None)
    finally:
        capture.stop()
        try:
            proc.stdout.close()
        except Exception:
            pass


def test_frame_buffer_rejects_invalid_capacity():
    with pytest.raises(ValueError):
        camera._FrameBuffer(max_frames=0)
    with pytest.raises(ValueError):
        camera.CameraCapture([["fake"]], max_queued_frames=0)


# ---------------------------------------------------------------------------
# L-2：terminate/kill 后安全关闭 stderr
# ---------------------------------------------------------------------------
class RecordingCloseStream:
    def __init__(self, events, name, data=b"", *, close_error=False):
        self._events = events
        self._name = name
        self._data = data
        self._close_error = close_error
        self.closed = False

    def read(self, n=-1):
        if not self._data:
            return b""
        if n and n > 0:
            chunk, self._data = self._data[:n], self._data[n:]
            return chunk
        chunk, self._data = self._data, b""
        return chunk

    def close(self):
        self.closed = True
        self._events.append(f"close_{self._name}")
        if self._close_error:
            raise OSError("close failed")


class TerminateProcess:
    def __init__(self, events, *, exit_on_terminate=True, stderr_close_error=False):
        self.stdout = RecordingCloseStream(events, "stdout")
        self.stderr = RecordingCloseStream(
            events, "stderr", b"err", close_error=stderr_close_error
        )
        self._events = events
        self._exit = exit_on_terminate
        self._killed = False

    def terminate(self):
        self._events.append("terminate")

    def wait(self, timeout=None):
        self._events.append(("wait", timeout))
        if not self._exit and not self._killed:
            raise subprocess.TimeoutExpired("term-fake", timeout)
        return 0

    def kill(self):
        self._killed = True
        self._events.append("kill")


def test_terminate_process_closes_stderr_after_exit_and_kill_paths():
    capture = camera.CameraCapture([["fake"]], spawn=lambda command: None)

    events: list = []
    proc = TerminateProcess(events)
    capture._terminate_process(proc)
    assert events == [
        "close_stdout", "terminate", ("wait", camera.STOP_GRACE_SEC),
        "close_stderr",
    ]
    assert proc.stderr.closed is True

    events.clear()
    proc2 = TerminateProcess(events, exit_on_terminate=False)
    capture._terminate_process(proc2)
    assert events == [
        "close_stdout", "terminate", ("wait", camera.STOP_GRACE_SEC),
        "kill", ("wait", camera.KILL_WAIT_SEC), "close_stderr",
    ]
    assert proc2.stdout.closed is True
    assert proc2.stderr.closed is True

    # stderr.close 抛异常时静默忽略，不影响终止流程
    events.clear()
    proc3 = TerminateProcess(events, stderr_close_error=True)
    capture._terminate_process(proc3)
    assert proc3.stderr.closed is True
    assert events[-1] == "close_stderr"


# ---------------------------------------------------------------------------
# HTTP 摄像头流集成（无真实摄像头）
# ---------------------------------------------------------------------------
def test_camera_stream_serves_contract_multipart_frames(
    make_camera_service, caplog
):
    caplog.set_level(logging.INFO, logger="companion.remote")
    frames = [
        make_jpeg(b"frame-one"),
        make_jpeg(b"frame-two"),
        make_jpeg(b"frame-three"),
    ]
    stdout = FakeStdout(frames, eof=True)
    proc = FakeProcess(stdout=stdout)
    spawn = SpawnRecorder([proc])
    manager = make_manager(spawn=spawn)
    svc, controller = make_camera_service(manager)

    reader = RawHttpReader(svc.port)
    try:
        status, headers = reader.read_status_headers()
        assert status == 200
        assert reader.status_line == b"HTTP/1.0 200 OK"
        assert headers["content-type"] == (
            "multipart/x-mixed-replace; boundary=frame"
        )
        assert headers["cache-control"] == "no-store"
        assert headers["connection"] == "close"
        assert "content-length" not in headers
        assert "transfer-encoding" not in headers
        assert "access-control-allow-origin" not in headers
        for expected in frames:
            assert read_multipart_part(reader) == expected
        # 流结束靠关闭连接：读到 EOF
        reader.sock.settimeout(3.0)
        assert reader.sock.recv(1) == b""
    finally:
        reader.close()

    assert len(spawn.commands) == 1
    assert spawn.commands[0] == camera.build_ffmpeg_cmd(
        "/dev/video0", 640, 480, 10
    )
    assert wait_until(lambda: not manager.active)
    assert proc.terminate_calls >= 1
    assert stdout.closed is True
    # 日志记录开始/结束且不含 token 与帧内容
    log_text = caplog.text
    assert "摄像头流开始" in log_text
    assert "摄像头流结束" in log_text
    assert "127.0.0.1" in log_text
    assert "帧数 3" in log_text
    assert "丢帧 0" in log_text
    assert TOKEN not in log_text
    assert "frame-one" not in log_text
    assert controller.mode == "idle"


def test_camera_stream_second_client_gets_409_busy_without_new_capture(
    make_camera_service, caplog
):
    caplog.set_level(logging.INFO, logger="companion.remote")
    first_frame = make_jpeg(b"first")
    stdout = FakeStdout([first_frame], eof=False)
    proc = FakeProcess(stdout=stdout)
    spawn = SpawnRecorder([proc])
    manager = make_manager(spawn=spawn)
    svc, controller = make_camera_service(manager)

    reader = RawHttpReader(svc.port)
    try:
        status, headers = reader.read_status_headers()
        assert status == 200
        assert read_multipart_part(reader) == first_frame
        assert manager.active is True

        busy_status, busy_headers, busy_body, busy_json = request_json(
            svc.port, "GET", "/api/v1/camera/stream"
        )
        assert_error_json(
            busy_status, busy_headers, busy_body, busy_json, 409, "busy"
        )
        assert busy_json["message"] == "摄像头正被占用"
        assert len(spawn.commands) == 1  # 第二连接不启动新采集子进程

        # 采集期间 /status 的 mode 不变、cameraReady 为能力就绪、其他接口可用
        st, st_headers, _, st_json = request_json(
            svc.port, "GET", "/api/v1/status"
        )
        assert st == 200
        assert st_json["cameraReady"] is True
        assert st_json["mode"] == "idle"
        health_status, _, _, _ = request_json(
            svc.port, "GET", "/api/v1/health"
        )
        assert health_status == 200
        cmd_status, _, _, cmd_json = request_json(
            svc.port, "POST", "/api/v1/commands",
            body={"command": "test_announcement"},
        )
        assert cmd_status == 200 and cmd_json == {
            "success": True, "message": "已开始"
        }
        assert controller.mode == "idle"
    finally:
        manager.shutdown()
        reader.close()

    assert wait_until(lambda: not manager.active)
    assert proc.terminate_calls >= 1
    assert proc.stdout.closed is True
    assert TOKEN not in caplog.text


def test_camera_stream_available_again_after_previous_ends(make_camera_service):
    frame1 = make_jpeg(b"f1")
    frame2 = make_jpeg(b"f2")
    proc1 = FakeProcess(stdout=FakeStdout([frame1], eof=True))
    proc2 = FakeProcess(stdout=FakeStdout([frame2], eof=True))
    spawn = SpawnRecorder([proc1, proc2])
    manager = make_manager(spawn=spawn)
    svc, _ = make_camera_service(manager)

    reader1 = RawHttpReader(svc.port)
    try:
        status, _ = reader1.read_status_headers()
        assert status == 200
        assert read_multipart_part(reader1) == frame1
        reader1.sock.settimeout(3.0)
        assert reader1.sock.recv(1) == b""
    finally:
        reader1.close()
    assert wait_until(lambda: not manager.active)

    reader2 = RawHttpReader(svc.port)
    try:
        status, _ = reader2.read_status_headers()
        assert status == 200
        assert read_multipart_part(reader2) == frame2
        reader2.sock.settimeout(3.0)
        assert reader2.sock.recv(1) == b""
    finally:
        reader2.close()
    assert len(spawn.commands) == 2
    assert wait_until(lambda: not manager.active)


def test_camera_stream_first_frame_timeout_returns_503_json(make_camera_service):
    stdout = FakeStdout([], eof=False)  # 永远不出帧
    proc = FakeProcess(stdout=stdout)
    spawn = SpawnRecorder([proc])
    manager = make_manager(spawn=spawn, first_frame_timeout=0.2)
    svc, _ = make_camera_service(manager)

    status, headers, body, parsed = request_json(
        svc.port, "GET", "/api/v1/camera/stream"
    )
    assert_error_json(status, headers, body, parsed, 503, "unavailable")
    assert parsed["message"] == "摄像头采集失败"
    assert proc.terminate_calls >= 1
    assert stdout.closed is True
    assert wait_until(lambda: not manager.active)
    assert len(spawn.commands) == 1


def test_camera_stream_early_process_exit_returns_503_json(
    make_camera_service, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.camera")
    proc = FakeProcess(
        stdout=FakeStdout([], eof=True),
        stderr=FakeStderr(b"VIDIOC_STREAMON: No such device\n"),
    )
    spawn = SpawnRecorder([proc])
    manager = make_manager(spawn=spawn)
    svc, _ = make_camera_service(manager)

    status, headers, body, parsed = request_json(
        svc.port, "GET", "/api/v1/camera/stream"
    )
    assert_error_json(status, headers, body, parsed, 503, "unavailable")
    assert parsed["message"] == "摄像头采集失败"
    assert proc.terminate_calls >= 1
    assert wait_until(lambda: not manager.active)
    assert "No such device" in caplog.text
    assert TOKEN not in caplog.text


def test_camera_stream_frame_over_limit_returns_503(make_camera_service, caplog):
    caplog.set_level(logging.WARNING, logger="companion.camera")
    oversized = b"\xff\xd8" + b"A" * 500
    proc = FakeProcess(stdout=FakeStdout([oversized], eof=True))
    spawn = SpawnRecorder([proc])
    manager = make_manager(spawn=spawn, max_frame_bytes=64)
    svc, _ = make_camera_service(manager)

    status, headers, body, parsed = request_json(
        svc.port, "GET", "/api/v1/camera/stream"
    )
    assert_error_json(status, headers, body, parsed, 503, "unavailable")
    assert parsed["message"] == "摄像头采集失败"
    assert proc.terminate_calls >= 1
    assert wait_until(lambda: not manager.active)
    assert "超过上限" in caplog.text


def test_camera_gstreamer_falls_back_to_jpegenc_pipeline(caplog):
    caplog.set_level(logging.WARNING, logger="companion.camera")
    frame = make_jpeg(b"fallback-ok")
    failing = FakeProcess(
        stdout=FakeStdout([], eof=True),
        stderr=FakeStderr(b"no jpeg namespace\n"),
    )
    working = FakeProcess(stdout=FakeStdout([frame], eof=True))
    spawn = SpawnRecorder([failing, working])
    manager = make_manager(
        camera.CameraSettings(device="/dev/video0", backend="gstreamer"),
        spawn=spawn,
    )
    capture = manager.acquire()
    try:
        assert capture.first_frame == frame
        assert len(spawn.commands) == 2
        assert spawn.commands[0] == camera.build_gstreamer_cmd(
            "/dev/video0", 640, 480, 10
        )
        assert spawn.commands[1] == camera.build_gstreamer_fallback_cmd(
            "/dev/video0", 640, 480, 10
        )
        assert "videoconvert" in spawn.commands[1]
        assert "jpegenc" in spawn.commands[1]
    finally:
        manager.release(capture)
    assert manager.active is False
    assert "no jpeg namespace" in caplog.text


def test_camera_stream_disconnect_terminates_capture_and_releases_device(
    make_camera_service,
):
    frame1 = make_jpeg(b"live-1")
    frame2 = make_jpeg(b"live-2")
    stdout1 = FakeStdout([frame1], eof=False)
    proc1 = FakeProcess(stdout=stdout1)
    proc2 = FakeProcess(stdout=FakeStdout([frame2], eof=True))
    spawn = SpawnRecorder([proc1, proc2])
    manager = make_manager(spawn=spawn)
    svc, _ = make_camera_service(manager)

    reader = RawHttpReader(svc.port)
    status, _ = reader.read_status_headers()
    assert status == 200
    assert read_multipart_part(reader) == frame1
    assert manager.active is True

    # 模拟客户端异常断开（RST），后续帧写入失败应触发释放
    reader.close_rst()
    for i in range(50):
        if not manager.active:
            break
        stdout1.feed(make_jpeg(b"dropped-%d" % i + b"x" * 200))
        time.sleep(0.02)
    assert wait_until(lambda: not manager.active, timeout=2.0)
    assert proc1.terminate_calls >= 1
    assert stdout1.closed is True

    # 断开后设备槽位释放，新客户端可再次建立流
    reader2 = RawHttpReader(svc.port)
    try:
        status2, _ = reader2.read_status_headers()
        assert status2 == 200
        assert read_multipart_part(reader2) == frame2
        reader2.sock.settimeout(3.0)
        assert reader2.sock.recv(1) == b""
    finally:
        reader2.close()
    assert len(spawn.commands) == 2
    assert wait_until(lambda: not manager.active)


def test_camera_stream_unconfigured_or_missing_device_keeps_phase1_behavior(
    make_camera_service,
):
    # 未配置设备（默认 DisabledCamera 由 test_remote 覆盖；这里走 CameraManager）
    manager = make_manager(
        camera.CameraSettings(device=None),
        spawn=SpawnRecorder([]),
    )
    svc, _ = make_camera_service(manager)
    status, _, _, parsed = request_json(svc.port, "GET", "/api/v1/status")
    assert status == 200
    assert parsed["cameraReady"] is False
    code, headers, body, err = request_json(
        svc.port, "GET", "/api/v1/camera/stream"
    )
    assert_error_json(code, headers, body, err, 503, "unavailable")
    assert err == {
        "success": False,
        "message": "摄像头未接入",
        "error": {"code": "unavailable", "message": "摄像头未接入"},
    }
    assert "multipart" not in headers.get("content-type", "")

    # 已配置设备但节点不存在
    manager2 = make_manager(
        camera.CameraSettings(device="/dev/video9"),
        spawn=SpawnRecorder([]),
        exists=lambda path: False,
    )
    svc2, _ = make_camera_service(manager2)
    st, _, _, parsed2 = request_json(svc2.port, "GET", "/api/v1/status")
    assert st == 200 and parsed2["cameraReady"] is False
    code2, headers2, body2, err2 = request_json(
        svc2.port, "GET", "/api/v1/camera/stream"
    )
    assert_error_json(code2, headers2, body2, err2, 503, "unavailable")
    assert err2["message"] == "摄像头未接入"


def test_camera_stream_no_permission_returns_503(make_camera_service):
    manager = make_manager(
        camera.CameraSettings(device="/dev/video0"),
        spawn=SpawnRecorder([]),
        access=lambda path, mode: False,
    )
    svc, _ = make_camera_service(manager)
    st, _, _, status_json = request_json(svc.port, "GET", "/api/v1/status")
    assert st == 200 and status_json["cameraReady"] is False
    code, headers, body, err = request_json(
        svc.port, "GET", "/api/v1/camera/stream"
    )
    assert_error_json(code, headers, body, err, 503, "unavailable")
    assert err["message"] == "无权限访问摄像头"


def test_camera_stream_requires_header_bearer_and_auth_before_acquire(
    make_camera_service,
):
    manager = make_manager(spawn=SpawnRecorder([]))
    svc, _ = make_camera_service(manager)

    for token in (None, "wrong-token"):
        status, headers, body, parsed = request_json(
            svc.port, "GET", "/api/v1/camera/stream", token=token
        )
        assert_error_json(status, headers, body, parsed, 401, "unauthorized")
        assert headers.get("www-authenticate") == "Bearer"
    # token 只能放请求头，查询参数无效
    status, headers, body, parsed = request_json(
        svc.port, "GET", f"/api/v1/camera/stream?token={TOKEN}", token=None
    )
    assert_error_json(status, headers, body, parsed, 401, "unauthorized")
    assert TOKEN not in body.decode("utf-8")
    # 未授权路径不会触发采集
    assert manager.active is False


def test_camera_status_never_spawns_processes(
    make_camera_service, monkeypatch
):
    manager = make_manager(spawn=SpawnRecorder([]))
    svc, _ = make_camera_service(manager)

    def fail_subprocess(*args, **kwargs):
        raise AssertionError("/status 与 cameraReady 不得启动子进程")

    monkeypatch.setattr(subprocess, "Popen", fail_subprocess)
    monkeypatch.setattr(subprocess, "run", fail_subprocess)
    monkeypatch.setattr(subprocess, "check_output", fail_subprocess)

    status, _, _, parsed = request_json(svc.port, "GET", "/api/v1/status")
    assert status == 200
    assert parsed["cameraReady"] is True


def test_camera_service_shutdown_terminates_active_capture(
    make_camera_service, caplog
):
    caplog.set_level(logging.INFO, logger="companion.remote")
    frame = make_jpeg(b"still-running")
    stdout = FakeStdout([frame], eof=False)
    proc = FakeProcess(stdout=stdout)
    manager = make_manager(spawn=SpawnRecorder([proc]))
    svc, _ = make_camera_service(manager)

    reader = RawHttpReader(svc.port)
    try:
        status, _ = reader.read_status_headers()
        assert status == 200
        assert read_multipart_part(reader) == frame
        assert manager.active is True

        svc.shutdown()
        svc.shutdown()  # 可重复调用
        svc.server_close()
        svc.server_close()

        assert proc.terminate_calls >= 1
        assert stdout.closed is True
        assert manager.active is False
        # 流 handler 退出并关闭连接
        reader.sock.settimeout(3.0)
        assert reader.sock.recv(1) == b""
    finally:
        reader.close()
    assert wait_until(lambda: "摄像头流结束" in caplog.text, timeout=2.0)
    assert TOKEN not in caplog.text


def test_remote_service_shutdown_order_camera_then_server_then_close(monkeypatch):
    events: list[str] = []

    class OrderCamera:
        def ready(self):
            return False

        def shutdown(self):
            events.append("camera_shutdown")

        def acquire(self):  # pragma: no cover - 本用例不建流
            raise camera.CameraUnavailableError()

        def release(self, capture):  # pragma: no cover
            return None

    controller = RemoteController()
    svc = RemoteService(
        controller, token=TOKEN, host="127.0.0.1", port=0, camera=OrderCamera()
    )
    monkeypatch.setattr(
        svc._server, "shutdown", lambda: events.append("server_shutdown")
    )
    monkeypatch.setattr(
        svc._server, "server_close", lambda: events.append("server_close")
    )

    class _FinishedThread:
        def is_alive(self):
            return False

        def join(self, timeout=None):
            return None

    svc._thread = _FinishedThread()
    svc.shutdown()
    svc.server_close()
    assert events == ["camera_shutdown", "server_shutdown", "server_close"]


def test_start_remote_service_wires_camera_settings_from_environ(monkeypatch):
    created = []

    class FakeManager:
        def __init__(self, settings):
            self.settings = settings
            self.shutdown_calls = 0
            created.append(self)

        def ready(self):
            return False

        def acquire(self):
            raise camera.CameraUnavailableError("摄像头未接入")

        def release(self, capture):
            return None

        def shutdown(self):
            self.shutdown_calls += 1

    monkeypatch.setattr(camera, "CameraManager", FakeManager)
    controller = RemoteController()
    svc = start_remote_service(controller, environ={
        "XIAOYAO_REMOTE_TOKEN": TOKEN,
        "XIAOYAO_REMOTE_HOST": "127.0.0.1",
        "XIAOYAO_REMOTE_PORT": "0",
        "XIAOYAO_CAMERA_DEVICE": "/dev/video0",
        "XIAOYAO_CAMERA_WIDTH": "800",
        "XIAOYAO_CAMERA_HEIGHT": "600",
        "XIAOYAO_CAMERA_FPS": "5",
        "XIAOYAO_CAMERA_BACKEND": "v4l2ctl",
    })
    assert svc is not None
    try:
        assert len(created) == 1
        assert created[0].settings == camera.CameraSettings(
            device="/dev/video0", width=800, height=600, fps=5, backend="v4l2ctl"
        )
        status, _, _, parsed = request_json(svc.port, "GET", "/api/v1/status")
        assert status == 200 and parsed["cameraReady"] is False
        code, headers, body, err = request_json(
            svc.port, "GET", "/api/v1/camera/stream"
        )
        assert_error_json(code, headers, body, err, 503, "unavailable")
        assert err["message"] == "摄像头未接入"
    finally:
        svc.shutdown()
        svc.server_close()
    assert created[0].shutdown_calls >= 1
