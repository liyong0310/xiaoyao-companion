"""二期摄像头采集与 MJPEG 流支撑（仅标准库）。

契约 v1.2 要点：
- 环境变量配置与非法值告警回落默认；默认未配置设备 = 一期无摄像头模式。
- 采集后端按 gstreamer → v4l2ctl → ffmpeg 自动探测（启动时缓存 which 结果），
  也可显式指定单个后端排障。
- 采集在独立子进程中进行，Python 侧按 SOI/EOI 增量切帧并封装 multipart 帧；
  单客户端由服务器级锁原子抢占，首帧成功后才由 HTTP 层发送 200 头。
- /status 的 cameraReady 只做 os.path.exists/os.access + 缓存探测，不启动子进程、
  不打开设备节点；无客户端连接时不采集、不落盘。
- 日志不打印 token / 帧内容；仅在异常时记录 stderr 尾部。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from typing import Callable, Iterable, Iterator

logger = logging.getLogger(__name__)

DEVICE_ENV = "XIAOYAO_CAMERA_DEVICE"
WIDTH_ENV = "XIAOYAO_CAMERA_WIDTH"
HEIGHT_ENV = "XIAOYAO_CAMERA_HEIGHT"
FPS_ENV = "XIAOYAO_CAMERA_FPS"
BACKEND_ENV = "XIAOYAO_CAMERA_BACKEND"

DEFAULT_WIDTH = 640
DEFAULT_HEIGHT = 480
DEFAULT_FPS = 10
DEFAULT_BACKEND = "auto"
WIDTH_RANGE = (160, 1920)
HEIGHT_RANGE = (120, 1080)
FPS_RANGE = (1, 15)

BACKEND_AUTO = "auto"
BACKEND_GSTREAMER = "gstreamer"
BACKEND_V4L2CTL = "v4l2ctl"
BACKEND_FFMPEG = "ffmpeg"
BACKEND_ORDER = (BACKEND_GSTREAMER, BACKEND_V4L2CTL, BACKEND_FFMPEG)
VALID_BACKENDS = BACKEND_ORDER

BACKEND_EXECUTABLES = {
    BACKEND_GSTREAMER: "gst-launch-1.0",
    BACKEND_V4L2CTL: "v4l2-ctl",
    BACKEND_FFMPEG: "ffmpeg",
}

MULTIPART_BOUNDARY = "frame"
MULTIPART_CONTENT_TYPE = f"multipart/x-mixed-replace; boundary={MULTIPART_BOUNDARY}"

MAX_FRAME_BYTES = 4 * 1024 * 1024
# 待发送帧缓冲上限：仅保留最新 N 帧（drop-oldest），避免慢客户端/网络抖动积压内存
MAX_QUEUED_FRAMES = 3
DEFAULT_FIRST_FRAME_TIMEOUT = 8.0
STOP_GRACE_SEC = 1.5
KILL_WAIT_SEC = 0.5
STDERR_TAIL_BYTES = 4096
READ_CHUNK_SIZE = 64 * 1024

_UNAVAILABLE_NOT_CONNECTED = "摄像头未接入"
_UNAVAILABLE_NO_PERMISSION = "无权限访问摄像头"
_UNAVAILABLE_CAPTURE_FAILED = "摄像头采集失败"
_BUSY_MESSAGE = "摄像头正被占用"


class CameraError(Exception):
    """摄像头相关错误基类。"""


class CameraBusyError(CameraError):
    """已有客户端在观看摄像头流。"""

    def __init__(self, message: str = _BUSY_MESSAGE):
        super().__init__(message)
        self.message = message


class CameraUnavailableError(CameraError):
    """摄像头能力不可用或采集握手失败。"""

    def __init__(self, message: str = _UNAVAILABLE_CAPTURE_FAILED):
        super().__init__(message)
        self.message = message


class FrameTooLargeError(CameraError):
    """单帧超过 MAX_FRAME_BYTES 上限。"""


# ---------------------------------------------------------------------------
# 环境变量与配置解析
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CameraSettings:
    device: str | None = None
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    fps: int = DEFAULT_FPS
    backend: str = DEFAULT_BACKEND


def _parse_int_env(
    env,
    name: str,
    default: int,
    minimum: int,
    maximum: int,
    *,
    even: bool = False,
) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return default
    try:
        value = int(text)
    except (TypeError, ValueError):
        logger.warning("%s 配置无效（%r），回落默认值 %d", name, text, default)
        return default
    if value < minimum or value > maximum or (even and value % 2 != 0):
        logger.warning(
            "%s 配置超出允许范围（%r，要求 %d~%d%s），回落默认值 %d",
            name,
            text,
            minimum,
            maximum,
            " 且为偶数" if even else "",
            default,
        )
        return default
    return value


def load_camera_settings(environ=None) -> CameraSettings:
    """读取摄像头环境变量；非法值告警并回落默认值，device 为空表示不启用。"""
    env = os.environ if environ is None else environ
    raw_device = env.get(DEVICE_ENV)
    device = (
        raw_device.strip()
        if isinstance(raw_device, str) and raw_device.strip()
        else None
    )

    width = _parse_int_env(
        env, WIDTH_ENV, DEFAULT_WIDTH, *WIDTH_RANGE, even=True
    )
    height = _parse_int_env(
        env, HEIGHT_ENV, DEFAULT_HEIGHT, *HEIGHT_RANGE, even=True
    )
    fps = _parse_int_env(env, FPS_ENV, DEFAULT_FPS, *FPS_RANGE)

    raw_backend = env.get(BACKEND_ENV)
    backend_text = raw_backend.strip() if isinstance(raw_backend, str) else ""
    if not backend_text:
        backend = DEFAULT_BACKEND
    elif backend_text in VALID_BACKENDS or backend_text == BACKEND_AUTO:
        backend = backend_text
    else:
        logger.warning(
            "%s 配置无效（%r，可选 auto|%s），回落默认值 %s",
            BACKEND_ENV,
            backend_text,
            "|".join(VALID_BACKENDS),
            DEFAULT_BACKEND,
        )
        backend = DEFAULT_BACKEND

    return CameraSettings(
        device=device, width=width, height=height, fps=fps, backend=backend
    )


# ---------------------------------------------------------------------------
# 采集后端探测与命令构造
# ---------------------------------------------------------------------------
def resolve_backend(
    settings: CameraSettings,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """按配置探测可用后端；auto 时按 gstreamer → v4l2ctl → ffmpeg 顺序。"""
    if settings.backend == BACKEND_AUTO:
        candidates: Iterable[str] = BACKEND_ORDER
    elif settings.backend in BACKEND_EXECUTABLES:
        candidates = (settings.backend,)
    else:
        candidates = ()
    for backend in candidates:
        executable = BACKEND_EXECUTABLES[backend]
        try:
            found = which(executable)
        except Exception:  # pragma: no cover - 防御异常 which 注入
            found = None
        if found:
            return backend
    return None


def build_gstreamer_cmd(
    device: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
) -> list[str]:
    """GStreamer 原生 MJPG 直通管线。"""
    return [
        "gst-launch-1.0",
        "-q",
        "v4l2src",
        f"device={device}",
        "!",
        f"image/jpeg,width={width},height={height},framerate={fps}/1",
        "!",
        "fdsink",
        "fd=1",
    ]


def build_gstreamer_fallback_cmd(
    device: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
) -> list[str]:
    """GStreamer 原生 JPEG 失败/插件缺失时的软编码兜底管线。"""
    return [
        "gst-launch-1.0",
        "-q",
        "v4l2src",
        f"device={device}",
        "!",
        f"video/x-raw,width={width},height={height},framerate={fps}/1",
        "!",
        "videoconvert",
        "!",
        "jpegenc",
        "!",
        "fdsink",
        "fd=1",
    ]


def build_gstreamer_commands(
    device: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
) -> list[list[str]]:
    return [
        build_gstreamer_cmd(device, width, height, fps),
        build_gstreamer_fallback_cmd(device, width, height, fps),
    ]


def build_v4l2ctl_cmd(
    device: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
) -> list[str]:
    return [
        "v4l2-ctl",
        f"--device={device}",
        f"--set-fmt-video=width={width},height={height},pixelformat=MJPG",
        # v4l2-ctl 的 --set-parm 接受整数 fps；不传则可能按摄像头默认帧率输出
        f"--set-parm={fps}",
        "--stream-mmap",
        "--stream-to=-",
    ]


def build_ffmpeg_cmd(
    device: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
) -> list[str]:
    return [
        "ffmpeg",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-input_format",
        "mjpeg",
        "-video_size",
        f"{width}x{height}",
        "-framerate",
        str(fps),
        "-i",
        device,
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
    ]


def build_capture_commands(
    backend: str, settings: CameraSettings
) -> list[list[str]]:
    """按后端构造采集命令列表（GStreamer 含原生 + 兜底两条管线）。"""
    if not settings.device:
        raise ValueError("未配置摄像头设备")
    device = settings.device
    if backend == BACKEND_GSTREAMER:
        return build_gstreamer_commands(
            device, settings.width, settings.height, settings.fps
        )
    if backend == BACKEND_V4L2CTL:
        return [
            build_v4l2ctl_cmd(
                device, settings.width, settings.height, settings.fps
            )
        ]
    if backend == BACKEND_FFMPEG:
        return [
            build_ffmpeg_cmd(
                device, settings.width, settings.height, settings.fps
            )
        ]
    raise ValueError(f"不支持的摄像头后端: {backend!r}")


# ---------------------------------------------------------------------------
# JPEG 切帧与 multipart 帧封装
# ---------------------------------------------------------------------------
def read_jpeg_frames(
    stream,
    max_frame_bytes: int = MAX_FRAME_BYTES,
    chunk_size: int = READ_CHUNK_SIZE,
) -> Iterator[bytes]:
    """从字节流增量切出完整 JPEG（SOI FF D8 … EOI FF D9）。

    - 支持跨块拼接、单块多帧、SOI/EOI 标记跨块；
    - SOI 前垃圾字节丢弃；未到 EOI 又出现新 SOI 的残帧丢弃并重同步；
    - 单帧超过 max_frame_bytes 抛 FrameTooLargeError（视为采集异常终止）。

    按契约 v1.2 采用简化的裸 SOI/EOI 状态机：若个别 USB 摄像头输出带
    EXIF 缩略图（内嵌 FF D8…FF D9）的 MJPEG，可能误判外层帧边界；板端实测
    若出现花屏/丢帧，再改为按 JPEG 段长度跳过 APP/EXIF 段。
    """
    if max_frame_bytes <= 0:
        raise ValueError("max_frame_bytes 必须 > 0")
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须 > 0")
    buf = bytearray()
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            return
        buf.extend(chunk)
        while buf:
            # 定位帧起始 SOI
            if len(buf) < 2:
                if buf[0] != 0xFF:
                    del buf[:]
                break
            if not (buf[0] == 0xFF and buf[1] == 0xD8):
                idx = buf.find(b"\xff\xd8")
                if idx == -1:
                    if buf[-1] == 0xFF:
                        del buf[:-1]
                    else:
                        del buf[:]
                    break
                del buf[:idx]
            # buf 以 SOI 开头，寻找 EOI（同时检测中途新 SOI 以重同步）
            eoi = buf.find(b"\xff\xd9", 2)
            next_soi = buf.find(b"\xff\xd8", 2)
            if next_soi != -1 and (eoi == -1 or next_soi < eoi):
                del buf[:next_soi]
                continue
            if eoi == -1:
                if len(buf) > max_frame_bytes:
                    raise FrameTooLargeError(
                        f"JPEG 单帧超过上限 {max_frame_bytes} 字节"
                    )
                break
            frame_end = eoi + 2
            if frame_end > max_frame_bytes:
                raise FrameTooLargeError(
                    f"JPEG 单帧超过上限 {max_frame_bytes} 字节"
                )
            frame = bytes(buf[:frame_end])
            del buf[:frame_end]
            yield frame


def format_multipart_frame(jpeg: bytes) -> bytes:
    """封装契约要求的单个 MJPEG part。"""
    data = bytes(jpeg)
    return (
        f"--{MULTIPART_BOUNDARY}\r\n"
        "Content-Type: image/jpeg\r\n"
        f"Content-Length: {len(data)}\r\n"
        "\r\n"
    ).encode("ascii") + data + b"\r\n"


# ---------------------------------------------------------------------------
# 采集子进程封装
# ---------------------------------------------------------------------------
def _default_spawn(command: list[str]):
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )


class _FrameBuffer:
    """有界帧缓冲：仅保留最新 max_frames 帧（drop-oldest），终态永不丢弃。

    帧与终态分离存放：终态（eof/error）不会被队列满阻塞或丢弃，且对消费者
    粘滞（重复 get 仍返回同一终态），保证 stop()/eof/error 都能唤醒阻塞中的
    消费者。生产端只做非阻塞操作，消费端按 FIFO 取最新保留的帧。
    """

    def __init__(self, max_frames: int = MAX_QUEUED_FRAMES):
        if max_frames < 1:
            raise ValueError("max_frames 必须 >= 1")
        self._max_frames = max_frames
        self._frames: deque[bytes] = deque()
        self._terminal: tuple[str, object] | None = None
        self._dropped = 0
        self._cond = threading.Condition()

    @property
    def dropped(self) -> int:
        with self._cond:
            return self._dropped

    @property
    def is_terminal(self) -> bool:
        with self._cond:
            return self._terminal is not None

    @property
    def pending(self) -> int:
        with self._cond:
            return len(self._frames)

    def put_frame(self, frame: bytes) -> None:
        with self._cond:
            if self._terminal is not None:
                return
            while len(self._frames) >= self._max_frames:
                self._frames.popleft()
                self._dropped += 1
            self._frames.append(frame)
            self._cond.notify()

    def put_terminal(self, kind: str, payload=None) -> None:
        with self._cond:
            if self._terminal is None:
                self._terminal = (kind, payload)
            self._cond.notify_all()

    def get(self, timeout: float | None = None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while not self._frames and self._terminal is None:
                if deadline is None:
                    self._cond.wait()
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise queue.Empty
                    self._cond.wait(remaining)
            if self._frames:
                return ("frame", self._frames.popleft())
            return self._terminal


class CameraCapture:
    """封装一次单客户端采集：独立子进程 + 帧读取线程 + stderr 尾部缓冲。

    commands 为候选采集命令列表（例如 GStreamer 原生 + 兜底）：首条命令在
    首帧前提前退出/异常时，若还有剩余时间会自动尝试下一条。
    """

    def __init__(
        self,
        commands: list[list[str]],
        *,
        spawn: Callable[[list[str]], object] | None = None,
        clock: Callable[[], float] | None = None,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        max_queued_frames: int = MAX_QUEUED_FRAMES,
        stop_grace_sec: float = STOP_GRACE_SEC,
        stderr_limit: int = STDERR_TAIL_BYTES,
    ):
        command_list = [list(cmd) for cmd in commands]
        if not command_list:
            raise ValueError("至少需要一个采集命令")
        if max_queued_frames < 1:
            raise ValueError("max_queued_frames 必须 >= 1")
        self._commands = command_list
        self._spawn = spawn or _default_spawn
        self._clock = clock or time.monotonic
        self._max_frame_bytes = max_frame_bytes
        self._max_queued_frames = max_queued_frames
        self._stop_grace_sec = stop_grace_sec
        self._stderr_limit = stderr_limit

        self._first_frame: bytes | None = None
        self._proc = None
        self._buffer = _FrameBuffer(max_queued_frames)
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_buf = bytearray()
        self._stderr_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._stopped = False

    @property
    def first_frame(self) -> bytes:
        if self._first_frame is None:
            raise CameraError("首帧尚未就绪")
        return self._first_frame

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def dropped_frames(self) -> int:
        """因缓冲已满（慢消费者/高帧率）被丢弃的旧帧数量。"""
        return self._buffer.dropped

    def start_first_frame(self, timeout: float = DEFAULT_FIRST_FRAME_TIMEOUT) -> bytes:
        """启动采集并等待首帧；超时或进程提前退出抛 CameraUnavailableError。"""
        deadline = self._clock() + max(0.0, timeout)
        for index, command in enumerate(self._commands):
            if self._stopped:
                raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)
            try:
                self._begin_attempt(command)
            except Exception as exc:
                logger.warning(
                    "摄像头采集后端启动失败（第 %d 条命令，%s）: %s",
                    index + 1,
                    exc.__class__.__name__,
                    exc,
                )
                continue
            if self._stopped:
                self._abort_attempt()
                raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)
            try:
                remaining = max(0.0, deadline - self._clock())
                kind, payload = self._wait_outcome(remaining)
            except Exception:  # pragma: no cover - 防御时钟异常
                self._abort_attempt()
                raise
            if kind == "frame":
                self._first_frame = payload
                return payload
            self._abort_attempt()
            if self._stopped:
                raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)
            if kind == "timeout":
                logger.warning(
                    "等待摄像头首帧超时（%.1fs），终止采集进程", timeout
                )
                raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)
            tail = self.stderr_tail()
            if kind == "error":
                logger.warning("摄像头采集切帧异常: %s", payload)
            logger.warning(
                "摄像头采集进程提前退出或采集异常（第 %d 条命令）%s",
                index + 1,
                f": {tail}" if tail else "",
            )
        raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)

    def frames(self) -> Iterator[bytes]:
        """产出首帧之后的后继帧；进程退出/异常/停止时结束迭代。"""
        while True:
            kind, payload = self._buffer.get()
            if self._stopped:
                return
            if kind == "frame":
                yield payload
                continue
            if kind == "error":
                logger.warning("摄像头采集切帧异常: %s", payload)
            tail = self.stderr_tail()
            if tail:
                logger.warning("摄像头采集子进程结束信息: %s", tail)
            return

    def stderr_tail(self) -> str:
        """返回 stderr 尾部文本（有界，仅异常时供日志使用）。"""
        with self._stderr_lock:
            data = bytes(self._stderr_buf)
        return data.decode("utf-8", errors="replace").strip()

    def stop(self) -> None:
        """终止采集子进程并释放设备；可重复调用且并发安全。"""
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            proc = self._proc
            self._proc = None
            self._buffer.put_terminal("eof", None)
            self._terminate_process(proc)
            self._join_threads(timeout=0.5)

    # ---- 内部实现 ----
    def _begin_attempt(self, command: list[str]) -> None:
        buf = _FrameBuffer(self._max_queued_frames)
        self._buffer = buf
        with self._stderr_lock:
            self._stderr_buf.clear()
        self._stderr_thread = None
        self._reader_thread = None
        proc = self._spawn(command)
        self._proc = proc

        stderr = getattr(proc, "stderr", None)
        if stderr is not None:
            stderr_thread = threading.Thread(
                target=self._stderr_loop,
                args=(stderr,),
                name="xiaoyao-camera-stderr",
                daemon=True,
            )
            stderr_thread.start()
            self._stderr_thread = stderr_thread

        reader_thread = threading.Thread(
            target=self._reader_loop,
            args=(proc, buf),
            name="xiaoyao-camera-reader",
            daemon=True,
        )
        reader_thread.start()
        self._reader_thread = reader_thread

    def _reader_loop(self, proc, out_buffer: _FrameBuffer) -> None:
        try:
            stream = proc.stdout
            for frame in read_jpeg_frames(stream, self._max_frame_bytes):
                if self._stopped:
                    return
                out_buffer.put_frame(frame)
        except Exception as exc:
            if not self._stopped:
                out_buffer.put_terminal("error", exc)
            return
        if not self._stopped:
            out_buffer.put_terminal("eof", None)

    def _stderr_loop(self, stream) -> None:
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    return
                with self._stderr_lock:
                    self._stderr_buf.extend(chunk)
                    if len(self._stderr_buf) > self._stderr_limit:
                        del self._stderr_buf[:-self._stderr_limit]
        except Exception:
            return

    def _wait_outcome(self, timeout: float):
        try:
            return self._buffer.get(timeout=timeout)
        except queue.Empty:
            return ("timeout", None)

    def _abort_attempt(self) -> None:
        proc = self._proc
        self._proc = None
        self._terminate_process(proc)
        self._join_threads(timeout=0.5)

    @staticmethod
    def _safe_close(stream) -> None:
        if stream is None:
            return
        try:
            stream.close()
        except Exception:
            pass

    def _terminate_process(self, proc) -> None:
        if proc is None:
            return
        self._safe_close(getattr(proc, "stdout", None))
        try:
            proc.terminate()
        except Exception:
            pass
        exited = False
        try:
            proc.wait(timeout=self._stop_grace_sec)
            exited = True
        except Exception:
            pass
        if not exited:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=KILL_WAIT_SEC)
            except Exception:
                pass
        # 孙进程若继承 stderr FD，terminate/kill 后仍可能占着管道；安全关闭
        self._safe_close(getattr(proc, "stderr", None))

    def _join_threads(self, timeout: float) -> None:
        current = threading.current_thread()
        for thread in (self._stderr_thread, self._reader_thread):
            if (
                thread is not None
                and thread is not current
                and thread.is_alive()
            ):
                thread.join(timeout=timeout)


class DisabledCamera:
    """一期无摄像头模式：cameraReady 恒为 false，不启动任何采集。"""

    def ready(self) -> bool:
        return False

    def acquire(self) -> CameraCapture:
        raise CameraUnavailableError(_UNAVAILABLE_NOT_CONNECTED)

    def release(self, capture) -> None:
        return None

    def shutdown(self) -> None:
        return None


_PENDING = object()


class CameraManager:
    """摄像头能力探测 + 单客户端原子抢占 + 活跃采集生命周期管理。"""

    def __init__(
        self,
        settings: CameraSettings,
        *,
        spawn: Callable[[list[str]], object] | None = None,
        which: Callable[[str], str | None] | None = None,
        clock: Callable[[], float] | None = None,
        exists: Callable[[str], bool] | None = None,
        access: Callable[[str, int], bool] | None = None,
        first_frame_timeout: float = DEFAULT_FIRST_FRAME_TIMEOUT,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        max_queued_frames: int = MAX_QUEUED_FRAMES,
        stop_grace_sec: float = STOP_GRACE_SEC,
        capture_factory: Callable[[list[list[str]]], CameraCapture] | None = None,
    ):
        if max_queued_frames < 1:
            raise ValueError("max_queued_frames 必须 >= 1")
        self.settings = settings
        self._spawn = spawn
        self._which = which or shutil.which
        self._clock = clock or time.monotonic
        self._exists = exists or os.path.exists
        self._access = access or os.access
        self._first_frame_timeout = first_frame_timeout
        self._max_frame_bytes = max_frame_bytes
        self._max_queued_frames = max_queued_frames
        self._stop_grace_sec = stop_grace_sec
        self._capture_factory = capture_factory
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._active: object | None = None
        # 启动时探测并缓存后端可用性；后续 /status 与建流不再调用 which
        self._backend: str | None = None
        if settings.device:
            self._backend = resolve_backend(settings, self._which)

    @classmethod
    def from_environ(cls, environ=None, **kwargs) -> "CameraManager":
        return cls(load_camera_settings(environ), **kwargs)

    @property
    def backend(self) -> str | None:
        return self._backend

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active is not None

    def ready(self) -> bool:
        """能力就绪：已配置设备 + 节点存在且可读写 + 启动时探测到后端。

        纯内存 + os.path.exists/os.access，不启动子进程、不打开设备节点。
        """
        return self._device_unavailable_reason() is None

    def acquire(self) -> CameraCapture:
        """原子抢占单客户端槽位并等待首帧；失败时清理并抛 Camera*Error。"""
        with self._lock:
            if self._closed.is_set():
                raise CameraUnavailableError(_UNAVAILABLE_NOT_CONNECTED)
            if self._active is not None:
                raise CameraBusyError(_BUSY_MESSAGE)
            self._active = _PENDING
        capture: CameraCapture | None = None
        try:
            reason = self._device_unavailable_reason()
            if reason is not None:
                raise CameraUnavailableError(reason)
            commands = build_capture_commands(self._backend, self.settings)
            capture = self._new_capture(commands)
            with self._lock:
                if self._closed.is_set():
                    raise CameraUnavailableError(_UNAVAILABLE_NOT_CONNECTED)
                self._active = capture
            capture.start_first_frame(self._first_frame_timeout)
            with self._lock:
                if self._closed.is_set():
                    raise CameraUnavailableError(_UNAVAILABLE_CAPTURE_FAILED)
            return capture
        except BaseException:
            if capture is not None:
                capture.stop()
            with self._lock:
                if self._active is capture or self._active is _PENDING:
                    self._active = None
            raise

    def release(self, capture) -> None:
        if capture is None:
            return
        try:
            capture.stop()
        finally:
            with self._lock:
                if self._active is capture:
                    self._active = None

    def shutdown(self) -> None:
        """置关闭标记并终止活跃采集（可重复调用，不留下采集子进程）。"""
        self._closed.set()
        with self._lock:
            active = self._active
            self._active = None
        if active is not None and active is not _PENDING:
            try:
                active.stop()
            except Exception:  # pragma: no cover - stop 已幂等兜底
                logger.exception("停止摄像头采集进程失败")

    def _device_unavailable_reason(self) -> str | None:
        if self._closed.is_set():
            return _UNAVAILABLE_NOT_CONNECTED
        settings = self.settings
        if not settings.device:
            return _UNAVAILABLE_NOT_CONNECTED
        if self._backend is None:
            return _UNAVAILABLE_NOT_CONNECTED
        try:
            if not self._exists(settings.device):
                return _UNAVAILABLE_NOT_CONNECTED
            if not (
                self._access(settings.device, os.R_OK)
                and self._access(settings.device, os.W_OK)
            ):
                return _UNAVAILABLE_NO_PERMISSION
        except (OSError, ValueError):
            return _UNAVAILABLE_NOT_CONNECTED
        return None

    def _new_capture(self, commands: list[list[str]]) -> CameraCapture:
        if self._capture_factory is not None:
            return self._capture_factory(commands)
        kwargs = {
            "clock": self._clock,
            "max_frame_bytes": self._max_frame_bytes,
            "max_queued_frames": self._max_queued_frames,
            "stop_grace_sec": self._stop_grace_sec,
        }
        if self._spawn is not None:
            kwargs["spawn"] = self._spawn
        return CameraCapture(commands, **kwargs)
