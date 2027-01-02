"""companion ↔ 阿里云双向同步桥接（协议 13.11 / 13.14）。

- 默认关闭（``XIAOYAO_MEDICINE_SYNC_ENABLE`` 仅值 ``1`` 启用，且需本地存储
  启用与云配置齐全）。
- 仅用标准库 ``urllib.request``/``ssl``；HTTP 客户端可注入，便于离线单测。
- 同步内容：events 推送/增量拉取（主）、已确认计划只读镜像（可选）。
- 幂等/冲突：按 ``(box_id, msg_id)`` 推送，服务端重复返回 duplicate；
  ``ts`` 最新取胜 + 确定性 tie-breaker（复用 ``medicine_store.decide_lww``），
  冲突写脱敏 ``conflicts`` 表（仅 ID/ts/版本/哈希/胜出方，不含药名/剂量/原文）。
- 游标仅在本地事务提交后推进；失败按 1/2/4/... 封顶指数退避 + 抖动；
  401/403 或接口 404 进入 ``degraded`` 并限频告警；token 永不写日志。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import math
import os
import random
import re
import ssl
import stat
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from .medicine_store import (
    APP_VERSION,
    DEVICE_ID_RE,
    EventInput,
    MedicineStoreError,
    canonical_detail,
    decide_lww,
    format_utc,
    parse_utc,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 环境变量（13.14.2）
# ---------------------------------------------------------------------------
SYNC_ENABLE_ENV = "XIAOYAO_MEDICINE_SYNC_ENABLE"
CLOUD_BASE_URL_ENV = "XIAOYAO_MEDICINE_CLOUD_BASE_URL"
CLOUD_TOKEN_ENV = "XIAOYAO_MEDICINE_CLOUD_TOKEN"
CLOUD_TOKEN_FILE_ENV = "XIAOYAO_MEDICINE_CLOUD_TOKEN_FILE"
CLOUD_ALLOW_INSECURE_ENV = "XIAOYAO_MEDICINE_CLOUD_ALLOW_INSECURE"
SYNC_INTERVAL_ENV = "XIAOYAO_MEDICINE_SYNC_INTERVAL_SEC"
SYNC_BATCH_SIZE_ENV = "XIAOYAO_MEDICINE_SYNC_BATCH_SIZE"
SYNC_TIMEOUT_ENV = "XIAOYAO_MEDICINE_SYNC_TIMEOUT_SEC"
SYNC_BACKOFF_MAX_ENV = "XIAOYAO_MEDICINE_SYNC_BACKOFF_MAX_SEC"

DEFAULT_TOKEN_FILE = "~/.config/xiaoyao/medicine-cloud.token"
DEFAULT_SYNC_INTERVAL_SEC = 300
DEFAULT_SYNC_BATCH_SIZE = 100
DEFAULT_SYNC_TIMEOUT_SEC = 10
DEFAULT_SYNC_BACKOFF_MAX_SEC = 300
MIN_SYNC_INTERVAL_SEC = 30
MAX_SYNC_INTERVAL_SEC = 3600
MIN_SYNC_BATCH_SIZE = 1
MAX_SYNC_BATCH_SIZE = 200
MIN_SYNC_TIMEOUT_SEC = 1
MAX_SYNC_TIMEOUT_SEC = 60
MIN_SYNC_BACKOFF_MAX_SEC = 10
MAX_SYNC_BACKOFF_MAX_SEC = 3600

MAX_SYNC_REQUEST_BYTES = 256 * 1024
PUSH_LEASE_SEC = 120
MAX_PULL_PAGES = 100
AUTH_WARN_THROTTLE_SEC = 60.0
STOP_TIMEOUT_SEC = 5.0
CLIENT_NAME = "xiaoyao-companion"

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SyncConfig:
    enabled: bool = False
    base_url: str = ""
    token: str = field(default="", repr=False)
    allow_insecure: bool = False
    interval_sec: float = float(DEFAULT_SYNC_INTERVAL_SEC)
    batch_size: int = DEFAULT_SYNC_BATCH_SIZE
    timeout_sec: float = float(DEFAULT_SYNC_TIMEOUT_SEC)
    backoff_max_sec: float = float(DEFAULT_SYNC_BACKOFF_MAX_SEC)


def _env_str(env, name: str) -> str:
    raw = env.get(name)
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _parse_int(env, name: str, default: int, min_value: int, max_value: int) -> int:
    text = _env_str(env, name)
    if not text:
        return default
    if not re.fullmatch(r"-?\d+", text):
        logger.warning("%s 配置值无效（非整数），回落默认 %d", name, default)
        return default
    value = int(text)
    if not min_value <= value <= max_value:
        logger.warning(
            "%s 超出范围（%d~%d），回落默认 %d",
            name,
            min_value,
            max_value,
            default,
        )
        return default
    return value


def _load_token_file(path: str) -> str | None:
    expanded = os.path.expanduser(path)
    try:
        if not os.path.isfile(expanded):
            logger.error("云同步 token 文件不存在或不可读，云同步未启用")
            return None
        if os.name != "nt":
            st = os.stat(expanded)
            if stat.S_IMODE(st.st_mode) & 0o077:
                logger.error(
                    "云同步 token 文件权限过宽（要求仅属主可读写），拒绝加载"
                )
                return None
        with open(expanded, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
    except OSError:
        logger.error("云同步 token 文件读取失败，云同步未启用")
        return None
    if not token or _CONTROL_RE.search(token):
        logger.error("云同步 token 文件内容无效，云同步未启用")
        return None
    return token


def _resolve_token(env) -> str | None:
    token = _env_str(env, CLOUD_TOKEN_ENV)
    token_file = _env_str(env, CLOUD_TOKEN_FILE_ENV)
    if token_file:
        if token:
            logger.warning(
                "%s 与 %s 同时配置，已优先使用 %s（环境变量 token 已忽略）",
                CLOUD_TOKEN_ENV,
                CLOUD_TOKEN_FILE_ENV,
                CLOUD_TOKEN_FILE_ENV,
            )
        return _load_token_file(token_file)
    if token:
        if _CONTROL_RE.search(token):
            logger.error("云同步 token 含非法字符，云同步未启用")
            return None
        return token
    default_path = os.path.expanduser(DEFAULT_TOKEN_FILE)
    if os.path.isfile(default_path):
        return _load_token_file(default_path)
    logger.error(
        "未配置云同步 token（%s 或 %s），云同步未启用",
        CLOUD_TOKEN_ENV,
        CLOUD_TOKEN_FILE_ENV,
    )
    return None


def _validate_base_url(
    raw: str, *, allow_insecure: bool
) -> str | None:
    if not raw or _CONTROL_RE.search(raw):
        logger.error("云同步 %s 为空或非法，云同步未启用", CLOUD_BASE_URL_ENV)
        return None
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        logger.error("云同步 %s 解析失败，云同步未启用", CLOUD_BASE_URL_ENV)
        return None
    scheme = (parts.scheme or "").lower()
    if scheme not in ("https", "http"):
        logger.error(
            "云同步 %s 协议不受支持（仅 https），云同步未启用",
            CLOUD_BASE_URL_ENV,
        )
        return None
    if scheme == "http" and not allow_insecure:
        logger.error(
            "云同步 %s 必须使用 https（仅 %s=1 时允许 http 联调），云同步未启用",
            CLOUD_BASE_URL_ENV,
            CLOUD_ALLOW_INSECURE_ENV,
        )
        return None
    if parts.username is not None or parts.password is not None:
        logger.error(
            "云同步 %s 不允许包含 userinfo，云同步未启用",
            CLOUD_BASE_URL_ENV,
        )
        return None
    if parts.query or parts.fragment:
        logger.error(
            "云同步 %s 不允许包含 query/fragment，云同步未启用",
            CLOUD_BASE_URL_ENV,
        )
        return None
    if not parts.hostname or not DEVICE_ID_RE.fullmatch(parts.hostname):
        logger.error("云同步 %s 主机名非法，云同步未启用", CLOUD_BASE_URL_ENV)
        return None
    if parts.port is not None and not (1 <= parts.port <= 65535):
        logger.error("云同步 %s 端口非法，云同步未启用", CLOUD_BASE_URL_ENV)
        return None
    path = parts.path.rstrip("/")
    return f"{scheme}://{parts.netloc}{path}"


def load_sync_config(environ=None) -> SyncConfig:
    """读取云同步配置；未启用/配置缺失/非法时返回 enabled=False 并记脱敏日志。"""
    env = os.environ if environ is None else environ
    raw = env.get(SYNC_ENABLE_ENV)
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return SyncConfig(enabled=False)
    if text != "1":
        logger.warning(
            "%s 配置值无效（仅值为 1 时启用），云同步保持关闭",
            SYNC_ENABLE_ENV,
        )
        return SyncConfig(enabled=False)

    allow_raw = env.get(CLOUD_ALLOW_INSECURE_ENV)
    allow_text = allow_raw.strip() if isinstance(allow_raw, str) else ""
    allow_insecure = False
    if allow_text:
        if allow_text == "1":
            allow_insecure = True
        else:
            logger.warning(
                "%s 配置值无效（仅值为 1 生效），按默认拒绝明文处理",
                CLOUD_ALLOW_INSECURE_ENV,
            )

    base_url = _validate_base_url(
        _env_str(env, CLOUD_BASE_URL_ENV), allow_insecure=allow_insecure
    )
    if base_url is None:
        return SyncConfig(enabled=False)
    if base_url.startswith("http://"):
        logger.warning(
            "云同步允许明文 HTTP 联调（%s=1）：仅限可信网络/本机，上线前必须使用 HTTPS",
            CLOUD_ALLOW_INSECURE_ENV,
        )

    token = _resolve_token(env)
    if token is None:
        return SyncConfig(enabled=False)

    interval = _parse_int(
        env,
        SYNC_INTERVAL_ENV,
        DEFAULT_SYNC_INTERVAL_SEC,
        MIN_SYNC_INTERVAL_SEC,
        MAX_SYNC_INTERVAL_SEC,
    )
    batch = _parse_int(
        env,
        SYNC_BATCH_SIZE_ENV,
        DEFAULT_SYNC_BATCH_SIZE,
        MIN_SYNC_BATCH_SIZE,
        MAX_SYNC_BATCH_SIZE,
    )
    timeout = _parse_int(
        env,
        SYNC_TIMEOUT_ENV,
        DEFAULT_SYNC_TIMEOUT_SEC,
        MIN_SYNC_TIMEOUT_SEC,
        MAX_SYNC_TIMEOUT_SEC,
    )
    backoff_max = _parse_int(
        env,
        SYNC_BACKOFF_MAX_ENV,
        DEFAULT_SYNC_BACKOFF_MAX_SEC,
        MIN_SYNC_BACKOFF_MAX_SEC,
        MAX_SYNC_BACKOFF_MAX_SEC,
    )
    return SyncConfig(
        enabled=True,
        base_url=base_url,
        token=token,
        allow_insecure=allow_insecure,
        interval_sec=float(interval),
        batch_size=batch,
        timeout_sec=float(timeout),
        backoff_max_sec=float(backoff_max),
    )


# ---------------------------------------------------------------------------
# 退避
# ---------------------------------------------------------------------------
def compute_backoff_delay(
    attempt: int,
    max_sec: float,
    rng: random.Random | None = None,
) -> float:
    """指数退避（1/2/4/8/16/32/64...，封顶 max_sec）+ 抖动（80%~120%）。"""
    attempt = max(1, int(attempt))
    base = min(float(max_sec), float(2 ** (attempt - 1)))
    factor = rng.uniform(0.8, 1.2) if rng is not None else 1.0
    return max(0.0, min(float(max_sec), base * factor))


# ---------------------------------------------------------------------------
# 云端 HTTP 客户端（可注入）
# ---------------------------------------------------------------------------
class CloudError(Exception):
    def __init__(
        self,
        code: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        auth: bool = False,
        unsupported: bool = False,
    ):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.auth = auth
        self.unsupported = unsupported


class CloudClient:
    """云同步客户端接口（测试可注入假实现）。"""

    def push_events(self, request: dict) -> dict:  # pragma: no cover - interface
        raise NotImplementedError

    def pull_events(
        self, device_id: str, cursor: str | None, limit: int
    ) -> dict:  # pragma: no cover - interface
        raise NotImplementedError

    def pull_plans(
        self, device_id: str, cursor: str | None, limit: int
    ) -> dict:  # pragma: no cover - interface
        raise NotImplementedError


class HttpCloudClient(CloudClient):
    """标准库 urllib HTTP 客户端；Bearer token 只放在请求头，不写日志。"""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout_sec: float = float(DEFAULT_SYNC_TIMEOUT_SEC),
        *,
        opener: Callable | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout_sec = float(timeout_sec)
        self._opener = opener or self._default_opener
        self._ssl_context = ssl_context
        self._closed = False

    def _default_opener(self, req, timeout, context):
        ctx = context or ssl.create_default_context()
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: dict | None = None,
        body: dict | None = None,
        headers: dict | None = None,
    ) -> dict:
        url = self.base_url + path
        if query:
            filtered = {
                key: value
                for key, value in query.items()
                if value is not None and value != ""
            }
            if filtered:
                url += "?" + urllib.parse.urlencode(filtered)
        req_headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": f"{CLIENT_NAME}/{APP_VERSION}",
        }
        data = None
        if body is not None:
            data = json.dumps(
                body, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            req_headers["Content-Type"] = "application/json; charset=utf-8"
        if headers:
            req_headers.update(headers)
        request = urllib.request.Request(
            url, data=data, headers=req_headers, method=method
        )
        try:
            with self._opener(
                request, self.timeout_sec, self._ssl_context
            ) as response:
                status = getattr(response, "status", None)
                if status is None:
                    status = response.getcode()
                raw = response.read()
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise CloudError("network_error", retryable=True) from None
        if status and int(status) >= 400:
            self._raise_http_error(int(status))
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise CloudError("invalid_response", retryable=True) from None
        if not isinstance(parsed, dict):
            raise CloudError("invalid_response", retryable=True)
        return parsed

    @staticmethod
    def _raise_http_error(status: int) -> None:
        if status in (401, 403):
            raise CloudError(
                "auth_failed", status=status, retryable=True, auth=True
            )
        if status == 404:
            raise CloudError(
                "unsupported", status=status, retryable=True, unsupported=True
            )
        if status == 429 or status >= 500:
            raise CloudError(f"http_{status}", status=status, retryable=True)
        raise CloudError(f"http_{status}", status=status, retryable=False)

    def push_events(self, request: dict) -> dict:
        batch_id = request.get("batchId")
        headers = {}
        if isinstance(batch_id, str) and batch_id:
            headers["Idempotency-Key"] = batch_id
        return self._request(
            "POST",
            "/api/sync/v1/events",
            body=request,
            headers=headers,
        )

    def pull_events(
        self, device_id: str, cursor: str | None, limit: int
    ) -> dict:
        return self._request(
            "GET",
            "/api/sync/v1/events",
            query={"device_id": device_id, "cursor": cursor, "limit": limit},
        )

    def pull_plans(
        self, device_id: str, cursor: str | None, limit: int
    ) -> dict:
        return self._request(
            "GET",
            "/api/sync/v1/plans",
            query={"device_id": device_id, "cursor": cursor, "limit": limit},
        )


# ---------------------------------------------------------------------------
# 同步引擎
# ---------------------------------------------------------------------------
@dataclass
class SyncRoundResult:
    status: str = "idle"
    pushed: int = 0
    accepted: int = 0
    duplicate: int = 0
    conflict: int = 0
    rejected: int = 0
    error_items: int = 0
    pull_pages: int = 0
    pull_events: int = 0
    pull_ingested: int = 0
    pull_duplicates: int = 0
    pull_conflicts: int = 0
    pull_plans: int = 0
    error: str | None = None


class MedicineSyncEngine:
    """companion 本地 ↔ 阿里云同步引擎（后台单线程，默认关闭）。"""

    def __init__(
        self,
        store,
        config: SyncConfig,
        client: CloudClient | None = None,
        *,
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        rng: random.Random | None = None,
    ):
        self.store = store
        self.config = config
        if client is not None:
            self._client: CloudClient | None = client
        elif config.enabled:
            self._client = HttpCloudClient(
                config.base_url, config.token, config.timeout_sec
            )
        else:
            self._client = None
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or (
            lambda: datetime.now(timezone.utc)
        )
        self._rng = rng or random.Random()
        self._lifecycle_lock = threading.Lock()
        self._round_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._stopped = False
        self._state = "disabled" if (not config.enabled or self._client is None) else "idle"
        self._fail_count = 0
        self._next_retry_mono: float | None = None
        self._throttle: dict[str, float] = {}
        self.stats: dict[str, int] = {
            "rounds": 0,
            "push_batches": 0,
            "pull_batches": 0,
            "conflicts": 0,
            "errors": 0,
        }

    # ---- 生命周期 ----
    @property
    def status(self) -> str:
        return self._state

    @property
    def started(self) -> bool:
        with self._lifecycle_lock:
            return self._started

    def start(self) -> bool:
        if not self.config.enabled or self._client is None:
            self._state = "disabled"
            return False
        with self._lifecycle_lock:
            if self._stopped:
                return False
            if self._started:
                return True
            self._started = True
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="xiaoyao-medicine-sync",
            daemon=True,
        )
        self._thread.start()
        return True

    def notify(self) -> None:
        """事件驱动唤醒（异步、非阻塞、线程安全）。"""
        if not self._stop.is_set():
            self._wake.set()

    def stop(self, timeout: float = STOP_TIMEOUT_SEC) -> None:
        with self._lifecycle_lock:
            if self._stopped:
                return
            self._stopped = True
            self._started = False
            thread = self._thread
        self._stop.set()
        self._wake.set()
        self._state = "stopped"
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=max(0.0, float(timeout)))
            if thread.is_alive():
                logger.warning(
                    "云同步线程未在 %.1f 秒内退出，已分离（daemon）",
                    timeout,
                )

    def _now_dt(self) -> datetime:
        return self._wall_clock()

    def _now_str(self) -> str:
        return format_utc(self._now_dt())

    @staticmethod
    def _retry_at(now_dt: datetime, delay: float) -> datetime:
        """重试时间向上取整到秒，避免亚秒退避被 ISO 秒精度截断为立即重试。"""
        seconds = max(1.0, float(math.ceil(delay)))
        return now_dt + timedelta(seconds=seconds)

    def _log_throttled(self, key: str, level: int, msg: str, *args) -> None:
        now = self._clock()
        last = self._throttle.get(key)
        if last is not None and now - last < AUTH_WARN_THROTTLE_SEC:
            return
        self._throttle[key] = now
        logger.log(level, msg, *args)

    # ---- 后台循环 ----
    def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_once()
            except Exception:
                logger.exception("云同步后台循环异常（将退避重试）")
                self._fail_count += 1
                delay = compute_backoff_delay(
                    self._fail_count, self.config.backoff_max_sec, self._rng
                )
                self._next_retry_mono = self._clock() + delay
                self._state = "backoff"
            wait = self._wait_timeout()
            if wait > 0:
                self._wake.wait(wait)
            else:
                # 到期立即下一轮；短让出让出 CPU 并响应停止
                self._wake.wait(0.01)
            self._wake.clear()

    def _wait_timeout(self) -> float:
        interval = (
            self.config.interval_sec
            if self.config.interval_sec > 0
            else float(DEFAULT_SYNC_INTERVAL_SEC)
        )
        if self._state in ("backoff", "degraded") and self._next_retry_mono is not None:
            remaining = self._next_retry_mono - self._clock()
            if remaining <= 0:
                return 0.0
            return min(interval, remaining)
        return max(0.01, interval)

    # ---- 单轮同步 ----
    def sync_once(self) -> SyncRoundResult:
        with self._round_lock:
            result = SyncRoundResult()
            if not self.config.enabled or self._client is None:
                self._state = "disabled"
                result.status = "disabled"
                return result
            if self._stop.is_set():
                self._state = "stopped"
                result.status = "stopped"
                return result
            now_dt = self._now_dt()
            now_mono = self._clock()
            self._state = "syncing"
            self.stats["rounds"] += 1
            try:
                self.store.recover_stale_syncing(
                    now=now_dt, lease_sec=PUSH_LEASE_SEC
                )
            except MedicineStoreError:
                self._enter_store_degraded(result)
                return result
            try:
                pairs = self.store.list_box_device_pairs()
            except MedicineStoreError:
                self._enter_store_degraded(result)
                return result
            try:
                for box_id, device_id in pairs:
                    self._push_for_box(box_id, device_id, now_dt, result)
            except CloudError as exc:
                self._handle_round_error(exc, now_dt, now_mono, result)
                return result
            except MedicineStoreError:
                self._enter_store_degraded(result)
                return result
            try:
                for box_id, device_id in pairs:
                    self._pull_for_box(box_id, device_id, now_dt, result)
                    self._pull_plans_for_box(box_id, device_id, now_dt, result)
            except CloudError as exc:
                self._handle_round_error(exc, now_dt, now_mono, result)
                return result
            except MedicineStoreError:
                self._enter_store_degraded(result)
                return result

            self._fail_count = 0
            self._next_retry_mono = None
            self._state = "idle"
            result.status = "idle"
            try:
                self.store.update_sync_state(
                    "cloud",
                    "events_push",
                    last_sync_at=format_utc(now_dt),
                    fail_count=0,
                    next_retry_at=None,
                    pending_count=self.store.count_pending_events(),
                )
            except MedicineStoreError:
                logger.debug("更新云同步状态失败", exc_info=True)
            return result

    def _enter_store_degraded(self, result: SyncRoundResult) -> None:
        self._state = "degraded"
        result.status = "degraded"
        result.error = "store_error"
        self.stats["errors"] += 1
        self._log_throttled(
            "store_error",
            logging.WARNING,
            "云同步因本地存储不可用降级，待同步事件保留本地",
        )

    def _handle_round_error(
        self,
        exc: CloudError,
        now_dt: datetime,
        now_mono: float,
        result: SyncRoundResult,
    ) -> None:
        self._fail_count += 1
        delay = compute_backoff_delay(
            self._fail_count, self.config.backoff_max_sec, self._rng
        )
        next_dt = self._retry_at(now_dt, delay)
        self._next_retry_mono = now_mono + delay
        degraded = exc.auth or exc.unsupported
        self._state = "degraded" if degraded else "backoff"
        result.status = self._state
        result.error = exc.code
        self.stats["errors"] += 1
        try:
            self.store.update_sync_state(
                "cloud",
                "events_push",
                fail_count=self._fail_count,
                next_retry_at=format_utc(next_dt),
                last_error=exc.code[:64],
                pending_count=self.store.count_pending_events(),
            )
        except MedicineStoreError:
            logger.debug("更新云同步失败状态异常", exc_info=True)
        if exc.auth:
            self._log_throttled(
                "auth_failed",
                logging.WARNING,
                "云同步鉴权失败（code=%s），进入降级并按退避重试（限频告警）",
                exc.code,
            )
        elif exc.unsupported:
            self._log_throttled(
                "unsupported",
                logging.WARNING,
                "云端同步接口不可用/未部署（code=%s），本地存储/补传继续，进入降级",
                exc.code,
            )
        else:
            logger.warning(
                "云同步失败（code=%s，failCount=%d），将按退避重试",
                exc.code,
                self._fail_count,
            )

    # ---- 推送 ----
    @staticmethod
    def _batch_id(device_id: str, rows: list[dict]) -> str:
        raw = device_id + ":" + ",".join(str(row["id"]) for row in rows)
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
        return f"cmp-batch-{digest}"

    @staticmethod
    def _event_to_push(row: dict) -> dict:
        payload: dict[str, Any] = {
            "msgId": row["msg_id"],
            "type": row["type"],
            "ts": row["ts"],
            "tsSource": row["ts_source"],
            "detail": row["detail_json"],
            "contentHash": row["content_hash"],
            "version": row["version"],
        }
        if row.get("event_id"):
            payload["eventId"] = row["event_id"]
        if row.get("compartment") is not None:
            payload["compartment"] = row["compartment"]
        if row.get("medicine") is not None:
            payload["medicine"] = row["medicine"]
        if row.get("seq") is not None:
            payload["seq"] = row["seq"]
        return payload

    def _build_push_request(
        self,
        box_id: str,
        device_id: str,
        batch_id: str,
        rows: list[dict],
    ) -> dict:
        return {
            "batchId": batch_id,
            "deviceId": device_id,
            "boxId": box_id,
            "client": {"name": CLIENT_NAME, "version": APP_VERSION},
            "events": [self._event_to_push(row) for row in rows],
        }

    def _push_for_box(
        self,
        box_id: str,
        device_id: str,
        now_dt: datetime,
        result: SyncRoundResult,
    ) -> None:
        pending = self.store.list_pending_events(
            device_id=device_id,
            box_id=box_id,
            now=now_dt,
            limit=self.config.batch_size,
        )
        if not pending:
            return
        selected: list[dict] = []
        for row in pending:
            candidate = selected + [row]
            batch_id = self._batch_id(device_id, candidate)
            request = self._build_push_request(
                box_id, device_id, batch_id, candidate
            )
            size = len(
                json.dumps(
                    request, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            )
            if selected and size > MAX_SYNC_REQUEST_BYTES:
                break
            selected = candidate
        batch_id = self._batch_id(device_id, selected)
        claimed = self.store.claim_events_syncing(
            [row["id"] for row in selected], now=now_dt
        )
        if not claimed:
            return
        request = self._build_push_request(box_id, device_id, batch_id, claimed)
        try:
            response = self._client.push_events(request)
        except CloudError as exc:
            for row in claimed:
                if exc.retryable:
                    attempts = int(row.get("sync_attempts") or 0) + 1
                    delay = compute_backoff_delay(
                        attempts, self.config.backoff_max_sec, self._rng
                    )
                    self.store.mark_event_retry(
                        box_id,
                        row["msg_id"],
                        exc.code,
                        next_retry_at=self._retry_at(now_dt, delay),
                        now=now_dt,
                    )
                else:
                    self.store.mark_event_error(
                        box_id, row["msg_id"], exc.code, now=now_dt
                    )
            raise
        self.stats["push_batches"] += 1
        result.pushed += len(claimed)
        self._apply_push_response(
            box_id, claimed, response, now_dt, result
        )
        self.store.update_sync_state(
            "cloud",
            "events_push",
            last_push_at=format_utc(now_dt),
            last_sync_at=format_utc(now_dt),
            last_error=None,
            pending_count=self.store.count_pending_events(device_id),
        )

    def _apply_push_response(
        self,
        box_id: str,
        claimed: list[dict],
        response: Any,
        now_dt: datetime,
        result: SyncRoundResult,
    ) -> None:
        if not isinstance(response, dict):
            raise CloudError("invalid_response", retryable=True)
        results = response.get("results")
        if not isinstance(results, list):
            results = []
        by_msg: dict[str, dict] = {}
        for entry in results:
            if isinstance(entry, dict) and isinstance(entry.get("msgId"), str):
                by_msg.setdefault(entry["msgId"], entry)
        for row in claimed:
            msg_id = row["msg_id"]
            entry = by_msg.get(msg_id)
            attempts = int(row.get("sync_attempts") or 0) + 1
            if entry is None:
                result.error_items += 1
                delay = compute_backoff_delay(
                    attempts, self.config.backoff_max_sec, self._rng
                )
                self.store.mark_event_retry(
                    box_id,
                    msg_id,
                    "missing_result",
                    next_retry_at=self._retry_at(now_dt, delay),
                    now=now_dt,
                )
                continue
            status = entry.get("status")
            remote_id = entry.get("remoteId")
            remote_id_str = str(remote_id) if remote_id is not None else None
            remote_received = entry.get("remoteReceivedAt")
            remote_received_str = (
                remote_received if isinstance(remote_received, str) else None
            )
            if status in ("accepted", "duplicate"):
                self.store.mark_event_synced(
                    box_id,
                    msg_id,
                    remote_id=remote_id_str,
                    remote_received_at=remote_received_str,
                    now=now_dt,
                )
                if status == "accepted":
                    result.accepted += 1
                else:
                    result.duplicate += 1
            elif status == "conflict":
                self._apply_push_conflict(
                    box_id,
                    row,
                    entry,
                    remote_id_str,
                    remote_received_str,
                    now_dt,
                    result,
                )
            elif status == "rejected":
                reason = entry.get("reason")
                code = (
                    reason
                    if isinstance(reason, str)
                    and reason
                    and not _CONTROL_RE.search(reason)
                    else "rejected"
                )
                self.store.mark_event_error(
                    box_id, msg_id, code[:64], now=now_dt
                )
                result.rejected += 1
            else:
                result.error_items += 1
                delay = compute_backoff_delay(
                    attempts, self.config.backoff_max_sec, self._rng
                )
                self.store.mark_event_retry(
                    box_id,
                    msg_id,
                    "server_error",
                    next_retry_at=self._retry_at(now_dt, delay),
                    now=now_dt,
                )

    def _apply_push_conflict(
        self,
        box_id: str,
        row: dict,
        entry: dict,
        remote_id: str | None,
        remote_received: str | None,
        now_dt: datetime,
        result: SyncRoundResult,
    ) -> None:
        server_ts = entry.get("serverTs")
        if not isinstance(server_ts, str):
            server_ts = row["ts"]
        server_version = entry.get("serverVersion")
        if not isinstance(server_version, int) or isinstance(
            server_version, bool
        ):
            server_version = 1
        server_seq = entry.get("serverSeq")
        if not isinstance(server_seq, int) or isinstance(server_seq, bool):
            server_seq = None
        server_hash = entry.get("serverHash")
        if not isinstance(server_hash, str):
            server_hash = ""
        remote_view = {
            "ts": server_ts,
            "version": server_version,
            "seq": server_seq,
            "source": "cloud_sync",
            "content_hash": server_hash,
        }
        winner, tie_break = decide_lww(row, remote_view)
        if winner == "equal":
            # 元数据不足以区分时采用服务端接口视角（server→remote）
            api_winner = entry.get("winner")
            if api_winner == "client":
                winner = "local"
            else:
                winner = "remote"
        winner_label = "local" if winner == "local" else "remote"
        self.store.record_conflict(
            box_id=box_id,
            device_id=row.get("device_id"),
            entity="event",
            business_key=row.get("event_id") or row["msg_id"],
            local_ts=row["ts"],
            remote_ts=server_ts,
            local_version=row.get("version"),
            remote_version=server_version,
            local_seq=row.get("seq"),
            remote_seq=server_seq,
            local_hash=row.get("content_hash"),
            remote_hash=server_hash,
            winner=winner_label,
            tie_break=tie_break,
            now=now_dt,
        )
        self.stats["conflicts"] += 1
        result.conflict += 1
        if winner == "local":
            # 本地胜出：保持本地内容并留在 pending，待下轮以胜出内容重推
            self.store.mark_event_error(
                box_id,
                row["msg_id"],
                "conflict_local_wins",
                sync_state="pending",
                now=now_dt,
            )
        else:
            # 远端胜出：冲突响应仅含元数据，标记 synced（完整内容可在后续拉取对齐）
            self.store.mark_event_synced(
                box_id,
                row["msg_id"],
                remote_id=remote_id,
                remote_received_at=remote_received,
                now=now_dt,
            )

    # ---- 拉取 ----
    def _pull_for_box(
        self,
        box_id: str,
        device_id: str,
        now_dt: datetime,
        result: SyncRoundResult,
    ) -> None:
        state = self.store.get_sync_state("cloud", "events_pull")
        cursor = state["cursor"] if state else None
        pages = 0
        while pages < MAX_PULL_PAGES:
            response = self._client.pull_events(
                device_id, cursor, self.config.batch_size
            )
            if not isinstance(response, dict):
                raise CloudError("invalid_response", retryable=True)
            events = response.get("events")
            if events is None:
                events = []
            if not isinstance(events, list):
                raise CloudError("invalid_response", retryable=True)
            pages += 1
            result.pull_pages += 1
            self.stats["pull_batches"] += 1
            for remote in events:
                event_input = self._remote_event_to_input(
                    device_id, box_id, remote, now_dt
                )
                outcome = self.store.ingest_event(event_input)
                result.pull_events += 1
                if outcome.status == "accepted":
                    result.pull_ingested += 1
                elif outcome.status == "duplicate":
                    result.pull_duplicates += 1
                elif outcome.status == "conflict":
                    result.pull_conflicts += 1
            next_cursor = response.get("nextCursor")
            if next_cursor is None:
                next_cursor = response.get("next_cursor")
            has_more = bool(
                response.get("hasMore", response.get("has_more", False))
            )
            new_cursor = next_cursor if isinstance(next_cursor, str) else cursor
            self.store.update_sync_state(
                "cloud",
                "events_pull",
                cursor=new_cursor,
                last_pull_at=format_utc(now_dt),
                last_sync_at=format_utc(now_dt),
                last_error=None,
                fail_count=0,
                next_retry_at=None,
            )
            if not has_more:
                break
            if not isinstance(next_cursor, str) or next_cursor == cursor:
                break
            cursor = new_cursor
            if not events:
                break

    def _remote_event_to_input(
        self,
        device_id: str,
        box_id: str,
        remote: Any,
        now_dt: datetime,
    ) -> EventInput:
        if not isinstance(remote, dict):
            raise CloudError("invalid_response", retryable=True)
        remote_id = remote.get("remoteId")
        if remote_id is None:
            remote_id = remote.get("id")
        msg_id = remote.get("msgId")
        msg_id_synth = 0
        if not isinstance(msg_id, str) or not msg_id:
            if remote_id is None:
                raise CloudError("invalid_response", retryable=True)
            msg_id = f"cloud:{device_id}:{remote_id}"
            msg_id_synth = 1
        event_ts = remote.get("ts")
        if parse_utc(event_ts) is None:
            raise CloudError("invalid_response", retryable=True)
        event_id = remote.get("eventId")
        if not isinstance(event_id, str) or not event_id:
            event_id = None
        ts_source = remote.get("tsSource")
        if ts_source not in ("synced", "unsynced"):
            ts_source = "unsynced"
        compartment = remote.get("compartment")
        if not isinstance(compartment, int) or isinstance(compartment, bool):
            compartment = None
        seq = remote.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool):
            seq = None
        version = remote.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            version = 1
        event_type = remote.get("type")
        if not isinstance(event_type, str) or not event_type:
            event_type = "other"
        raw_event = remote.get("rawEvent")
        if not isinstance(raw_event, str):
            raw_event = event_type
        medicine = remote.get("medicine")
        if not isinstance(medicine, str):
            medicine = None
        reminder_id = remote.get("reminderId")
        if not isinstance(reminder_id, str):
            reminder_id = None
        schedule_id = remote.get("scheduleId")
        if not isinstance(schedule_id, str):
            schedule_id = None
        received_at = remote.get("receivedAt")
        if not isinstance(received_at, str):
            received_at = remote.get("updatedAt")
        if not isinstance(received_at, str):
            received_at = None
        return EventInput(
            box_id=box_id,
            msg_id=msg_id,
            msg_id_synth=msg_id_synth,
            event_id=event_id,
            type=event_type,
            raw_channel="cloud",
            raw_event=raw_event,
            ts=event_ts,
            ts_source=ts_source,
            compartment=compartment,
            medicine=medicine,
            detail=canonical_detail(remote.get("detail")),
            reminder_id=reminder_id,
            schedule_id=schedule_id,
            seq=seq,
            source="cloud_sync",
            version=version,
            device_id=device_id,
            remote_id=str(remote_id) if remote_id is not None else None,
            remote_received_at=received_at,
            synced_at=format_utc(now_dt),
            sync_state="synced",
        )

    # ---- 计划只读镜像（云 → 本地，保留人工确认闸门） ----
    def _pull_plans_for_box(
        self,
        box_id: str,
        device_id: str,
        now_dt: datetime,
        result: SyncRoundResult,
    ) -> None:
        state = self.store.get_sync_state("cloud", "plans_pull")
        cursor = state["cursor"] if state else None
        pages = 0
        while pages < MAX_PULL_PAGES:
            try:
                response = self._client.pull_plans(
                    device_id, cursor, self.config.batch_size
                )
            except CloudError as exc:
                if exc.unsupported:
                    self._log_throttled(
                        "plans_unsupported",
                        logging.INFO,
                        "云端未提供计划同步接口，跳过计划镜像（不影响事件同步）",
                    )
                    return
                raise
            if not isinstance(response, dict):
                raise CloudError("invalid_response", retryable=True)
            plans = response.get("plans")
            if plans is None:
                plans = []
            if not isinstance(plans, list):
                raise CloudError("invalid_response", retryable=True)
            pages += 1
            for item in plans:
                if not isinstance(item, dict):
                    continue
                status = item.get("status", "confirmed")
                if status != "confirmed":
                    # 保留人工确认闸门：pending 草稿不生效、不进入 plans
                    continue
                schedules = self._normalize_plan_item(item)
                if schedules is None:
                    continue
                updated_ts = item.get("updatedAt") or item.get("updated_at")
                if not isinstance(updated_ts, str) or parse_utc(updated_ts) is None:
                    updated_ts = (
                        item.get("confirmed_at")
                        if isinstance(item.get("confirmed_at"), str)
                        else None
                    )
                if not isinstance(updated_ts, str) or parse_utc(updated_ts) is None:
                    updated_ts = format_utc(now_dt)
                plan_version = item.get("planVersion")
                if plan_version is None:
                    plan_version = item.get("plan_version")
                if (
                    not isinstance(plan_version, int)
                    or isinstance(plan_version, bool)
                    or plan_version < 0
                ):
                    plan_version = 0
                timezone = item.get("timezone")
                if not isinstance(timezone, str) or not timezone:
                    timezone = "Asia/Shanghai"
                remote_id = item.get("draft_id")
                if remote_id is None:
                    remote_id = item.get("id")
                payload = {"timezone": timezone, "schedules": schedules}
                self.store.upsert_plan(
                    box_id,
                    plan_version=plan_version,
                    payload=payload,
                    updated_ts=updated_ts,
                    timezone=timezone,
                    source="cloud_confirmed",
                    base_version=item.get("baseVersion")
                    if isinstance(item.get("baseVersion"), int)
                    else None,
                    confirmed_by=item.get("confirmed_by"),
                    confirmed_at=item.get("confirmed_at")
                    if isinstance(item.get("confirmed_at"), str)
                    else None,
                    device_id=device_id,
                    remote_id=str(remote_id) if remote_id is not None else None,
                    now=now_dt,
                )
                result.pull_plans += 1
            next_cursor = response.get("nextCursor")
            if next_cursor is None:
                next_cursor = response.get("next_cursor")
            has_more = bool(
                response.get("hasMore", response.get("has_more", False))
            )
            new_cursor = next_cursor if isinstance(next_cursor, str) else cursor
            self.store.update_sync_state(
                "cloud",
                "plans_pull",
                cursor=new_cursor,
                last_pull_at=format_utc(now_dt),
                last_sync_at=format_utc(now_dt),
                last_error=None,
                fail_count=0,
                next_retry_at=None,
            )
            if not has_more:
                break
            if not isinstance(next_cursor, str) or next_cursor == cursor:
                break
            cursor = new_cursor
            if not plans:
                break

    @staticmethod
    def _normalize_plan_item(item: dict) -> list[dict] | None:
        draft_id = item.get("draft_id", item.get("id", 0))
        schedules = item.get("schedules")
        if isinstance(schedules, list):
            out: list[dict] = []
            for index, entry in enumerate(schedules):
                if not isinstance(entry, dict):
                    continue
                schedule_id = entry.get("scheduleId") or entry.get(
                    "schedule_id"
                )
                if not isinstance(schedule_id, str) or not schedule_id:
                    schedule_id = f"s-{draft_id}"
                    if len(schedules) > 1:
                        schedule_id = f"s-{draft_id}-{index + 1}"
                out.append(
                    {
                        "scheduleId": schedule_id,
                        "slot": entry.get("slot", entry.get("compartment")),
                        "time": entry.get("time"),
                        "daysOfWeek": entry.get("daysOfWeek")
                        or [1, 2, 3, 4, 5, 6, 7],
                        "medName": entry.get("medName")
                        or entry.get("name")
                        or item.get("name")
                        or item.get("drug_name"),
                        "doseText": entry.get("doseText")
                        or entry.get("dosage")
                        or item.get("dose")
                        or item.get("dosage"),
                        "instructions": entry.get("instructions")
                        or item.get("method")
                        or item.get("instructions"),
                        "enabled": bool(entry.get("enabled", True)),
                    }
                )
            return out or None
        times = item.get("times")
        if isinstance(times, str):
            try:
                times = json.loads(times)
            except ValueError:
                times = None
        if isinstance(times, list) and times:
            out = []
            for index, time_value in enumerate(times):
                if not isinstance(time_value, str):
                    continue
                schedule_id = f"s-{draft_id}"
                if len(times) > 1:
                    schedule_id = f"s-{draft_id}-{index + 1}"
                out.append(
                    {
                        "scheduleId": schedule_id,
                        "slot": item.get("slot", item.get("compartment")),
                        "time": time_value,
                        "daysOfWeek": [1, 2, 3, 4, 5, 6, 7],
                        "medName": item.get("name") or item.get("drug_name"),
                        "doseText": item.get("dose") or item.get("dosage"),
                        "instructions": item.get("method")
                        or item.get("instructions"),
                        "enabled": True,
                    }
                )
            return out or None
        return None
