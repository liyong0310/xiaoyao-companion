"""局域网远程控制 HTTP 服务（标准库，随主程序常驻，不经云端）。

契约要点（接口契约 v1.0 + v1.1 澄清 + v1.2 二期摄像头 MJPEG + v1.3 远程关机）：
- 仅监听局域网，明文 HTTP，固定 Bearer token；token 来自 XIAOYAO_REMOTE_TOKEN。
- HTTP 线程只做鉴权/校验/入队 + 状态读取；主循环是唯一命令消费者。
- 本模块不 import wake.py/asr.py/tts.py，只依赖注入的 RemoteController 接口。
- 环境变量：XIAOYAO_REMOTE_TOKEN（必填，空则不启动）、XIAOYAO_REMOTE_HOST
  （默认 0.0.0.0）、XIAOYAO_REMOTE_PORT（默认 8080）、
  XIAOYAO_ALLOW_REMOTE_SHUTDOWN（仅值为 1 时启用 shutdown_device，默认关闭）；
  二期摄像头环境变量见 companion/camera.py（未配置 XIAOYAO_CAMERA_DEVICE 时保持
  一期无摄像头模式）。
- 摄像头采集在独立子进程中进行，仅已有鉴权客户端连接时才启动；cameraReady
  为纯能力探测（不启动子进程、不打开设备节点）。
- 远程关机：受理后先写并 flush 200，再由 daemon 定时线程延迟固定 2 秒执行；
  关机中窗口内任何命令返回 409 busy「设备正在关机」；执行失败恢复可服务状态。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import logging
import os
import queue
import socket
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from . import camera as camera_module
from . import shutdown as shutdown_module

logger = logging.getLogger(__name__)

SERVICE_VERSION = "0.1.0"
API_PREFIX = "/api/v1"

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080
TOKEN_ENV = "XIAOYAO_REMOTE_TOKEN"
HOST_ENV = "XIAOYAO_REMOTE_HOST"
PORT_ENV = "XIAOYAO_REMOTE_PORT"
CAMERA_DEVICE_ENV = "XIAOYAO_CAMERA_DEVICE"
ALLOW_REMOTE_SHUTDOWN_ENV = "XIAOYAO_ALLOW_REMOTE_SHUTDOWN"
MIN_TOKEN_LEN = 16

MAX_BODY_BYTES = 16 * 1024
MAX_REMINDER_TEXT = 200
MAX_REMINDER_ID = 64

# 单连接读写超时（秒）：防止慢速/半开连接永久占用线程
DEFAULT_REQUEST_TIMEOUT_SEC = 10.0
# MJPEG 流每帧写超时（秒）：用于检测死连接，流连接不适用整体 10s 超时
STREAM_WRITE_TIMEOUT_SEC = 5.0
# 并发连接上限：超限直接 503 JSON
DEFAULT_MAX_CONNECTIONS = 32
# 在途命令有效期（秒）：主循环取出时超过该时长视为过期并丢弃
COMMAND_TTL_SEC = 5.0
# 未授权失败按 IP 的统计窗口/告警节流（无阻塞，不 sleep 占用连接槽）
AUTH_FAILURE_THRESHOLD = 5
AUTH_FAILURE_WINDOW_SEC = 60.0
AUTH_FAILURE_LOG_INTERVAL_SEC = 5.0
AUTH_FAILURE_MAX_IPS = 1024

COMMAND_WAKE = "wake_conversation"
COMMAND_STOP = "stop_conversation"
COMMAND_PLAY_REMINDER = "play_reminder"
COMMAND_TEST_ANNOUNCEMENT = "test_announcement"
COMMAND_SHUTDOWN = "shutdown_device"
SUPPORTED_COMMANDS = frozenset(
    {
        COMMAND_WAKE,
        COMMAND_STOP,
        COMMAND_PLAY_REMINDER,
        COMMAND_TEST_ANNOUNCEMENT,
        COMMAND_SHUTDOWN,
    }
)
VALID_MODES = frozenset({"idle", "listening", "chatting", "reminder"})

# 远程关机：延迟固定为 2 秒（实现常量，非环境变量）
SHUTDOWN_DELAY_SEC = 2.0
SHUTDOWN_ACCEPTED_MESSAGE = "设备将在 2 秒后关机"
SHUTDOWN_DISABLED_MESSAGE = "远程关机未启用"
SHUTDOWN_BUSY_MESSAGE = "设备正在关机"

_ALLOWED_METHODS = {
    f"{API_PREFIX}/health": "GET",
    f"{API_PREFIX}/status": "GET",
    f"{API_PREFIX}/commands": "POST",
    f"{API_PREFIX}/camera/stream": "GET",
}

_ERROR_TEXTS = {
    400: ("invalid_request", "请求无效"),
    401: ("unauthorized", "未授权"),
    403: ("forbidden", "禁止操作"),
    404: ("not_found", "接口不存在"),
    405: ("method_not_allowed", "请求方法不允许"),
    409: ("busy", "设备正忙"),
    413: ("payload_too_large", "请求体过大"),
    500: ("internal", "服务器内部错误"),
    503: ("unavailable", "服务不可用"),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _error_payload(code: str, message: str) -> dict:
    return {
        "success": False,
        "message": message,
        "error": {"code": code, "message": message},
    }


class RemoteApiError(Exception):
    """命令校验/忙碌矩阵等业务错误，携带 HTTP 状态码与契约错误码。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RemoteConfig:
    token: str = field(repr=False)
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    camera_device: str | None = None
    allow_remote_shutdown: bool = False


def load_remote_config(environ=None) -> RemoteConfig | None:
    """从环境变量读取配置；token 为空/纯空白时返回 None（不启动服务）。"""
    env = os.environ if environ is None else environ
    raw_token = env.get(TOKEN_ENV, "")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    if not token:
        logger.error("未配置 %s，远程控制服务未启动", TOKEN_ENV)
        return None
    if len(token) < MIN_TOKEN_LEN:
        logger.warning(
            "远程控制令牌长度不足 %d 字符，建议使用更长的随机令牌", MIN_TOKEN_LEN
        )

    host_raw = env.get(HOST_ENV)
    host = host_raw.strip() if isinstance(host_raw, str) else ""
    if not host:
        host = DEFAULT_HOST

    port_raw = env.get(PORT_ENV)
    port_text = port_raw.strip() if isinstance(port_raw, str) else ""
    if port_text:
        try:
            port = int(port_text)
        except ValueError:
            logger.error("%s 配置无效（%r），远程控制服务未启动", PORT_ENV, port_text)
            return None
        if not 0 <= port <= 65535:
            logger.error("%s 超出范围（%s），远程控制服务未启动", PORT_ENV, port_text)
            return None
    else:
        port = DEFAULT_PORT

    camera_raw = env.get(CAMERA_DEVICE_ENV)
    camera_device = (
        camera_raw.strip()
        if isinstance(camera_raw, str) and camera_raw.strip()
        else None
    )

    shutdown_raw = env.get(ALLOW_REMOTE_SHUTDOWN_ENV)
    shutdown_text = shutdown_raw.strip() if isinstance(shutdown_raw, str) else ""
    allow_remote_shutdown = shutdown_text == "1"
    if shutdown_text and not allow_remote_shutdown:
        logger.warning(
            "%s 配置值无效（仅值为 1 时启用），远程关机保持关闭",
            ALLOW_REMOTE_SHUTDOWN_ENV,
        )
    return RemoteConfig(
        host=host,
        port=port,
        token=token,
        camera_device=camera_device,
        allow_remote_shutdown=allow_remote_shutdown,
    )


def _schedule_shutdown_timer(delay_sec: float, callback: Callable[[], None]) -> None:
    """默认调度器：启动 daemon 定时线程延迟执行关机回调，不阻塞 HTTP 线程。"""
    timer = threading.Timer(delay_sec, callback)
    timer.daemon = True
    timer.name = "xiaoyao-remote-shutdown"
    timer.start()


def _validate_play_reminder_params(params: dict) -> dict:
    """校验 play_reminder 参数并返回规范化 payload（HTTP 与内部提交共用）。"""
    text = params.get("text")
    if not isinstance(text, str):
        raise RemoteApiError(400, "invalid_request", "缺少播报文本 text")
    text = text.strip()
    if not 1 <= len(text) <= MAX_REMINDER_TEXT:
        raise RemoteApiError(
            400, "invalid_request", "播报文本长度须为 1~200 字符"
        )
    payload: dict = {"text": text}
    reminder_id = params.get("reminderId")
    if reminder_id is not None:
        if not isinstance(reminder_id, str) or len(reminder_id) > MAX_REMINDER_ID:
            raise RemoteApiError(
                400, "invalid_request", "reminderId 须为不超过 64 字符的字符串"
            )
        payload["reminderId"] = reminder_id
    return payload


class RemoteController:
    """HTTP 层与主循环之间的共享状态 + 单槽命令队列（maxsize=1）。

    - 主循环通过 set_mode/begin_activity/end_activity 维护 mode 与取消事件；
    - HTTP 线程通过 dispatch_command 校验并入队/置取消事件；stop 走独立
      stop_event 旁路，不占命令队列，因此不受 maxsize=1 限制；
    - shutdown_device 受理后置关机中标记（锁内原子抢占）；HTTP 层先写并 flush 200，
      再由可注入调度器延迟固定 2 秒调用可注入执行器；窗口内所有命令
      409 busy「设备正在关机」。
    """

    def __init__(
        self,
        *,
        initial_mode: str = "idle",
        microphone_ready: Callable[[], bool] | None = None,
        speaker_ready: Callable[[], bool] | None = None,
        clock: Callable[[], float] | None = None,
        allow_remote_shutdown: bool = False,
        shutdown_executor: Callable[[], bool] | None = None,
        shutdown_scheduler: Callable[[float, Callable[[], None]], None] | None = None,
    ):
        if initial_mode not in VALID_MODES:
            raise ValueError(f"无效 mode: {initial_mode}")
        self._lock = threading.Lock()
        self._mode = initial_mode
        self._cancel_event = threading.Event()
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._microphone_ready = microphone_ready or (lambda: False)
        self._speaker_ready = speaker_ready or (lambda: False)
        self._clock = clock or time.monotonic
        self._started_monotonic = self._clock()
        self._allow_remote_shutdown = bool(allow_remote_shutdown)
        if shutdown_executor is not None:
            self._shutdown_executor: Callable[[], bool] | None = shutdown_executor
        elif self._allow_remote_shutdown:
            self._shutdown_executor = shutdown_module.make_shutdown_executor()
        else:
            self._shutdown_executor = None
        self._shutdown_scheduler = shutdown_scheduler or _schedule_shutdown_timer
        self._shutting_down = False
        self._shutdown_scheduled = False
        self._shutdown_cancel_owned = False
        # 内部回调监听器（药盒 MQTT 联动等可选功能注册；默认无监听器，不影响 HTTP 行为）
        self._announcement_listeners: list[
            Callable[[str | None, bool, str | None], None]
        ] = []
        self._shutdown_listeners: list[Callable[[], None]] = []

    def configure_remote_shutdown(self, allow: bool, *, environ=None) -> None:
        """按启动配置启用/关闭远程关机；已注入的执行器优先，否则按环境构建默认执行器。"""
        with self._lock:
            needs_executor = bool(allow) and self._shutdown_executor is None
        executor = (
            shutdown_module.make_shutdown_executor(environ)
            if needs_executor
            else None
        )
        with self._lock:
            self._allow_remote_shutdown = bool(allow)
            if executor is not None:
                self._shutdown_executor = executor

    @property
    def started_monotonic(self) -> float:
        return self._started_monotonic

    def uptime_seconds(self) -> int:
        """monotonic 启动时长（/health 与 /status 同源）。"""
        return int(max(0.0, self._clock() - self._started_monotonic))

    # ---- 主循环侧接口 ----
    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"无效 mode: {mode}")
        with self._lock:
            self._mode = mode

    def begin_activity(self, mode: str, *,
                       discard_pending: bool = False) -> threading.Event:
        """进入 chatting/reminder：清理取消标志并返回本次活动的 cancel 事件。

        discard_pending=True 时在同一把锁内先丢弃队列中残留的 idle 命令，
        避免硬件唤醒与远程入队竞态导致对话结束后执行过期命令。
        """
        if mode not in VALID_MODES:
            raise ValueError(f"无效 mode: {mode}")
        discarded: list[str | None] = []
        with self._lock:
            if discard_pending:
                while True:
                    try:
                        item = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    discarded.append(item.get("command"))
            self._cancel_event.clear()
            self._mode = mode
            event = self._cancel_event
        for command in discarded:
            logger.info("进入 %s 前丢弃在途远程命令: %s", mode, command)
        return event

    def end_activity(self, restore_mode: str = "idle") -> None:
        """结束活动并回落到指定 mode（reminder 回落到播放前状态）。"""
        if restore_mode not in VALID_MODES:
            raise ValueError(f"无效 mode: {restore_mode}")
        with self._lock:
            self._mode = restore_mode
            self._cancel_event.clear()

    def poll_command(self) -> dict | None:
        """主循环非阻塞取出唯一在途命令；过期或非 idle 状态下的命令直接丢弃。"""
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return None
            command = item.get("command")
            with self._lock:
                mode = self._mode
            if mode != "idle":
                logger.warning(
                    "丢弃非 idle（%s）状态下的在途远程命令: %s", mode, command
                )
                continue
            enqueued_at = item.get("_enqueuedAt")
            if enqueued_at is not None:
                age = self._clock() - enqueued_at
                if age > COMMAND_TTL_SEC:
                    logger.warning(
                        "丢弃过期远程命令: %s（已等待 %.1fs）", command, age
                    )
                    continue
            result = {"command": command, "params": item.get("params", {})}
            # 仅内部提交（药盒 MQTT）携带的关联 token 原样返回，HTTP 命令无此字段
            if "_announcementToken" in item:
                result["_announcementToken"] = item["_announcementToken"]
            return result

    # ---- HTTP 侧接口 ----
    def status_snapshot(self) -> dict:
        """纯内存快照：不启动任何子进程，仅调用注入的可用性回调。"""
        with self._lock:
            mode = self._mode
        try:
            microphone_ready = bool(self._microphone_ready())
        except Exception:
            logger.exception("读取 microphoneReady 状态失败")
            microphone_ready = False
        try:
            speaker_ready = bool(self._speaker_ready())
        except Exception:
            logger.exception("读取 speakerReady 状态失败")
            speaker_ready = False
        return {
            "online": True,
            "mode": mode,
            "microphoneReady": microphone_ready,
            "cameraReady": False,  # 一期无摄像头模式固定 false
            "speakerReady": speaker_ready,
            "firmwareVersion": SERVICE_VERSION,
            "uptimeSeconds": self.uptime_seconds(),
            "updatedAt": _utc_now(),
        }

    def dispatch_command(self, command: str, params: dict) -> str:
        """校验并受理命令；返回 200 message，失败抛 RemoteApiError。

        校验顺序（契约 v1.3）：400（未知命令/参数非法）→ 403（关机未启用）
        → 409（关机中窗口）→ 各命令正常忙碌矩阵。
        """
        if command not in SUPPORTED_COMMANDS:
            raise RemoteApiError(400, "invalid_request", "未知命令")

        payload: dict = {}
        if command == COMMAND_PLAY_REMINDER:
            payload = _validate_play_reminder_params(params)
        elif command == COMMAND_SHUTDOWN:
            if params:
                raise RemoteApiError(
                    400, "invalid_request", "shutdown_device 不接受参数"
                )
            if not self._allow_remote_shutdown:
                raise RemoteApiError(403, "forbidden", SHUTDOWN_DISABLED_MESSAGE)

        if command == COMMAND_SHUTDOWN:
            return self._accept_shutdown()

        # 各命令分支在锁内检查关机中窗口（409 busy「设备正在关机」）。
        if command == COMMAND_WAKE:
            with self._lock:
                if self._shutting_down:
                    raise RemoteApiError(409, "busy", SHUTDOWN_BUSY_MESSAGE)
                if self._mode == "listening":
                    return "已在监听"
                if self._mode == "chatting":
                    return "已在对话中"
                if self._mode == "reminder":
                    raise RemoteApiError(409, "busy", "正在播报，请先停止")
                self._enqueue_locked(command, payload)
                return "已开始"

        if command == COMMAND_STOP:
            # stop 走独立 cancel_event 旁路，不占命令队列，队列满时也返回 200
            with self._lock:
                if self._shutting_down:
                    raise RemoteApiError(409, "busy", SHUTDOWN_BUSY_MESSAGE)
                if self._mode in ("chatting", "reminder"):
                    self._cancel_event.set()
                    return "已请求停止"
                return "当前无进行中的对话"

        # play_reminder / test_announcement：仅 idle 可入队（一期 --mic 不支持）
        return self._enqueue_announcement(command, payload)

    def submit_medicine_reminder(
        self,
        text: str,
        reminder_id: str | None = None,
        *,
        token: str | None = None,
    ) -> str:
        """药盒 MQTT 侧内部提交提醒播报（不经 HTTP，不改变 HTTP 契约）。

        与 dispatch_command("play_reminder", ...) 共享参数校验、忙碌矩阵与
        入队路径；失败抛出与 HTTP 路径一致的 RemoteApiError（400/409/503）。
        ``token`` 为可选内部关联键（如药盒 boxId/提交标识），随队列项透传到
        ``note_announcement_finished``，用于多药盒同 reminderId 时精确回执。
        """
        params: dict = {"text": text}
        if reminder_id is not None:
            params["reminderId"] = reminder_id
        payload = _validate_play_reminder_params(params)
        extra = {"_announcementToken": token} if token is not None else None
        return self._enqueue_announcement(
            COMMAND_PLAY_REMINDER, payload, extra=extra
        )

    @property
    def shutting_down(self) -> bool:
        """关机中窗口标记（远程关机受理后约 2 秒内为 True）。"""
        with self._lock:
            return self._shutting_down

    def speaker_available(self) -> bool:
        """供内部/药盒 MQTT 判定播报能力（异常视为不可用，不影响 HTTP 矩阵）。"""
        try:
            return bool(self._speaker_ready())
        except Exception:
            logger.exception("读取 speakerReady 状态失败")
            return False

    def add_announcement_listener(
        self, listener: Callable[[str | None, bool, str | None], None]
    ) -> None:
        with self._lock:
            if listener not in self._announcement_listeners:
                self._announcement_listeners.append(listener)

    def remove_announcement_listener(
        self, listener: Callable[[str | None, bool, str | None], None]
    ) -> None:
        with self._lock:
            try:
                self._announcement_listeners.remove(listener)
            except ValueError:
                pass

    def add_shutdown_listener(self, listener: Callable[[], None]) -> None:
        with self._lock:
            if listener not in self._shutdown_listeners:
                self._shutdown_listeners.append(listener)

    def remove_shutdown_listener(self, listener: Callable[[], None]) -> None:
        with self._lock:
            try:
                self._shutdown_listeners.remove(listener)
            except ValueError:
                pass

    def note_announcement_finished(
        self,
        reminder_id: str | None,
        ok: bool,
        *,
        token: str | None = None,
    ) -> None:
        """播报结束通知（主循环在 _play_remote_announcement 的 finally 调用）。

        仅通知已注册监听器；``token`` 为内部提交时携带的关联键（HTTP 命令为
        None）；监听器异常不会影响主循环/HTTP 语义。
        """
        with self._lock:
            listeners = list(self._announcement_listeners)
        for listener in listeners:
            try:
                listener(reminder_id, bool(ok), token)
            except Exception:
                logger.exception("播报完成回调监听器异常")

    def _enqueue_announcement(
        self, command: str, payload: dict, *, extra: dict | None = None
    ) -> str:
        """play_reminder / test_announcement 忙碌矩阵与入队（HTTP 与内部共用）。

        优先级：409（关机中/mode 非 idle）→ 503（无可用 speaker）；
        外部回调 speaker_ready 在锁外调用。
        """
        with self._lock:
            if self._shutting_down:
                raise RemoteApiError(409, "busy", SHUTDOWN_BUSY_MESSAGE)
            if self._mode != "idle":
                raise RemoteApiError(409, "busy", "设备正忙，请稍后再试")
        speaker_ready = self._speaker_ready()
        with self._lock:
            if self._shutting_down:
                raise RemoteApiError(409, "busy", SHUTDOWN_BUSY_MESSAGE)
            if self._mode != "idle":
                raise RemoteApiError(409, "busy", "设备正忙，请稍后再试")
            if not speaker_ready:
                raise RemoteApiError(503, "unavailable", "语音播报不可用")
            self._enqueue_locked(command, payload, extra=extra)
            return "已开始"

    def _accept_shutdown(self) -> str:
        """原子抢占关机中标记、停止当前活动并清空在途命令。

        锁内完成「检查 + 置位」：并发到达的另一 shutdown/命令看到已置位即 409。
        延迟定时器不在此处启动：由 HTTP 层在 200 响应写并 flush 后调用
        start_shutdown_countdown()，确保 2 秒计时从响应发出之后开始。
        """
        discarded: list[str | None] = []
        with self._lock:
            if self._shutting_down:
                raise RemoteApiError(409, "busy", SHUTDOWN_BUSY_MESSAGE)
            mode = self._mode
            cancel_owned = False
            if mode in ("chatting", "reminder") and not self._cancel_event.is_set():
                # 等价 stop 旁路：取消监听/说话/播报；记录本次是否实际置位
                self._cancel_event.set()
                cancel_owned = True
            # 丢弃尚未消费的在途命令，避免关机延迟窗口内启动新活动
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                discarded.append(item.get("command"))
            self._shutting_down = True
            self._shutdown_scheduled = False
            self._shutdown_cancel_owned = cancel_owned
            shutdown_listeners = list(self._shutdown_listeners)
        for discarded_command in discarded:
            logger.info("受理远程关机前丢弃在途远程命令: %s", discarded_command)
        logger.info(
            "已受理远程关机请求（当前 mode=%s），200 响应发出后将延迟 %.0f 秒执行关机",
            mode,
            SHUTDOWN_DELAY_SEC,
        )
        for listener in shutdown_listeners:
            try:
                listener()
            except Exception:
                logger.exception("关机开始回调监听器异常")
        return SHUTDOWN_ACCEPTED_MESSAGE

    def start_shutdown_countdown(self) -> bool:
        """在 200 响应写并 flush 后启动 2 秒延迟定时器（由 HTTP 层调用）。

        调度失败时 200 已发出无法回滚：记录日志并恢复可服务状态，设备保持运行。
        """
        with self._lock:
            if not self._shutting_down or self._shutdown_scheduled:
                return False
            self._shutdown_scheduled = True
        try:
            self._shutdown_scheduler(
                SHUTDOWN_DELAY_SEC, self._run_scheduled_shutdown
            )
        except Exception:
            logger.exception("调度远程关机任务失败，设备保持运行并恢复可服务状态")
            self._recover_after_shutdown_failure()
            return False
        logger.info("远程关机定时器已启动：将在 %.0f 秒后执行", SHUTDOWN_DELAY_SEC)
        return True

    def _recover_after_shutdown_failure(self) -> None:
        """执行/调度失败后恢复可服务状态；只清理本次关机流程自己置位的取消标记。"""
        with self._lock:
            self._shutting_down = False
            self._shutdown_scheduled = False
            if self._shutdown_cancel_owned:
                self._cancel_event.clear()
            self._shutdown_cancel_owned = False

    def _run_scheduled_shutdown(self) -> None:
        """延迟到期后的回调：成功保持关机中等待系统退出；失败恢复可服务状态。"""
        executor = self._shutdown_executor
        try:
            if executor is None:
                raise RuntimeError("未配置关机执行器")
            success = bool(executor())
        except Exception:
            logger.exception("执行远程关机命令异常，设备保持运行并恢复可服务状态")
            success = False
        if success:
            logger.info("远程关机命令已执行，等待系统关闭")
            return
        logger.error("远程关机命令执行失败，设备保持运行并恢复可服务状态")
        self._recover_after_shutdown_failure()

    def _enqueue_locked(
        self, command: str, params: dict, *, extra: dict | None = None
    ) -> None:
        item = {
            "command": command,
            "params": params,
            "_enqueuedAt": self._clock(),
        }
        if extra:
            item.update(extra)
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            raise RemoteApiError(409, "busy", "上一条指令仍在处理中") from None


class RemoteHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, controller: RemoteController, token: str,
                 max_connections: int = DEFAULT_MAX_CONNECTIONS,
                 camera=None):
        if max_connections < 1:
            raise ValueError("max_connections 必须 >= 1")
        self.controller = controller
        # 默认禁用摄像头：直接构造 RemoteService 时保持一期无摄像头行为
        self.camera = camera if camera is not None else camera_module.DisabledCamera()
        self.token_bytes = token.encode("utf-8")
        self.started_monotonic = controller.started_monotonic
        self._clock = time.monotonic
        self.max_connections = int(max_connections)
        self._connection_slots = threading.BoundedSemaphore(self.max_connections)
        self._capacity_lock = threading.Lock()
        self._active_connections = 0
        self._auth_failures_lock = threading.Lock()
        # ip -> (连续失败次数, 最近失败时间, 最近告警时间)
        self._auth_failures: dict[str, tuple[int, float, float]] = {}
        super().__init__(server_address, _RemoteRequestHandler)

    @property
    def active_connections(self) -> int:
        with self._capacity_lock:
            return self._active_connections

    def process_request(self, request, client_address) -> None:
        if not self._connection_slots.acquire(blocking=False):
            self._reject_over_capacity(request, client_address)
            return
        with self._capacity_lock:
            self._active_connections += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self._capacity_lock:
                self._active_connections -= 1
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._capacity_lock:
                self._active_connections -= 1
            self._connection_slots.release()

    def _reject_over_capacity(self, request, client_address) -> None:
        host = client_address[0] if client_address else "-"
        logger.warning(
            "远程控制并发连接数达到上限（%d），拒绝新连接（客户端 %s）",
            self.max_connections, host,
        )
        body = json.dumps(
            _error_payload("unavailable", "并发连接过多"), ensure_ascii=False
        ).encode("utf-8")
        head = (
            b"HTTP/1.0 503 Service Unavailable\r\n"
            b"Content-Type: application/json; charset=utf-8\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Cache-Control: no-store\r\n"
            b"Connection: close\r\n\r\n"
        )
        try:
            request.settimeout(1.0)  # 拒绝路径也不能阻塞 accept 线程
            request.sendall(head + body)
            # 半关闭后短时间读掉客户端已发送的请求数据，避免带未读数据 close 触发 RST
            try:
                request.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            deadline = time.monotonic() + 0.05
            drained = 0
            while drained < 8192:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    break
                request.settimeout(remain)
                try:
                    chunk = request.recv(4096)
                except OSError:
                    break
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def note_auth_failure(self, client_ip: str) -> int:
        """记录按 IP 的连续鉴权失败（无阻塞时间戳窗口，不 sleep 占连接槽）。

        返回该 IP 在窗口内的连续失败次数；达到阈值后按间隔节流告警日志。
        """
        now = self._clock()
        should_log = False
        with self._auth_failures_lock:
            entry = self._auth_failures.get(client_ip)
            if entry is None or now - entry[1] > AUTH_FAILURE_WINDOW_SEC:
                count, last_log = 1, 0.0
            else:
                count, last_log = entry[0] + 1, entry[2]
            if count >= AUTH_FAILURE_THRESHOLD and (
                count == AUTH_FAILURE_THRESHOLD
                or now - last_log >= AUTH_FAILURE_LOG_INTERVAL_SEC
            ):
                should_log = True
                last_log = now
            self._auth_failures[client_ip] = (count, now, last_log)
            if len(self._auth_failures) > AUTH_FAILURE_MAX_IPS:
                # 按最旧失败时间淘汰，避免整表清空重置其他 IP 计数
                oldest = min(
                    (ip for ip in self._auth_failures if ip != client_ip),
                    key=lambda ip: self._auth_failures[ip][1],
                )
                del self._auth_failures[oldest]
        if should_log:
            logger.warning(
                "远程控制接口鉴权连续失败 %d 次（客户端 %s），请检查令牌配置",
                count, client_ip,
            )
        return count

    def note_auth_success(self, client_ip: str) -> None:
        with self._auth_failures_lock:
            self._auth_failures.pop(client_ip, None)

    def handle_error(self, request, client_address):
        host = client_address[0] if client_address else "-"
        logger.exception("远程控制请求处理异常（客户端 %s）", host)


class _RemoteRequestHandler(BaseHTTPRequestHandler):
    server: RemoteHTTPServer  # type: ignore[assignment]
    # 保持默认 protocol_version（HTTP/1.0），响应显式 Content-Length
    # 单连接读写超时：慢速/半开连接不会永久占用线程（BaseHTTPRequestHandler 捕获 TimeoutError）
    timeout = DEFAULT_REQUEST_TIMEOUT_SEC

    # ---- 日志：只记方法 + 路径（不含 query）+ 状态码 + 耗时 ----
    def handle_one_request(self) -> None:
        self._request_started = time.monotonic()
        self._response_status: int | None = None
        self._response_sent = False
        self._body_consumed = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("远程控制客户端连接中断")
        except TimeoutError:
            logger.warning("远程控制请求读取/写入超时，关闭连接")
            self.close_connection = True
        except Exception:
            logger.exception("处理远程控制请求时发生未预期异常")
            if not getattr(self, "_response_sent", False):
                try:
                    self._send_json(
                        500, _error_payload("internal", "服务器内部错误")
                    )
                except Exception:
                    pass
        finally:
            self._drain_unread_body()

    def _drain_unread_body(self) -> None:
        """响应后关闭连接前，尽量读掉小体积未读请求体，避免 TCP RST 吞掉响应。

        仅处理 <=16KB 且声明了 Content-Length 的请求；最多等待 0.05s，
        防止慢速/恶意客户端拖住连接槽。超大 body（413）不读取。
        """
        if getattr(self, "_body_consumed", True):
            return
        headers = getattr(self, "headers", None)
        if not headers:
            return
        length_header = headers.get("Content-Length")
        if not length_header:
            return
        try:
            remaining = int(length_header.strip())
        except (TypeError, ValueError):
            return
        if remaining <= 0 or remaining > MAX_BODY_BYTES:
            return
        try:
            deadline = time.monotonic() + 0.05
            while remaining > 0:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    break
                self.connection.settimeout(remain)
                chunk = self.rfile.read(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, ValueError):
            pass

    def send_response(self, code: int, message: str | None = None) -> None:
        self._response_status = int(code)
        super().send_response(code, message)

    def log_message(self, format: str, *args) -> None:
        method = getattr(self, "command", "-") or "-"
        raw_path = getattr(self, "path", "") or ""
        path = raw_path.split("?", 1)[0] or "/"
        status = getattr(self, "_response_status", None)
        if status is None:
            status = "-"
        started = getattr(self, "_request_started", None)
        elapsed_ms = (
            (time.monotonic() - started) * 1000.0 if started is not None else 0.0
        )
        logger.info("%s %s %s %.1fms", method, path, status, elapsed_ms)

    def log_error(self, format: str, *args) -> None:
        # 统一走 JSON 错误响应；日志只记录错误类型与安全访问行，不写原始请求内容
        try:
            text = format % args if args else str(format)
        except Exception:
            text = str(format)
        if "timed out" in text.lower() or "timeout" in text.lower():
            logger.warning("远程控制请求读取/写入超时，关闭连接")
        else:
            logger.warning("远程控制请求处理错误")
        self.log_message(format, *args)

    # ---- 统一 JSON 响应/错误 ----
    def _send_json(
        self,
        status: int,
        payload: dict,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        self._response_status = status
        # 先置位再发响应头：无论状态行/头/体哪一步写超时，都不再尝试二次写入
        self._response_sent = True
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in headers or ():
                self.send_header(name, value)
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except TimeoutError:
            logger.warning("写远程控制响应超时，关闭连接")
            self.close_connection = True

    def _send_error(
        self,
        status: int,
        code: str,
        message: str,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self._send_json(status, _error_payload(code, message), headers=headers)

    def _send_unauthorized(self) -> None:
        client_ip = self.client_address[0] if self.client_address else "-"
        # 无阻塞：仅记录/节流告警，不 sleep 占用并发槽，仍立即返回 401
        self.server.note_auth_failure(client_ip)
        self._send_error(
            401,
            "unauthorized",
            "未授权",
            headers=[("WWW-Authenticate", "Bearer")],
        )

    def send_error(self, code, message=None, explain=None) -> None:
        """重写 BaseHTTPRequestHandler.send_error，禁止 HTML 错误页。"""
        # 请求行解析失败时 BaseHTTPRequestHandler 的 request_version 仍为 HTTP/0.9，
        # 会导致 send_response_only 丢弃状态行与响应头；这里强制回落为 HTTP/1.0。
        if getattr(self, "request_version", None) in (None, "HTTP/0.9"):
            self.request_version = self.protocol_version or "HTTP/1.0"
        try:
            status = int(code)
        except (TypeError, ValueError):
            status = 500
        if status == 501:
            # 未定义 do_* 方法：先鉴权再按路由返回 405/404
            if not self._is_authorized():
                self._send_unauthorized()
                return
            path = self._request_path()
            allow = _ALLOWED_METHODS.get(path)
            if allow:
                self._send_error(
                    405,
                    "method_not_allowed",
                    "请求方法不允许",
                    headers=[("Allow", allow)],
                )
            else:
                self._send_error(404, "not_found", "接口不存在")
            return
        if status < 400 or status > 599:
            status = 500
        if status not in _ERROR_TEXTS:
            # 将框架产生的其他状态码（如 414/431/505）归一化到契约错误码集合
            status = 400 if status < 500 else 500
        err_code, text = _ERROR_TEXTS[status]
        headers = [("WWW-Authenticate", "Bearer")] if status == 401 else None
        self._send_error(status, err_code, text, headers=headers)

    # ---- 鉴权与路由 ----
    def _request_path(self) -> str:
        raw = getattr(self, "path", "") or "/"
        return urlsplit(raw).path or "/"

    def _is_authorized(self) -> bool:
        headers = getattr(self, "headers", None)
        header = headers.get("Authorization") if headers else None
        if not header:
            return False
        scheme, sep, provided = header.strip().partition(" ")
        if not sep or scheme.lower() != "bearer":
            return False
        provided = provided.strip()
        if not provided:
            return False
        return hmac.compare_digest(
            provided.encode("utf-8"), self.server.token_bytes
        )

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_OPTIONS(self) -> None:
        self._dispatch("OPTIONS")

    def _dispatch(self, method: str) -> None:
        try:
            # 先鉴权再路由：未授权访问不存在路径同样返回 401
            if not self._is_authorized():
                self._send_unauthorized()
                return
            client_ip = self.client_address[0] if self.client_address else "-"
            self.server.note_auth_success(client_ip)

            path = self._request_path()
            allow = _ALLOWED_METHODS.get(path)
            if allow is None:
                self._send_error(404, "not_found", "接口不存在")
                return
            if allow != method:
                self._send_error(
                    405,
                    "method_not_allowed",
                    "请求方法不允许",
                    headers=[("Allow", allow)],
                )
                return

            if method == "GET" and path == f"{API_PREFIX}/health":
                self._handle_health()
            elif method == "GET" and path == f"{API_PREFIX}/status":
                self._handle_status()
            elif method == "GET" and path == f"{API_PREFIX}/camera/stream":
                self._handle_camera_stream()
            elif method == "POST" and path == f"{API_PREFIX}/commands":
                self._handle_commands()
            else:  # pragma: no cover - 路由表已穷尽
                self._send_error(404, "not_found", "接口不存在")
        except RemoteApiError as exc:
            self._send_error(exc.status, exc.code, exc.message)
        except TimeoutError:
            logger.warning(
                "读取远程控制请求超时，关闭连接（%s %s）",
                method, self._request_path(),
            )
            self.close_connection = True
            if not getattr(self, "_response_sent", False):
                try:
                    self._send_error(400, "invalid_request", "请求超时")
                except Exception:
                    pass
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("远程控制客户端连接中断")
        except Exception:
            logger.exception("远程控制请求处理异常")
            if not getattr(self, "_response_sent", False):
                self._send_error(500, "internal", "服务器内部错误")

    def _handle_health(self) -> None:
        self._send_json(
            200,
            {
                "status": "ok",
                "version": SERVICE_VERSION,
                "uptimeSeconds": self.server.controller.uptime_seconds(),
            },
        )

    def _handle_status(self) -> None:
        snapshot = self.server.controller.status_snapshot()
        try:
            camera_ready = bool(self.server.camera.ready())
        except Exception:
            logger.exception("读取 cameraReady 状态失败")
            camera_ready = False
        snapshot["cameraReady"] = camera_ready
        self._send_json(200, snapshot)

    # ---- MJPEG 摄像头流 ----
    def _handle_camera_stream(self) -> None:
        camera = self.server.camera
        try:
            capture = camera.acquire()
        except camera_module.CameraBusyError as exc:
            self._send_error(409, "busy", exc.message)
            return
        except camera_module.CameraUnavailableError as exc:
            self._send_error(503, "unavailable", exc.message)
            return
        except Exception:
            logger.exception("启动摄像头采集失败")
            self._send_error(503, "unavailable", "摄像头采集失败")
            return

        client_ip = self.client_address[0] if self.client_address else "-"
        started = time.monotonic()
        frame_count = 0
        logger.info("摄像头流开始（客户端 %s）", client_ip)
        self._response_status = 200
        self._response_sent = True
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type", camera_module.MULTIPART_CONTENT_TYPE
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            # 流连接不适用 handler 整体 10s 超时，仅用写超时检测死连接
            self.connection.settimeout(STREAM_WRITE_TIMEOUT_SEC)
            self._write_multipart_frame(capture.first_frame)
            frame_count = 1
            for frame in capture.frames():
                self._write_multipart_frame(frame)
                frame_count += 1
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError) as exc:
            logger.info(
                "摄像头流中断（客户端 %s，%s）",
                client_ip,
                exc.__class__.__name__,
            )
        except Exception:
            logger.exception("摄像头流传输异常（客户端 %s）", client_ip)
        finally:
            self.close_connection = True
            try:
                camera.release(capture)
            finally:
                elapsed = time.monotonic() - started
                try:
                    dropped = int(getattr(capture, "dropped_frames", 0))
                except Exception:
                    dropped = 0
                logger.info(
                    "摄像头流结束（客户端 %s，持续 %.1fs，帧数 %d，丢帧 %d）",
                    client_ip,
                    elapsed,
                    frame_count,
                    dropped,
                )

    def _write_multipart_frame(self, jpeg: bytes) -> None:
        self.wfile.write(camera_module.format_multipart_frame(jpeg))
        self.wfile.flush()

    def _handle_commands(self) -> None:
        headers = getattr(self, "headers", None)
        content_type = headers.get("Content-Type", "") if headers else ""
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            self._send_error(
                400, "invalid_request", "Content-Type 必须为 application/json"
            )
            return

        length_header = headers.get("Content-Length") if headers else None
        if length_header is None:
            self._send_error(400, "invalid_request", "缺少 Content-Length")
            return
        try:
            length = int(length_header.strip())
        except (TypeError, ValueError):
            self._send_error(400, "invalid_request", "Content-Length 无效")
            return
        if length < 0:
            self._send_error(400, "invalid_request", "Content-Length 无效")
            return
        if length > MAX_BODY_BYTES:
            self._send_error(413, "payload_too_large", "请求体过大")
            return

        raw = self.rfile.read(length) if length else b""
        self._body_consumed = True
        if len(raw) != length:
            self._send_error(400, "invalid_request", "请求体不完整")
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_error(400, "invalid_request", "JSON 解析失败")
            return
        if not isinstance(payload, dict):
            self._send_error(400, "invalid_request", "请求体须为 JSON 对象")
            return

        command = payload.get("command")
        if not isinstance(command, str) or not command.strip():
            self._send_error(400, "invalid_request", "缺少 command")
            return
        if "params" in payload:
            params = payload["params"]
        else:
            params = {}
        if not isinstance(params, dict):
            self._send_error(400, "invalid_request", "params 须为对象")
            return

        message = self.server.controller.dispatch_command(command, params)
        try:
            self._send_json(200, {"success": True, "message": message})
        finally:
            if command == COMMAND_SHUTDOWN:
                # 先写并 flush 200，再启动 2 秒延迟定时器（契约 v1.3）
                self.server.controller.start_shutdown_countdown()


class RemoteService:
    """RemoteHTTPServer 生命周期封装：start / shutdown / server_close / stop。"""

    def __init__(
        self,
        controller: RemoteController,
        *,
        token: str,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        camera=None,
    ):
        token_trimmed = token.strip() if isinstance(token, str) else ""
        if not token_trimmed:
            raise ValueError("远程控制 token 不能为空")
        self._server = RemoteHTTPServer(
            (host, port),
            controller=controller,
            token=token_trimmed,
            max_connections=max_connections,
            camera=camera,
        )
        self._thread: threading.Thread | None = None
        self._shutdown_done = False
        self._closed = False
        self._camera_shutdown_done = False

    @property
    def server(self) -> RemoteHTTPServer:
        return self._server

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def host(self) -> str:
        return str(self._server.server_address[0])

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("远程服务已关闭")
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="xiaoyao-remote-http",
            daemon=True,
        )
        self._thread.start()

    def _shutdown_camera(self) -> None:
        if self._camera_shutdown_done:
            return
        self._camera_shutdown_done = True
        try:
            self._server.camera.shutdown()
        except Exception:
            logger.exception("关闭摄像头采集失败")

    def shutdown(self) -> None:
        """先终止摄像头采集，再停止 serve_forever 并等待 HTTP 线程退出。"""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._shutdown_camera()
        if self._thread is not None:
            self._server.shutdown()
            thread = self._thread
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=2.0)

    def server_close(self) -> None:
        """关闭监听套接字（可重复调用）；兜底确保摄像头采集已终止。"""
        if self._closed:
            return
        self._closed = True
        self._shutdown_camera()
        self._server.server_close()

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


def start_remote_service(
    controller: RemoteController, environ=None
) -> RemoteService | None:
    """读取环境变量并启动远程服务；失败只记录日志并返回 None，不影响主程序。"""
    config = load_remote_config(environ)
    if config is None:
        return None
    controller.configure_remote_shutdown(
        config.allow_remote_shutdown, environ=environ
    )
    camera_manager = camera_module.CameraManager(
        camera_module.load_camera_settings(environ)
    )
    service: RemoteService | None = None
    try:
        service = RemoteService(
            controller,
            token=config.token,
            host=config.host,
            port=config.port,
            camera=camera_manager,
        )
        service.start()
    except OSError as exc:
        logger.error(
            "远程控制服务启动失败（%s:%s 绑定失败或不可用）: %s；机器人主程序继续运行",
            config.host,
            config.port,
            exc,
        )
        if service is not None:
            service.server_close()
        camera_manager.shutdown()
        return None
    except Exception as exc:
        logger.error(
            "远程控制服务启动异常: %s；机器人主程序继续运行", exc
        )
        if service is not None:
            service.server_close()
        camera_manager.shutdown()
        return None
    logger.info(
        "远程控制服务已启动: http://%s:%d%s（明文 HTTP，仅限可信局域网）",
        config.host,
        service.port,
        API_PREFIX,
    )
    logger.info(
        "远程关机命令: %s",
        "已启用"
        if config.allow_remote_shutdown
        else f"未启用（默认关闭，需 {ALLOW_REMOTE_SHUTDOWN_ENV}=1）",
    )
    return service
