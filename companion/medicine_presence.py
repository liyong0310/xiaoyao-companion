"""Q-25 药盒在场检测：BLE 滚动认证标识校验 + 可插拔扫描器（默认关闭）。

依据药盒仓库设计 v0.3 r3 §1.9 / Q-25 与 ``docs/protocol-medicine.md``
§13.16（Q-25 演进节）：

- 广播仅含最小载荷（不含药名/剂量/健康数据）；基于 Q-11 配对共享密钥
  按密钥纪元派生滚动认证标识，绑定 ``boxId`` 与时间片计数器，防伪造/
  重放/地址追踪（禁止仅凭明文静态 ``boxId`` 触发静默）。
- 帧格式（Manufacturer Specific Data，company ID 默认 0xFFFF 占位）::

      offset  size  field
      0       1     version (高 4 位) | flags (低 4 位，保留 0)
      1       1     keyEpoch (0..255)
      2       4     counter (uint32 小端；时间片序号 = floor(unix秒 / rotate_sec))
      6       8     tag (HMAC-SHA256 截断前 8 字节)

  - ``k_epoch = HMAC-SHA256(master_key, "xiaoyao-q25-key-v1|" || boxId || "|" || keyEpoch)``
  - ``tag = HMAC-SHA256(k_epoch, "xiaoyao-q25-auth-v1|" || boxId || "|" || keyEpoch || counter_le32)[:8]``
- 校验：白名单 + 时间片窗口（``replay_window_slices``/``clock_skew_slices``）+
  每盒计数器单调不回退（同时间片重复广播可接受以采样 RSSI）。
- 状态机：``COMPANION_TAKEOVER``（启动初始态/安全默认）与 ``BOX_PRESENT``；
  RSSI 近/远阈值 + 滞回 + 连续样本防抖；连续 T 秒无有效认证广播自动接管；
  BLE 不可用/扫描异常 fail-safe 强制接管（不静默锁死 ``BOX_PRESENT``）。
- 扫描器可插拔：默认 ``BlueZScanner`` 调用系统 ``bluetoothctl``（只读方式，
  不新增第三方依赖）；无蓝牙/BlueZ 不可用时抛 ``ScannerUnavailable``，
  由 ``PresenceMonitor`` 降级并定期重试。离线测试注入假扫描器。
- 日志脱敏：不打印密钥、标签、原始帧、蓝牙 MAC 或药名/剂量。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from typing import Callable, Protocol

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 环境变量（默认关闭；非法值告警并回落默认/保持关闭）
# ---------------------------------------------------------------------------
Q25_ENABLE_ENV = "XIAOYAO_MEDICINE_Q25_ENABLE"
Q25_PAIRING_KEYS_ENV = "XIAOYAO_MEDICINE_Q25_PAIRING_KEYS"
Q25_RSSI_NEAR_ENV = "XIAOYAO_MEDICINE_Q25_RSSI_NEAR_DBM"
Q25_RSSI_FAR_ENV = "XIAOYAO_MEDICINE_Q25_RSSI_FAR_DBM"
Q25_DEBOUNCE_ENV = "XIAOYAO_MEDICINE_Q25_DEBOUNCE_SAMPLES"
Q25_ABSENCE_TIMEOUT_ENV = "XIAOYAO_MEDICINE_Q25_ABSENCE_TIMEOUT_SEC"
Q25_ROTATE_ENV = "XIAOYAO_MEDICINE_Q25_ROTATE_SEC"
Q25_REPLAY_WINDOW_ENV = "XIAOYAO_MEDICINE_Q25_REPLAY_WINDOW_SLICES"
Q25_CLOCK_SKEW_ENV = "XIAOYAO_MEDICINE_Q25_CLOCK_SKEW_SLICES"
Q25_DUE_WINDOW_ENV = "XIAOYAO_MEDICINE_Q25_DUE_WINDOW_SEC"

# 默认值（与 §13.16 文档一致）
DEFAULT_RSSI_NEAR_DBM = -60
DEFAULT_RSSI_FAR_DBM = -75
DEFAULT_DEBOUNCE_SAMPLES = 3
DEFAULT_ABSENCE_TIMEOUT_SEC = 15
DEFAULT_ROTATE_SEC = 5
DEFAULT_REPLAY_WINDOW_SLICES = 1
DEFAULT_CLOCK_SKEW_SLICES = 1
DEFAULT_DUE_WINDOW_SEC = 120

MIN_RSSI_DBM = -127
MAX_RSSI_DBM = 20
MIN_DEBOUNCE_SAMPLES = 1
MAX_DEBOUNCE_SAMPLES = 30
MIN_ABSENCE_TIMEOUT_SEC = 2
MAX_ABSENCE_TIMEOUT_SEC = 300
MIN_ROTATE_SEC = 1
MAX_ROTATE_SEC = 60
MAX_WINDOW_SLICES = 10
MIN_DUE_WINDOW_SEC = 0
MAX_DUE_WINDOW_SEC = 3600

# 帧常量
MANUFACTURER_COMPANY_ID = 0xFFFF  # 原型占位；联调按药盒固件约定，可配置
AUTH_FRAME_VERSION = 1
AUTH_FRAME_LEN = 14
TAG_LEN = 8
KDF_LABEL = b"xiaoyao-q25-key-v1|"
AUTH_LABEL = b"xiaoyao-q25-auth-v1|"

# 状态
STATE_BOX_PRESENT = "BOX_PRESENT"
STATE_COMPANION_TAKEOVER = "COMPANION_TAKEOVER"

# 扫描器重试/日志限频
SCANNER_RETRY_INTERVAL_SEC = 30.0
SCANNER_SCAN_SEC = 1.0
LOG_THROTTLE_SEC = 60.0

BOX_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_HEX_KEY_RE = re.compile(r"^[0-9A-Fa-f]{64}$")


class ScannerUnavailable(Exception):
    """BLE 扫描器不可用（无蓝牙适配器/BlueZ 工具缺失/扫描进程异常）。"""


@dataclass(frozen=True)
class Q25Config:
    """Q-25 配置（配对密钥不出现在 repr/日志中）。"""

    enabled: bool = False
    pairing_keys: tuple[tuple[str, bytes], ...] = field(
        default=(), repr=False
    )
    rssi_near_dbm: int = DEFAULT_RSSI_NEAR_DBM
    rssi_far_dbm: int = DEFAULT_RSSI_FAR_DBM
    debounce_samples: int = DEFAULT_DEBOUNCE_SAMPLES
    absence_timeout_sec: float = float(DEFAULT_ABSENCE_TIMEOUT_SEC)
    rotate_sec: int = DEFAULT_ROTATE_SEC
    replay_window_slices: int = DEFAULT_REPLAY_WINDOW_SLICES
    clock_skew_slices: int = DEFAULT_CLOCK_SKEW_SLICES
    due_window_sec: int = DEFAULT_DUE_WINDOW_SEC
    scan_sec: float = SCANNER_SCAN_SEC
    manufacturer_id: int = MANUFACTURER_COMPANY_ID


def _env_str(env, name: str) -> str:
    raw = env.get(name)
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _parse_int_flag(
    env, name: str, default: int, min_value: int, max_value: int
) -> int:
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


def parse_pairing_keys(raw: str) -> tuple[tuple[str, bytes], ...]:
    """解析 ``boxId:64位十六进制主密钥`` 逗号列表；非法项告警并跳过（不打印密钥）。"""
    if not isinstance(raw, str) or not raw.strip():
        return ()
    seen: set[str] = set()
    pairs: list[tuple[str, bytes]] = []
    for part in re.split(r"[,;]", raw):
        token = part.strip()
        if not token:
            continue
        if ":" not in token:
            logger.warning("忽略格式非法的 Q-25 配对密钥项（缺少分隔符）")
            continue
        box_id, _, key_hex = token.partition(":")
        box_id = box_id.strip()
        key_hex = key_hex.strip()
        if not BOX_ID_RE.fullmatch(box_id):
            logger.warning("忽略非法 boxId 的 Q-25 配对密钥项")
            continue
        if not _HEX_KEY_RE.fullmatch(key_hex):
            logger.warning(
                "忽略密钥非法的 Q-25 配对密钥项（boxId=%s，须为 64 位十六进制）",
                box_id,
            )
            continue
        if box_id in seen:
            logger.warning("忽略重复的 Q-25 配对密钥项（boxId=%s）", box_id)
            continue
        seen.add(box_id)
        pairs.append((box_id, bytes.fromhex(key_hex)))
    return tuple(pairs)


def load_q25_config(environ=None) -> Q25Config | None:
    """读取 Q-25 配置；默认关闭（未设/空）返回 None 且无日志副作用。"""
    env = os.environ if environ is None else environ
    enable_text = _env_str(env, Q25_ENABLE_ENV)
    if not enable_text:
        return None
    if enable_text != "1":
        logger.warning(
            "%s 配置值无效（仅值为 1 时启用），Q-25 分身模式未启用",
            Q25_ENABLE_ENV,
        )
        return None

    pairing_keys = parse_pairing_keys(_env_str(env, Q25_PAIRING_KEYS_ENV))
    if not pairing_keys:
        logger.error(
            "Q-25 已启用但未配置合法 %s（boxId:64位十六进制密钥列表），"
            "Q-25 未启用（回退 v1.0 基线）",
            Q25_PAIRING_KEYS_ENV,
        )
        return None

    near = _parse_int_flag(
        env,
        Q25_RSSI_NEAR_ENV,
        DEFAULT_RSSI_NEAR_DBM,
        MIN_RSSI_DBM,
        MAX_RSSI_DBM,
    )
    far = _parse_int_flag(
        env,
        Q25_RSSI_FAR_ENV,
        DEFAULT_RSSI_FAR_DBM,
        MIN_RSSI_DBM,
        MAX_RSSI_DBM,
    )
    if near <= far:
        logger.warning(
            "%s/%s 组合无效（近阈值须大于远阈值），回落默认 %d/%d",
            Q25_RSSI_NEAR_ENV,
            Q25_RSSI_FAR_ENV,
            DEFAULT_RSSI_NEAR_DBM,
            DEFAULT_RSSI_FAR_DBM,
        )
        near = DEFAULT_RSSI_NEAR_DBM
        far = DEFAULT_RSSI_FAR_DBM

    debounce = _parse_int_flag(
        env,
        Q25_DEBOUNCE_ENV,
        DEFAULT_DEBOUNCE_SAMPLES,
        MIN_DEBOUNCE_SAMPLES,
        MAX_DEBOUNCE_SAMPLES,
    )
    absence = _parse_int_flag(
        env,
        Q25_ABSENCE_TIMEOUT_ENV,
        DEFAULT_ABSENCE_TIMEOUT_SEC,
        MIN_ABSENCE_TIMEOUT_SEC,
        MAX_ABSENCE_TIMEOUT_SEC,
    )
    rotate = _parse_int_flag(
        env,
        Q25_ROTATE_ENV,
        DEFAULT_ROTATE_SEC,
        MIN_ROTATE_SEC,
        MAX_ROTATE_SEC,
    )
    replay = _parse_int_flag(
        env,
        Q25_REPLAY_WINDOW_ENV,
        DEFAULT_REPLAY_WINDOW_SLICES,
        0,
        MAX_WINDOW_SLICES,
    )
    skew = _parse_int_flag(
        env,
        Q25_CLOCK_SKEW_ENV,
        DEFAULT_CLOCK_SKEW_SLICES,
        0,
        MAX_WINDOW_SLICES,
    )
    due_window = _parse_int_flag(
        env,
        Q25_DUE_WINDOW_ENV,
        DEFAULT_DUE_WINDOW_SEC,
        MIN_DUE_WINDOW_SEC,
        MAX_DUE_WINDOW_SEC,
    )

    return Q25Config(
        enabled=True,
        pairing_keys=pairing_keys,
        rssi_near_dbm=near,
        rssi_far_dbm=far,
        debounce_samples=debounce,
        absence_timeout_sec=float(absence),
        rotate_sec=rotate,
        replay_window_slices=replay,
        clock_skew_slices=skew,
        due_window_sec=due_window,
    )


# ---------------------------------------------------------------------------
# 认证标识帧（纯函数，双端一致）
# ---------------------------------------------------------------------------
def derive_epoch_key(master_key: bytes, box_id: str, key_epoch: int) -> bytes:
    if not isinstance(master_key, (bytes, bytearray)) or len(master_key) < 16:
        raise ValueError("invalid master key")
    if not BOX_ID_RE.fullmatch(box_id or ""):
        raise ValueError("invalid boxId")
    if not 0 <= int(key_epoch) <= 255:
        raise ValueError("invalid key epoch")
    message = KDF_LABEL + box_id.encode("ascii") + b"|" + bytes([int(key_epoch)])
    return hmac.new(bytes(master_key), message, hashlib.sha256).digest()


def compute_auth_tag(
    master_key: bytes, box_id: str, key_epoch: int, counter: int
) -> bytes:
    if not 0 <= int(counter) <= 0xFFFFFFFF:
        raise ValueError("invalid counter")
    epoch_key = derive_epoch_key(master_key, box_id, key_epoch)
    message = (
        AUTH_LABEL
        + box_id.encode("ascii")
        + b"|"
        + bytes([int(key_epoch)])
        + int(counter).to_bytes(4, "little")
    )
    return hmac.new(epoch_key, message, hashlib.sha256).digest()[:TAG_LEN]


def build_auth_frame(
    box_id: str,
    master_key: bytes,
    *,
    key_epoch: int = 0,
    counter: int,
) -> bytes:
    """构造 14 字节认证广播帧（version|keyEpoch|counter|tag）。"""
    header = (
        bytes([(AUTH_FRAME_VERSION << 4) & 0xF0, int(key_epoch) & 0xFF])
        + int(counter).to_bytes(4, "little")
    )
    tag = compute_auth_tag(master_key, box_id, key_epoch, counter)
    return header + tag


@dataclass(frozen=True)
class VerifiedFrame:
    box_id: str
    key_epoch: int
    counter: int


def verify_auth_frame(
    data: bytes,
    pairing_keys: tuple[tuple[str, bytes], ...],
    *,
    allowed_box_ids: tuple[str, ...] = (),
) -> VerifiedFrame | None:
    """校验帧结构、白名单与截断 HMAC；失败返回 None（不泄露原因细节）。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) != AUTH_FRAME_LEN:
        return None
    raw = bytes(data)
    version = (raw[0] >> 4) & 0x0F
    flags = raw[0] & 0x0F
    if version != AUTH_FRAME_VERSION or flags != 0:
        return None
    key_epoch = raw[1]
    counter = int.from_bytes(raw[2:6], "little")
    tag = raw[6:14]
    for box_id, master_key in pairing_keys:
        if allowed_box_ids and box_id not in allowed_box_ids:
            continue
        try:
            expected = compute_auth_tag(master_key, box_id, key_epoch, counter)
        except (ValueError, TypeError):
            continue
        if hmac.compare_digest(expected, tag):
            return VerifiedFrame(
                box_id=box_id, key_epoch=key_epoch, counter=counter
            )
    return None


def current_time_slice(moment: datetime, rotate_sec: int) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() // max(1, int(rotate_sec)))


# ---------------------------------------------------------------------------
# 扫描器接口与 BlueZ 只读实现
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ScanObservation:
    """一条 BLE 扫描观测（address 仅内部使用，不写日志）。"""

    rssi: int
    manufacturer_id: int
    data: bytes
    address: str | None = None
    seen_at: float | None = None


class BleScanner(Protocol):
    def start(self) -> None:  # pragma: no cover - 接口
        ...

    def poll(self) -> list[ScanObservation]:  # pragma: no cover - 接口
        ...

    def stop(self) -> None:  # pragma: no cover - 接口
        ...


_DEVICE_RE = re.compile(
    r"Device\s+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})"
)
_RSSI_RE = re.compile(r"RSSI:\s*(-?\d+)")
_MFR_KEY_RE = re.compile(r"ManufacturerData\s+Key:\s*0x([0-9A-Fa-f]+)")
_MFR_VAL_RE = re.compile(r"ManufacturerData\s+Value:\s*([0-9A-Fa-f ]+)")
_MFR_PAIR_RE = re.compile(
    r"ManufacturerData\s+Key:\s*0x([0-9A-Fa-f]+)\s+"
    r"ManufacturerData\s+Value:\s*([0-9A-Fa-f ]+)"
)


class BlueZScanner:
    """基于系统 ``bluetoothctl`` 的只读 BLE 扫描（零新增依赖，尽力而为）。

    - 无 ``bluetoothctl`` 或无蓝牙适配器 → ``start()`` 抛 ``ScannerUnavailable``，
      由上层 fail-safe 接管提醒；
    - 解析扫描输出中带 RSSI 的设备行及 ManufacturerData；真实适配器上
      ``bluetoothctl`` 是否输出 ManufacturerData 取决于 BlueZ 版本，联调时
      如不可用可替换为其他只读扫描器（``BleScanner`` 接口可插拔）；
    - 任何异常标记不健康，由 ``PresenceMonitor`` 定期重试。
    """

    def __init__(
        self,
        config: Q25Config,
        *,
        which: Callable[[str], str | None] | None = None,
        popen: Callable | None = None,
        adapter_dir: str = "/sys/class/bluetooth",
    ):
        self.config = config
        self._which = which or shutil.which
        self._popen = popen or subprocess.Popen
        self._adapter_dir = adapter_dir
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._healthy = False
        self._proc = None

    @property
    def healthy(self) -> bool:
        return self._healthy

    def _check_environment(self) -> str:
        binary = self._which("bluetoothctl")
        if not binary:
            raise ScannerUnavailable("bluetoothctl 不可用")
        adapter_found = False
        try:
            if os.path.isdir(self._adapter_dir):
                adapter_found = any(
                    name.startswith("hci")
                    for name in os.listdir(self._adapter_dir)
                )
        except OSError:
            adapter_found = False
        if not adapter_found:
            raise ScannerUnavailable("未检测到蓝牙适配器")
        return binary

    def start(self) -> None:
        binary = self._check_environment()
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._healthy = True
            self._thread = threading.Thread(
                target=self._run,
                args=(binary,),
                name="xiaoyao-q25-ble-scan",
                daemon=True,
            )
            self._thread.start()

    def _run(self, binary: str) -> None:
        scan_sec = max(0.5, float(self.config.scan_sec or 1.0))
        while not self._stop.is_set():
            proc = None
            try:
                proc = self._popen(
                    [binary, "--timeout", str(int(round(scan_sec))), "scan", "on"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    self._proc = proc
                self._parse_stream(proc.stdout)
            except Exception as exc:
                logger.warning(
                    "Q-25 BLE 扫描进程异常（%s），将重试",
                    type(exc).__name__,
                )
                with self._lock:
                    self._healthy = False
                return
            finally:
                with self._lock:
                    self._proc = None
                if proc is not None:
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            if self._stop.wait(0.2):
                return

    def _parse_stream(self, stream) -> None:
        if stream is None:
            return
        last_address: str | None = None
        last_rssi: int | None = None
        pending_key: int | None = None
        for raw_line in stream:
            if self._stop.is_set():
                break
            line = str(raw_line).strip()
            if not line:
                continue
            pair = _MFR_PAIR_RE.search(line)
            if pair:
                pending_key = None
                self._emit(
                    last_address,
                    last_rssi,
                    int(pair.group(1), 16),
                    pair.group(2),
                )
                continue
            key_match = _MFR_KEY_RE.search(line)
            if key_match:
                pending_key = int(key_match.group(1), 16)
                continue
            val_match = _MFR_VAL_RE.search(line)
            if val_match and pending_key is not None:
                self._emit(
                    last_address, last_rssi, pending_key, val_match.group(1)
                )
                pending_key = None
                continue
            device = _DEVICE_RE.search(line)
            if device:
                last_address = device.group(1)
                rssi_match = _RSSI_RE.search(line)
                if rssi_match:
                    last_rssi = int(rssi_match.group(1))
                else:
                    last_rssi = None

    def _emit(
        self,
        address: str | None,
        rssi: int | None,
        manufacturer_id: int,
        hex_value: str,
    ) -> None:
        if rssi is None:
            return
        try:
            raw = bytes.fromhex(hex_value.replace(" ", "").strip())
        except ValueError:
            return
        if not raw:
            return
        data = raw
        if len(raw) >= 2 and int.from_bytes(raw[:2], "little") == manufacturer_id:
            data = raw[2:]
        self._queue.put(
            ScanObservation(
                rssi=rssi,
                manufacturer_id=manufacturer_id,
                data=data,
                address=address,
                seen_at=time.monotonic(),
            )
        )

    def poll(self) -> list[ScanObservation]:
        if not self._healthy:
            raise ScannerUnavailable("BLE 扫描不可用")
        observations: list[ScanObservation] = []
        while True:
            try:
                observations.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return observations

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self._proc
            thread = self._thread
            self._healthy = False
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break


# ---------------------------------------------------------------------------
# 在场状态机
# ---------------------------------------------------------------------------
class PresenceStateMachine:
    """每药盒独立状态机（初始态安全默认 COMPANION_TAKEOVER）。"""

    def __init__(
        self,
        config: Q25Config,
        *,
        allowed_box_ids: tuple[str, ...] = (),
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        on_change: Callable[[str, str, str, str], None] | None = None,
    ):
        self.config = config
        self._allowed = tuple(allowed_box_ids or ())
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or (
            lambda: datetime.now(timezone.utc)
        )
        self._on_change = on_change
        self._lock = threading.Lock()
        self._states: dict[str, str] = {}
        for box_id, _key in config.pairing_keys:
            self._states[box_id] = STATE_COMPANION_TAKEOVER
        self._last_valid_at: dict[str, float] = {}
        self._near_counts: dict[str, int] = {}
        self._far_counts: dict[str, int] = {}
        self._last_counter: dict[str, int] = {}
        self._degraded = False
        self._log_throttle: dict[str, float] = {}
        self.stats: dict[str, int] = {
            "valid_frames": 0,
            "invalid_frames": 0,
            "stale_frames": 0,
            "replay_rejected": 0,
            "ignored_foreign": 0,
            "transitions": 0,
            "degraded_events": 0,
        }

    def _log_throttled(self, key: str, msg: str, *args) -> None:
        now = self._clock()
        last = self._log_throttle.get(key)
        if last is not None and now - last < LOG_THROTTLE_SEC:
            return
        self._log_throttle[key] = now
        logger.warning(msg, *args)

    def _notify_change(
        self, box_id: str, old: str, new: str, reason: str
    ) -> None:
        callback = self._on_change
        if callback is None:
            return
        try:
            callback(box_id, old, new, reason)
        except Exception:
            logger.debug("Q-25 在场状态回调异常", exc_info=True)

    def state_for(self, box_id: str) -> str:
        with self._lock:
            return self._states.get(box_id, STATE_COMPANION_TAKEOVER)

    def states(self) -> dict[str, str]:
        with self._lock:
            return dict(self._states)

    @property
    def degraded(self) -> bool:
        with self._lock:
            return self._degraded

    def clear_degraded(self) -> None:
        with self._lock:
            self._degraded = False

    def force_takeover(self) -> None:
        """BLE 异常 fail-safe：强制所有药盒为 COMPANION_TAKEOVER。"""
        changes: list[tuple[str, str, str, str]] = []
        with self._lock:
            if not self._degraded:
                self._degraded = True
                self.stats["degraded_events"] += 1
            for box_id, state in list(self._states.items()):
                if state != STATE_COMPANION_TAKEOVER:
                    self._states[box_id] = STATE_COMPANION_TAKEOVER
                    self._near_counts[box_id] = 0
                    self._far_counts[box_id] = 0
                    self.stats["transitions"] += 1
                    changes.append(
                        (
                            box_id,
                            state,
                            STATE_COMPANION_TAKEOVER,
                            "ble_unavailable",
                        )
                    )
        for box_id, old, new, reason in changes:
            logger.warning(
                "Q-25 fail-safe：BLE 不可用，药盒按不在场处理（boxId=%s, %s -> %s）",
                box_id,
                old,
                new,
            )
            self._notify_change(box_id, old, new, reason)

    def ingest_observation(
        self, observation: ScanObservation, now_monotonic: float
    ) -> bool:
        """处理一条扫描观测；返回是否被接受为有效认证广播。"""
        data = observation.data
        manufacturer_id = observation.manufacturer_id
        if manufacturer_id != self.config.manufacturer_id:
            with self._lock:
                self.stats["ignored_foreign"] += 1
            return False
        rssi = observation.rssi
        if (
            not isinstance(rssi, int)
            or isinstance(rssi, bool)
            or not MIN_RSSI_DBM <= rssi <= MAX_RSSI_DBM
        ):
            with self._lock:
                self.stats["invalid_frames"] += 1
            self._log_throttled(
                "invalid_frame",
                "收到格式非法的 Q-25 认证广播（RSSI 非法，已忽略）",
            )
            return False
        verified = verify_auth_frame(
            data,
            self.config.pairing_keys,
            allowed_box_ids=self._allowed,
        )
        if verified is None:
            with self._lock:
                self.stats["invalid_frames"] += 1
            self._log_throttled(
                "invalid_frame",
                "收到无效或伪造的 Q-25 认证广播（校验失败，已忽略；不改变在场状态）",
            )
            return False
        now_wall = self._wall_clock()
        if now_wall.tzinfo is None:
            now_wall = now_wall.replace(tzinfo=timezone.utc)
        current_slice = current_time_slice(now_wall, self.config.rotate_sec)
        counter = verified.counter
        low_bound = current_slice - self.config.replay_window_slices
        high_bound = current_slice + self.config.clock_skew_slices
        if counter < low_bound or counter > high_bound:
            with self._lock:
                self.stats["stale_frames"] += 1
            self._log_throttled(
                "stale_frame",
                "Q-25 认证广播时间片过期/超前（boxId=%s，已忽略）",
                verified.box_id,
            )
            return False

        change: tuple[str, str, str, str] | None = None
        box_id = verified.box_id
        with self._lock:
            last_counter = self._last_counter.get(box_id)
            if last_counter is not None and counter < last_counter:
                self.stats["replay_rejected"] += 1
                replay = True
            else:
                replay = False
                self._last_counter[box_id] = counter
                self.stats["valid_frames"] += 1
                self._last_valid_at[box_id] = now_monotonic
                state = self._states.get(box_id, STATE_COMPANION_TAKEOVER)
                near = self.config.rssi_near_dbm
                far = self.config.rssi_far_dbm
                if state == STATE_COMPANION_TAKEOVER:
                    if rssi >= near:
                        self._near_counts[box_id] = (
                            self._near_counts.get(box_id, 0) + 1
                        )
                        self._far_counts[box_id] = 0
                        if (
                            self._near_counts[box_id]
                            >= self.config.debounce_samples
                        ):
                            self._states[box_id] = STATE_BOX_PRESENT
                            self._near_counts[box_id] = 0
                            self._far_counts[box_id] = 0
                            self.stats["transitions"] += 1
                            change = (
                                box_id,
                                STATE_COMPANION_TAKEOVER,
                                STATE_BOX_PRESENT,
                                "rssi_near",
                            )
                    else:
                        self._near_counts[box_id] = 0
                else:  # BOX_PRESENT
                    if rssi <= far:
                        self._far_counts[box_id] = (
                            self._far_counts.get(box_id, 0) + 1
                        )
                        self._near_counts[box_id] = 0
                        if (
                            self._far_counts[box_id]
                            >= self.config.debounce_samples
                        ):
                            self._states[box_id] = STATE_COMPANION_TAKEOVER
                            self._near_counts[box_id] = 0
                            self._far_counts[box_id] = 0
                            self.stats["transitions"] += 1
                            change = (
                                box_id,
                                STATE_BOX_PRESENT,
                                STATE_COMPANION_TAKEOVER,
                                "rssi_far",
                            )
                    else:
                        # 滞回带（far < rssi < near）：保持当前状态并清零反向计数
                        self._far_counts[box_id] = 0
        if replay:
            self._log_throttled(
                "replay_frame",
                "Q-25 认证广播计数器回退（疑似重放，boxId=%s，已忽略）",
                box_id,
            )
            return False
        if change is not None:
            old, new, reason = change[1], change[2], change[3]
            logger.info(
                "Q-25 在场状态切换（boxId=%s, %s -> %s, reason=%s）",
                box_id,
                old,
                new,
                reason,
            )
            self._notify_change(box_id, old, new, reason)
        return True

    def expire(self, now_monotonic: float) -> None:
        """广播丢失超时：连续 T 秒无有效认证广播 → COMPANION_TAKEOVER。"""
        changes: list[tuple[str, str, str, str]] = []
        with self._lock:
            for box_id, state in list(self._states.items()):
                if state != STATE_BOX_PRESENT:
                    continue
                last = self._last_valid_at.get(box_id)
                if (
                    last is None
                    or now_monotonic - last >= self.config.absence_timeout_sec
                ):
                    self._states[box_id] = STATE_COMPANION_TAKEOVER
                    self._near_counts[box_id] = 0
                    self._far_counts[box_id] = 0
                    self.stats["transitions"] += 1
                    changes.append(
                        (
                            box_id,
                            STATE_BOX_PRESENT,
                            STATE_COMPANION_TAKEOVER,
                            "absence_timeout",
                        )
                    )
        for box_id, old, new, reason in changes:
            logger.info(
                "Q-25 广播丢失超时，切换为接管（boxId=%s, %s -> %s, 超时=%.0fs）",
                box_id,
                old,
                new,
                self.config.absence_timeout_sec,
            )
            self._notify_change(box_id, old, new, reason)


# ---------------------------------------------------------------------------
# 在场监控：扫描器生命周期 + fail-safe + 定期重试
# ---------------------------------------------------------------------------
class PresenceMonitor:
    """管理可插拔扫描器并把观测送入状态机；BLE 异常时 fail-safe 接管。"""

    def __init__(
        self,
        config: Q25Config,
        *,
        scanner: BleScanner | None = None,
        allowed_box_ids: tuple[str, ...] = (),
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        on_change: Callable[[str, str, str, str], None] | None = None,
    ):
        self.config = config
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or (
            lambda: datetime.now(timezone.utc)
        )
        self._scanner = (
            scanner if scanner is not None else BlueZScanner(config)
        )
        self._started = False
        self._unavailable = True
        self._retry_at = 0.0
        self._lock = threading.Lock()
        self._log_at: float | None = None
        self.state_machine = PresenceStateMachine(
            config,
            allowed_box_ids=allowed_box_ids,
            clock=self._clock,
            wall_clock=self._wall_clock,
            on_change=on_change,
        )

    @property
    def scanner(self):
        return self._scanner

    @property
    def unavailable(self) -> bool:
        with self._lock:
            return self._unavailable

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        self._try_start()

    def _try_start(self) -> None:
        try:
            self._scanner.start()
        except Exception as exc:
            with self._lock:
                self._unavailable = True
                self._retry_at = (
                    self._clock() + SCANNER_RETRY_INTERVAL_SEC
                )
            detail = (
                str(exc)
                if isinstance(exc, ScannerUnavailable)
                else type(exc).__name__
            )
            self._warn_unavailable(detail)
            self.state_machine.force_takeover()
            return
        with self._lock:
            self._unavailable = False
            self._log_at = None
        self.state_machine.clear_degraded()
        logger.info("Q-25 BLE 扫描已启动（在场检测启用）")

    def _warn_unavailable(self, detail: str) -> None:
        now = self._clock()
        if self._log_at is not None and now - self._log_at < LOG_THROTTLE_SEC:
            return
        self._log_at = now
        logger.warning(
            "Q-25 BLE 扫描不可用（%s）：fail-safe 不静默，"
            "药盒按不在场由 companion 接管提醒（定期重试）",
            detail,
        )

    def _mark_unavailable(self, detail: str) -> None:
        with self._lock:
            self._unavailable = True
            self._retry_at = self._clock() + SCANNER_RETRY_INTERVAL_SEC
        self._warn_unavailable(detail)
        self.state_machine.force_takeover()

    def poll(self) -> None:
        if not self._started:
            return
        now = self._clock()
        if self.unavailable:
            if now >= self._retry_at:
                try:
                    self._scanner.stop()
                except Exception:
                    pass
                self._try_start()
            if self.unavailable:
                self.state_machine.force_takeover()
                return
        try:
            observations = self._scanner.poll()
            if getattr(self._scanner, "healthy", True) is False:
                raise ScannerUnavailable("BLE 扫描不可用")
        except Exception as exc:
            detail = (
                str(exc)
                if isinstance(exc, ScannerUnavailable)
                else type(exc).__name__
            )
            self._mark_unavailable(detail)
            return
        for observation in observations or ():
            try:
                self.state_machine.ingest_observation(observation, now)
            except Exception:
                logger.debug("Q-25 处理扫描观测异常", exc_info=True)
        self.state_machine.expire(now)

    def stop(self) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
        try:
            self._scanner.stop()
        except Exception:
            logger.debug("停止 Q-25 BLE 扫描器异常", exc_info=True)
