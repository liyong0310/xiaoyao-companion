"""药盒联动局域网 MQTT 客户端（可选能力，默认关闭）。

契约要点（药盒 MQTT 业务协议 v1，设计草案 v0.1 + 主人 2027-01-02 确认结果）：
- 默认关闭：``XIAOYAO_MEDICINE_MQTT_ENABLE`` 为空/非 ``1`` 时不启动任何 MQTT
  连接、线程或端口；仅在 ``--wake`` / ``--mic`` 模式由 ``main.py`` 启动。
- ``paho-mqtt>=2.0`` 延迟导入（仅在启用且启动函数内导入）；未安装时记录清晰
  日志并禁用功能，不影响主程序/HTTP 服务/离线 pytest。
- 命名空间 ``xiaoyao/medicine/<boxId>/...``（与 ESP32 的 ``xiaoyao/power*``
  隔离）；boxId 规则 ``^[a-z0-9][a-z0-9_-]{0,31}$``，payload boxId 必须与主题
  一致并满足白名单（``XIAOYAO_MEDICINE_BOX_IDS``；空 = 接受任意合法 boxId，
  启动告警）。
- 提醒判定以药盒本地计划为主：companion 只接收 ``reminder/triggered``，复用
  ``RemoteController.submit_medicine_reminder`` 的校验/忙碌矩阵/入队路径播报，
  并回 ``reminder/result`` 回执（accepted / played / duplicate / skipped /
  rejected）；``plan/set``、``plan/state`` 仅预留不启用（收到 plan/state 只
  解析校验并记日志，不存储计划）。
- 默认 TLS（8883，自签 CA，校验证书/主机名），支持可选 mTLS 客户端证书；
  仅可信局域网临时联调可 ``TLS=0``（默认回落 1883，启动日志显著告警）。
  MQTT 用户名/密码/私钥/``XIAOYAO_REMOTE_TOKEN`` 永不写入日志或仓库。
- 默认日志脱敏（``XIAOYAO_MEDICINE_LOG_REDACT=1``）：不打印 ``medName`` /
  ``doseText`` / 播报文本原文，也不打印解析失败的原始 payload。
- 本模块不 import asr/tts/wake，与 ``remote.py`` 一样通过注入的 controller
  协作，所有网络/客户端/时钟均可在离线单测中替换。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import ssl
import threading
import time
import uuid
from typing import Callable

from . import medicine_presence, medicine_q25, medicine_store, remote

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 协议常量
# ---------------------------------------------------------------------------
TOPIC_PREFIX = "xiaoyao/medicine"
SCHEMA_VERSION = 1
MAX_PAYLOAD_BYTES = 4096
DEDUPE_CACHE_SIZE = 64
DEDUPE_WINDOW_SEC = 600.0
KEEPALIVE_SEC = 30
QOS = 1
RECONNECT_MIN_DELAY_SEC = 1
RECONNECT_MAX_DELAY_SEC = 60
LOG_THROTTLE_SEC = 60.0
STOP_TIMEOUT_SEC = 2.0
REMINDER_RETRY_INTERVAL_SEC = 0.5
ACCEPTED_STALE_WARN_SEC = 120.0
HEARTBEAT_TIMEOUT_SEC = 3 * KEEPALIVE_SEC
TIME_SYNC_VALID_UNTIL_SEC = 300
DEFAULT_CATCHUP_MAX_ITEMS = 5
MIN_CATCHUP_MAX_ITEMS = 1
MAX_CATCHUP_MAX_ITEMS = 10
CATCHUP_ACK_RETRY_AFTER_MS = 1000
STORE_MAINTENANCE_INTERVAL_SEC = 24 * 3600
PENDING_BACKLOG_WARN_THRESHOLD = 1000
SHUTDOWN_TOTAL_BUDGET_SEC = 5.0
SYNC_STOP_BUDGET_SEC = 3.0

DEFAULT_CLIENT_ID = "xiaoyao-companion"
MAX_CLIENT_ID_LEN = 64
DEFAULT_TLS_PORT = 8883
DEFAULT_PLAINTEXT_PORT = 1883
DEFAULT_REMINDER_TTL_SEC = 60
MIN_REMINDER_TTL_SEC = 0
MAX_REMINDER_TTL_SEC = 300
DEFAULT_TIME_SYNC_INTERVAL_SEC = 21600
MAX_TIME_SYNC_INTERVAL_SEC = 604800

DEFAULT_TTS_TEMPLATE = "该吃药了：{name}，{dose}"
FALLBACK_TEXT_NO_NAME = "该吃药了：{dose}"
FALLBACK_TEXT_NO_DOSE = "该吃药了：{name}"
GENERIC_REMINDER_TEXT = "该吃药了，请按时服药哦"

MAX_MED_NAME = 40
MAX_DOSE_TEXT = 40
MAX_DISPLAY_TEXT = 200
MAX_SCHEDULE_ID = 32
MAX_REMINDER_ID = 64
MAX_MESSAGE_ID = 64
MAX_COMMAND_ID = 64
MAX_EVENT_ID = 64

# reminder/result 固定文案（不含药名/剂量）
MSG_ACCEPTED = "已受理"
MSG_PLAYED = "已播报"
MSG_DUPLICATE = "重复提醒，已忽略"
MSG_LISTENING_MODE = "当前模式暂不支持播报"
MSG_NO_SPEAKER = "语音播报不可用"
MSG_SHUTTING_DOWN = "设备正在关机"
MSG_BUSY_TIMEOUT = "等待播报超时"
MSG_PLAYBACK_FAILED = "播报失败"
MSG_REJECTED = "提醒内容无效"
# Q-25 演进扩展：仅在启用分身模式且 BOX_PRESENT 时用于 skipped.reason="box_present"
MSG_BOX_PRESENT = "药盒在场，已静默"

# ---------------------------------------------------------------------------
# 环境变量
# ---------------------------------------------------------------------------
ENABLE_ENV = "XIAOYAO_MEDICINE_MQTT_ENABLE"
HOST_ENV = "XIAOYAO_MEDICINE_MQTT_HOST"
PORT_ENV = "XIAOYAO_MEDICINE_MQTT_PORT"
TLS_ENV = "XIAOYAO_MEDICINE_MQTT_TLS"
CA_CERT_ENV = "XIAOYAO_MEDICINE_MQTT_CA_CERT"
CLIENT_CERT_ENV = "XIAOYAO_MEDICINE_MQTT_CLIENT_CERT"
CLIENT_KEY_ENV = "XIAOYAO_MEDICINE_MQTT_CLIENT_KEY"
USERNAME_ENV = "XIAOYAO_MEDICINE_MQTT_USERNAME"
PASSWORD_ENV = "XIAOYAO_MEDICINE_MQTT_PASSWORD"
CLIENT_ID_ENV = "XIAOYAO_MEDICINE_MQTT_CLIENT_ID"
BOX_IDS_ENV = "XIAOYAO_MEDICINE_BOX_IDS"
REMINDER_TTL_ENV = "XIAOYAO_MEDICINE_REMINDER_TTL_SEC"
TTS_TEMPLATE_ENV = "XIAOYAO_MEDICINE_TTS_TEMPLATE"
PLAYED_RECEIPT_ENV = "XIAOYAO_MEDICINE_PLAYED_RECEIPT"
LOG_REDACT_ENV = "XIAOYAO_MEDICINE_LOG_REDACT"
TIME_SYNC_INTERVAL_ENV = "XIAOYAO_MEDICINE_TIME_SYNC_INTERVAL_SEC"
CATCHUP_MAX_ITEMS_ENV = "XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS"
SYNC_ENABLE_ENV = "XIAOYAO_MEDICINE_SYNC_ENABLE"

# ---------------------------------------------------------------------------
# 主题与校验
# ---------------------------------------------------------------------------
# 频道（主题 boxId 之后的部分）-> payload type
CHANNEL_TYPES = {
    "status": "status",
    "heartbeat": "heartbeat",
    "event": "event",
    "reminder/triggered": "reminder.triggered",
    "ack": "ack",
    "plan/state": "plan.state",
}
RETAINED_CHANNELS = frozenset({"status", "plan/state"})
SUBSCRIBE_TOPICS = tuple(
    (f"{TOPIC_PREFIX}/+/{channel}", QOS) for channel in CHANNEL_TYPES
)

# 离线补传扩展主题（13.12）：仅在本地存储启用时订阅/处理
SYNC_HELLO_CHANNEL = "sync/hello"
SYNC_BATCH_CHANNEL = "sync/batch"
SYNC_ACK_CHANNEL = "sync/ack"
SYNC_REQUEST_CHANNEL = "sync/request"
SYNC_CHANNEL_TYPES = {
    SYNC_HELLO_CHANNEL: "sync.hello",
    SYNC_BATCH_CHANNEL: "sync.batch",
}
SYNC_SUBSCRIBE_TOPICS = (
    (f"{TOPIC_PREFIX}/+/sync/hello", QOS),
    (f"{TOPIC_PREFIX}/+/sync/batch", QOS),
)
CATCHUP_ITEM_CHANNELS = frozenset({"event", "reminder/triggered"})
EVENT_CLOUD_TYPE_MAP = {
    "pill_taken": "taken",
    "button_pressed": "taken",
    "refill": "refill",
    "missed": "missed",
}
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

BOX_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
EVENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")

STATUS_STATES = frozenset({"online", "offline", "error"})
KNOWN_EVENTS = frozenset({
    "lid_opened",
    "lid_closed",
    "slot_opened",
    "slot_closed",
    "pill_taken",
    "button_pressed",
    "refill",
    "missed",
    "low_battery",
    "battery_recovered",
    "error",
    "self_test",
    "plan_applied",
    "time_skew",
})
ACK_RESULTS = frozenset({
    "accepted",
    "ok",
    "duplicate",
    "busy",
    "expired",
    "rejected",
    "unsupported",
    "failed",
    "conflict",
})


class MedicineValidationError(Exception):
    """载荷校验失败；reason 为固定安全文案（不含原始载荷内容）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class UnknownMessageTypeError(MedicineValidationError):
    """type 与主题频道不匹配/未知：忽略并计数，不作为非法载荷告警。"""


@dataclass(frozen=True)
class MedicineMessage:
    topic_box_id: str
    channel: str
    msg_type: str
    msg_id: str
    box_id: str
    ts: str
    payload: dict


@dataclass(frozen=True)
class MedicineEnvelope:
    """外层身份字段（通过后才允许回 reminder/result 回执）。"""

    topic_box_id: str
    channel: str
    msg_type: str
    msg_id: str
    box_id: str
    ts: str
    reminder_id: str | None = None


@dataclass(frozen=True)
class MedicineConfig:
    host: str
    port: int = DEFAULT_TLS_PORT
    use_tls: bool = True
    ca_cert: str | None = None
    client_cert: str | None = None
    client_key: str | None = None
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    client_id: str = DEFAULT_CLIENT_ID
    box_ids: tuple[str, ...] = ()
    reminder_ttl_sec: float = float(DEFAULT_REMINDER_TTL_SEC)
    tts_template: str = DEFAULT_TTS_TEMPLATE
    played_receipt: bool = True
    log_redact: bool = True
    time_sync_interval_sec: float = float(DEFAULT_TIME_SYNC_INTERVAL_SEC)
    catchup_max_items: int = DEFAULT_CATCHUP_MAX_ITEMS


def _env_str(env, name: str) -> str:
    raw = env.get(name)
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _parse_bool_flag(env, name: str, default: bool) -> bool:
    text = _env_str(env, name)
    if not text:
        return default
    if text == "1":
        return True
    if text == "0":
        return False
    logger.warning(
        "%s 配置值无效（仅支持 1 或 0），回落默认 %s",
        name,
        "1" if default else "0",
    )
    return default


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


def load_medicine_config(environ=None) -> MedicineConfig | None:
    """读取环境变量；未启用返回 None（无日志副作用），配置非法返回 None 并记日志。"""
    env = os.environ if environ is None else environ

    enable_raw = env.get(ENABLE_ENV)
    enable_text = enable_raw.strip() if isinstance(enable_raw, str) else ""
    if not enable_text:
        return None
    if enable_text != "1":
        logger.warning(
            "%s 配置值无效（仅值为 1 时启用），药盒 MQTT 未启动", ENABLE_ENV
        )
        return None

    host = _env_str(env, HOST_ENV)
    if not host:
        logger.error("未配置 %s，药盒 MQTT 未启动", HOST_ENV)
        return None

    use_tls = _parse_bool_flag(env, TLS_ENV, True)
    default_port = DEFAULT_TLS_PORT if use_tls else DEFAULT_PLAINTEXT_PORT
    port = _parse_int_flag(env, PORT_ENV, default_port, 1, 65535)

    ca_cert: str | None = None
    if use_tls:
        ca_text = _env_str(env, CA_CERT_ENV)
        if not ca_text:
            logger.error(
                "TLS 已启用但未配置 %s，药盒 MQTT 未启动", CA_CERT_ENV
            )
            return None
        ca_path = os.path.expanduser(ca_text)
        if not os.path.isfile(ca_path) or not os.access(ca_path, os.R_OK):
            logger.error(
                "药盒 MQTT CA 证书不可读（%s），药盒 MQTT 未启动", CA_CERT_ENV
            )
            return None
        ca_cert = ca_path

    client_cert: str | None = None
    client_key: str | None = None
    cert_text = _env_str(env, CLIENT_CERT_ENV)
    key_text = _env_str(env, CLIENT_KEY_ENV)
    if bool(cert_text) != bool(key_text):
        logger.warning(
            "%s 与 %s 须同时配置，仅配置其一已忽略 mTLS 客户端证书",
            CLIENT_CERT_ENV,
            CLIENT_KEY_ENV,
        )
    elif cert_text and key_text:
        if not use_tls:
            logger.warning("TLS 未启用，已忽略 mTLS 客户端证书配置")
        else:
            cert_path = os.path.expanduser(cert_text)
            key_path = os.path.expanduser(key_text)
            if (
                not os.path.isfile(cert_path)
                or not os.access(cert_path, os.R_OK)
                or not os.path.isfile(key_path)
                or not os.access(key_path, os.R_OK)
            ):
                logger.error(
                    "药盒 MQTT 客户端证书或私钥不可读（%s / %s），药盒 MQTT 未启动",
                    CLIENT_CERT_ENV,
                    CLIENT_KEY_ENV,
                )
                return None
            client_cert = cert_path
            client_key = key_path

    username_raw = env.get(USERNAME_ENV)
    username = (
        username_raw.strip()
        if isinstance(username_raw, str) and username_raw.strip()
        else None
    )
    password_raw = env.get(PASSWORD_ENV)
    password = (
        password_raw
        if isinstance(password_raw, str) and password_raw.strip()
        else None
    )
    if username is None or password is None:
        missing = []
        if username is None:
            missing.append(USERNAME_ENV)
        if password is None:
            missing.append(PASSWORD_ENV)
        logger.error(
            "药盒 MQTT 已启用但未配置 %s（用户名与密码均为必填），药盒 MQTT 未启动",
            " 与 ".join(missing),
        )
        return None

    client_id = _env_str(env, CLIENT_ID_ENV)
    if not client_id:
        client_id = DEFAULT_CLIENT_ID
    elif (
        len(client_id) > MAX_CLIENT_ID_LEN or CONTROL_RE.search(client_id)
    ):
        logger.warning(
            "%s 配置无效（须 1~%d 字符且不含控制字符），回落默认 %s",
            CLIENT_ID_ENV,
            MAX_CLIENT_ID_LEN,
            DEFAULT_CLIENT_ID,
        )
        client_id = DEFAULT_CLIENT_ID

    box_ids: tuple[str, ...] = ()
    box_raw = _env_str(env, BOX_IDS_ENV)
    if not box_raw:
        logger.warning(
            "未配置 %s 白名单，将接受任意合法 boxId（建议生产环境显式配置）",
            BOX_IDS_ENV,
        )
    else:
        seen: set[str] = set()
        items: list[str] = []
        for part in box_raw.split(","):
            token = part.strip()
            if not token:
                continue
            if BOX_ID_RE.fullmatch(token):
                if token not in seen:
                    seen.add(token)
                    items.append(token)
            else:
                logger.warning(
                    "忽略非法 boxId 白名单项（长度 %d 字符）", len(token)
                )
        if not items:
            logger.error(
                "%s 中没有合法的 boxId，药盒 MQTT 未启动", BOX_IDS_ENV
            )
            return None
        box_ids = tuple(items)

    reminder_ttl = _parse_int_flag(
        env,
        REMINDER_TTL_ENV,
        DEFAULT_REMINDER_TTL_SEC,
        MIN_REMINDER_TTL_SEC,
        MAX_REMINDER_TTL_SEC,
    )

    raw_template = env.get(TTS_TEMPLATE_ENV)
    if raw_template is None:
        tts_template = DEFAULT_TTS_TEMPLATE
    elif isinstance(raw_template, str):
        if raw_template.strip() == "":
            logger.warning("%s 为空，回落通用播报话术", TTS_TEMPLATE_ENV)
            tts_template = ""
        else:
            tts_template = raw_template
    else:
        logger.warning("%s 配置值无效，回落默认模板", TTS_TEMPLATE_ENV)
        tts_template = DEFAULT_TTS_TEMPLATE

    played_receipt = _parse_bool_flag(env, PLAYED_RECEIPT_ENV, True)
    log_redact = _parse_bool_flag(env, LOG_REDACT_ENV, True)
    time_sync_interval = _parse_int_flag(
        env,
        TIME_SYNC_INTERVAL_ENV,
        DEFAULT_TIME_SYNC_INTERVAL_SEC,
        0,
        MAX_TIME_SYNC_INTERVAL_SEC,
    )
    catchup_max_items = _parse_int_flag(
        env,
        CATCHUP_MAX_ITEMS_ENV,
        DEFAULT_CATCHUP_MAX_ITEMS,
        MIN_CATCHUP_MAX_ITEMS,
        MAX_CATCHUP_MAX_ITEMS,
    )

    return MedicineConfig(
        host=host,
        port=port,
        use_tls=use_tls,
        ca_cert=ca_cert,
        client_cert=client_cert,
        client_key=client_key,
        username=username,
        password=password,
        client_id=client_id,
        box_ids=box_ids,
        reminder_ttl_sec=float(reminder_ttl),
        tts_template=tts_template,
        played_receipt=played_receipt,
        log_redact=log_redact,
        time_sync_interval_sec=float(time_sync_interval),
        catchup_max_items=catchup_max_items,
    )


# ---------------------------------------------------------------------------
# 纯函数：主题/时间/载荷校验/模板/回执构造
# ---------------------------------------------------------------------------
def topic_for(box_id: str, channel: str) -> str:
    return f"{TOPIC_PREFIX}/{box_id}/{channel}"


def parse_topic(topic: str) -> tuple[str, str] | None:
    """解析 xiaoyao/medicine/<boxId>/<channel>；非法返回 None。"""
    if not isinstance(topic, str):
        return None
    parts = topic.split("/")
    if len(parts) < 4:
        return None
    if parts[0] != "xiaoyao" or parts[1] != "medicine":
        return None
    box_id = parts[2]
    if not BOX_ID_RE.fullmatch(box_id):
        return None
    channel = "/".join(parts[3:])
    if channel not in CHANNEL_TYPES and channel not in SYNC_CHANNEL_TYPES:
        return None
    return box_id, channel


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_timestamp(value: str) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > 40:
        return None
    text = value
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    if parsed.utcoffset() != timedelta(0):
        return None
    return parsed


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _opt_int(payload: dict, key: str, min_value=None, max_value=None):
    if key not in payload:
        return None
    value = payload[key]
    if not _is_int(value):
        raise MedicineValidationError(f"{key} 字段类型错误")
    if min_value is not None and value < min_value:
        raise MedicineValidationError(f"{key} 字段超出范围")
    if max_value is not None and value > max_value:
        raise MedicineValidationError(f"{key} 字段超出范围")
    return value


def _opt_str(payload: dict, key: str, max_len: int):
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, str) or len(value) > max_len:
        raise MedicineValidationError(f"{key} 字段非法")
    if CONTROL_RE.search(value):
        raise MedicineValidationError(f"{key} 字段非法")
    return value


def _opt_user_text(payload: dict, key: str, max_len: int):
    """用户可见文本（medName/doseText/displayText）：仅校验类型与长度，渲染时清洗控制字符。"""
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, str) or len(value) > max_len:
        raise MedicineValidationError(f"{key} 字段非法")
    return value


def _validate_known_fields(payload: dict) -> None:
    _opt_int(payload, "seq", 0)
    _opt_int(payload, "slot", 1, 99)
    _opt_int(payload, "batteryPercent", 0, 100)
    _opt_int(payload, "durationSec", 1, 300)
    _opt_int(payload, "planVersion", 0)
    _opt_int(payload, "baseVersion", 0)
    _opt_int(payload, "lateSec", 0)
    _opt_int(payload, "uptimeSec", 0)
    _opt_int(payload, "rssiDbm")
    _opt_int(payload, "scheduleCount", 0)

    if "localAlert" in payload and not isinstance(payload["localAlert"], bool):
        raise MedicineValidationError("localAlert 字段类型错误")
    if "capabilities" in payload and not isinstance(
        payload["capabilities"], dict
    ):
        raise MedicineValidationError("capabilities 字段类型错误")
    if "detail" in payload and not isinstance(payload["detail"], dict):
        raise MedicineValidationError("detail 字段类型错误")

    cmd_id = _opt_str(payload, "cmdId", MAX_COMMAND_ID)
    if cmd_id is not None and not ID_RE.fullmatch(cmd_id):
        raise MedicineValidationError("cmdId 格式非法")
    valid_until = _opt_str(payload, "validUntil", 40)
    if valid_until is not None and parse_utc_timestamp(valid_until) is None:
        raise MedicineValidationError("validUntil 不是合法 UTC 时间戳")

    _opt_user_text(payload, "medName", MAX_MED_NAME)
    _opt_user_text(payload, "doseText", MAX_DOSE_TEXT)
    _opt_user_text(payload, "displayText", MAX_DISPLAY_TEXT)
    for key, limit in (
        ("scheduleId", MAX_SCHEDULE_ID),
        ("reminderId", MAX_REMINDER_ID),
        ("eventId", MAX_EVENT_ID),
        ("state", 32),
        ("fwVersion", 32),
        ("protocolVersion", 16),
        ("tsSource", 16),
        ("reason", 32),
        ("source", 32),
        ("cmd", 32),
        ("result", 32),
        ("timezone", 64),
        ("sha256", 64),
    ):
        _opt_str(payload, key, limit)
    for key in ("scheduledTs", "appliedTs"):
        value = _opt_str(payload, key, 40)
        if value is not None and parse_utc_timestamp(value) is None:
            raise MedicineValidationError(f"{key} 不是合法 UTC 时间戳")


def _validate_event_detail(payload: dict) -> None:
    """校验 event.detail 中已约定字段（missed/taken 关联提醒字段等）。"""
    detail = payload.get("detail")
    if detail is None:
        return
    if not isinstance(detail, dict):
        raise MedicineValidationError("detail 字段类型错误")
    for key, limit in (
        ("reminderId", MAX_REMINDER_ID),
        ("scheduleId", MAX_SCHEDULE_ID),
        ("source", 32),
    ):
        if key in detail:
            value = detail[key]
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > limit
                or CONTROL_RE.search(value)
            ):
                raise MedicineValidationError(f"detail.{key} 字段非法")
    if "scheduledTs" in detail:
        value = detail["scheduledTs"]
        if (
            not isinstance(value, str)
            or len(value) > 40
            or CONTROL_RE.search(value)
            or parse_utc_timestamp(value) is None
        ):
            raise MedicineValidationError("detail.scheduledTs 不是合法 UTC 时间戳")


def _validate_channel_fields(payload: dict, channel: str) -> None:
    if channel == "status":
        state = payload.get("state")
        if not isinstance(state, str) or not state or len(state) > 32:
            raise MedicineValidationError("status.state 缺失或非法")
    elif channel == "event":
        event = payload.get("event")
        if not isinstance(event, str) or not EVENT_RE.fullmatch(event):
            raise MedicineValidationError("event 缺失或格式非法")
        _validate_event_detail(payload)
    elif channel == "reminder/triggered":
        reminder_id = payload.get("reminderId")
        if (
            not isinstance(reminder_id, str)
            or not reminder_id.strip()
            or len(reminder_id) > MAX_REMINDER_ID
        ):
            raise MedicineValidationError("reminderId 缺失或非法")
    elif channel == "ack":
        cmd_id = payload.get("cmdId")
        if not isinstance(cmd_id, str) or not ID_RE.fullmatch(cmd_id):
            raise MedicineValidationError("ack.cmdId 缺失或非法")
        result = payload.get("result")
        if not isinstance(result, str) or not 1 <= len(result) <= 32:
            raise MedicineValidationError("ack.result 缺失或非法")


def validate_envelope(
    payload,
    *,
    topic_box_id: str,
    channel: str,
    allowed_box_ids: tuple[str, ...] = (),
) -> MedicineEnvelope:
    """外层/关键标识校验：JSON 对象、schemaVersion、msgId、type、boxId、ts。

    对 reminder/triggered 同时校验 reminderId（回执必需的业务键）。
    任一项失败属于外层无效：调用方应直接丢弃且不回任何回执。
    """
    if not isinstance(payload, dict):
        raise MedicineValidationError("载荷须为 JSON 对象")

    expected_type = CHANNEL_TYPES.get(channel)
    if expected_type is None:
        raise UnknownMessageTypeError("未知频道")

    schema_version = payload.get("schemaVersion")
    if not _is_int(schema_version):
        raise MedicineValidationError("schemaVersion 缺失或类型错误")
    if schema_version != SCHEMA_VERSION:
        raise MedicineValidationError("schemaVersion 不受支持")

    msg_id = payload.get("msgId")
    if not isinstance(msg_id, str) or not ID_RE.fullmatch(msg_id):
        raise MedicineValidationError("msgId 缺失或格式非法")

    msg_type = payload.get("type")
    if (
        not isinstance(msg_type, str)
        or not msg_type
        or len(msg_type) > 64
        or CONTROL_RE.search(msg_type)
    ):
        raise MedicineValidationError("type 缺失或格式非法")
    if msg_type != expected_type:
        raise UnknownMessageTypeError("type 与主题频道不匹配")

    box_id = payload.get("boxId")
    if not isinstance(box_id, str) or not BOX_ID_RE.fullmatch(box_id):
        raise MedicineValidationError("boxId 缺失或格式非法")
    if box_id != topic_box_id:
        raise MedicineValidationError("boxId 与主题不一致")
    if allowed_box_ids and box_id not in allowed_box_ids:
        raise MedicineValidationError("boxId 不在白名单")

    ts = payload.get("ts")
    if (
        not isinstance(ts, str)
        or len(ts) > 40
        or CONTROL_RE.search(ts)
        or parse_utc_timestamp(ts) is None
    ):
        raise MedicineValidationError("ts 缺失或不是合法 UTC 时间戳")

    reminder_id: str | None = None
    if channel == "reminder/triggered":
        raw_reminder_id = payload.get("reminderId")
        if (
            not isinstance(raw_reminder_id, str)
            or not raw_reminder_id.strip()
            or len(raw_reminder_id) > MAX_REMINDER_ID
            or CONTROL_RE.search(raw_reminder_id)
        ):
            raise MedicineValidationError("reminderId 缺失或非法")
        reminder_id = raw_reminder_id

    return MedicineEnvelope(
        topic_box_id=topic_box_id,
        channel=channel,
        msg_type=expected_type,
        msg_id=msg_id,
        box_id=box_id,
        ts=ts,
        reminder_id=reminder_id,
    )


def validate_business_fields(payload: dict, channel: str) -> None:
    """业务字段校验（已知字段范围/类型 + 频道必填项）；失败可回 rejected。"""
    _validate_known_fields(payload)
    _validate_channel_fields(payload, channel)


def validate_message(
    payload,
    *,
    topic_box_id: str,
    channel: str,
    allowed_box_ids: tuple[str, ...] = (),
) -> MedicineMessage:
    """完整校验药盒上报消息（外层 + 业务字段），未知字段忽略。"""
    envelope = validate_envelope(
        payload,
        topic_box_id=topic_box_id,
        channel=channel,
        allowed_box_ids=allowed_box_ids,
    )
    validate_business_fields(payload, channel)
    return MedicineMessage(
        topic_box_id=envelope.topic_box_id,
        channel=envelope.channel,
        msg_type=envelope.msg_type,
        msg_id=envelope.msg_id,
        box_id=envelope.box_id,
        ts=envelope.ts,
        payload=payload,
    )


def render_reminder_text(
    template: str,
    med_name: str | None,
    dose_text: str | None,
) -> str:
    """按模板渲染提醒播报文本；返回清洗后文本（空串表示非法，应回 rejected）。

    - 模板仅支持 {name}/{dose}，未知占位符按字面保留并告警；
    - 缺 name → "该吃药了：{dose}"；缺 dose → "该吃药了：{name}"；
      两者均缺或模板为空 → "该吃药了，请按时服药哦"；
    - 渲染后去除控制字符/换行并 trim，超过 200 字符截断并告警；
    - 本函数不接收脱敏开关：告警日志固定只输出长度/占位符提示，不输出药名原文。
    """
    name = med_name.strip() if isinstance(med_name, str) else ""
    dose = dose_text.strip() if isinstance(dose_text, str) else ""
    template_text = template if isinstance(template, str) else ""

    if not template_text.strip():
        rendered = GENERIC_REMINDER_TEXT
    elif name and dose:
        unsupported = False

        def _replace(match: re.Match) -> str:
            nonlocal unsupported
            key = match.group(1)
            if key == "name":
                return name
            if key == "dose":
                return dose
            unsupported = True
            return match.group(0)

        rendered = PLACEHOLDER_RE.sub(_replace, template_text)
        if unsupported:
            logger.warning("播报模板包含不支持的占位符，已按字面保留")
    elif name:
        rendered = FALLBACK_TEXT_NO_DOSE.replace("{name}", name)
    elif dose:
        rendered = FALLBACK_TEXT_NO_NAME.replace("{dose}", dose)
    else:
        rendered = GENERIC_REMINDER_TEXT

    cleaned = CONTROL_RE.sub(" ", rendered)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    if len(cleaned) > remote.MAX_REMINDER_TEXT:
        logger.warning(
            "药盒提醒播报文本超过 %d 字符（原长度 %d），已截断",
            remote.MAX_REMINDER_TEXT,
            len(cleaned),
        )
        cleaned = cleaned[: remote.MAX_REMINDER_TEXT].rstrip()
    return cleaned


def _new_message_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def build_result_payload(
    box_id: str,
    reminder_id: str,
    result: str,
    message: str,
    *,
    reason: str | None = None,
    now: datetime | None = None,
    msg_id: str | None = None,
) -> dict:
    moment = now or datetime.now(timezone.utc)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "msgId": msg_id or _new_message_id("cmp-res"),
        "type": "reminder.result",
        "boxId": box_id,
        "ts": format_utc(moment),
        "reminderId": reminder_id,
        "result": result,
        "message": message,
    }
    if reason is not None:
        payload["reason"] = reason
    return payload


def build_time_sync_payload(
    box_id: str,
    *,
    now: datetime | None = None,
    msg_id: str | None = None,
    cmd_id: str | None = None,
) -> dict:
    moment = now or datetime.now(timezone.utc)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "msgId": msg_id or _new_message_id("cmp-time"),
        "type": "time.sync",
        "boxId": box_id,
        "ts": format_utc(moment),
        "epochMs": int(moment.timestamp() * 1000),
        "cmdId": cmd_id or _new_message_id("cmd-time"),
        "validUntil": format_utc(
            moment + timedelta(seconds=TIME_SYNC_VALID_UNTIL_SEC)
        ),
    }


# ---------------------------------------------------------------------------
# 离线补传（sync/*）纯函数：校验、载荷构造、事件归一化
# ---------------------------------------------------------------------------
def validate_sync_envelope(
    payload,
    *,
    topic_box_id: str,
    channel: str,
    allowed_box_ids: tuple[str, ...] = (),
) -> MedicineEnvelope:
    """sync/hello、sync/batch 外层/关键标识校验；失败应丢弃且不回 ack。"""
    if not isinstance(payload, dict):
        raise MedicineValidationError("载荷须为 JSON 对象")
    expected_type = SYNC_CHANNEL_TYPES.get(channel)
    if expected_type is None:
        raise UnknownMessageTypeError("未知 sync 频道")
    schema_version = payload.get("schemaVersion")
    if not _is_int(schema_version):
        raise MedicineValidationError("schemaVersion 缺失或类型错误")
    if schema_version != SCHEMA_VERSION:
        raise MedicineValidationError("schemaVersion 不受支持")
    msg_id = payload.get("msgId")
    if not isinstance(msg_id, str) or not ID_RE.fullmatch(msg_id):
        raise MedicineValidationError("msgId 缺失或格式非法")
    msg_type = payload.get("type")
    if (
        not isinstance(msg_type, str)
        or not msg_type
        or len(msg_type) > 64
        or CONTROL_RE.search(msg_type)
    ):
        raise MedicineValidationError("type 缺失或格式非法")
    if msg_type != expected_type:
        raise UnknownMessageTypeError("type 与主题频道不匹配")
    box_id = payload.get("boxId")
    if not isinstance(box_id, str) or not BOX_ID_RE.fullmatch(box_id):
        raise MedicineValidationError("boxId 缺失或格式非法")
    if box_id != topic_box_id:
        raise MedicineValidationError("boxId 与主题不一致")
    if allowed_box_ids and box_id not in allowed_box_ids:
        raise MedicineValidationError("boxId 不在白名单")
    ts = payload.get("ts")
    if (
        not isinstance(ts, str)
        or len(ts) > 40
        or CONTROL_RE.search(ts)
        or parse_utc_timestamp(ts) is None
    ):
        raise MedicineValidationError("ts 缺失或不是合法 UTC 时间戳")
    return MedicineEnvelope(
        topic_box_id=topic_box_id,
        channel=channel,
        msg_type=expected_type,
        msg_id=msg_id,
        box_id=box_id,
        ts=ts,
        reminder_id=None,
    )


def parse_sync_hello(payload: dict) -> dict:
    """校验并归一化 sync/hello 业务字段（外层已校验）。"""
    device_id = payload.get("deviceId")
    if (
        not isinstance(device_id, str)
        or not DEVICE_ID_RE.fullmatch(device_id)
    ):
        raise MedicineValidationError("deviceId 缺失或非法")
    cache = payload.get("cache")
    if not isinstance(cache, dict):
        raise MedicineValidationError("cache 缺失或非法")
    values = {}
    for key in ("fromSeq", "toSeq", "pendingCount"):
        value = cache.get(key)
        if not _is_int(value) or value < 0:
            raise MedicineValidationError(f"cache.{key} 缺失或非法")
        values[key] = value
    if values["fromSeq"] > values["toSeq"]:
        raise MedicineValidationError("cache.fromSeq 大于 toSeq")
    for key in ("oldestTs", "newestTs"):
        if key in cache and cache[key] is not None:
            if (
                not isinstance(cache[key], str)
                or parse_utc_timestamp(cache[key]) is None
            ):
                raise MedicineValidationError(f"cache.{key} 不是合法 UTC 时间戳")
    max_batch = payload.get("maxBatchItems")
    if max_batch is not None:
        if not _is_int(max_batch) or not 1 <= max_batch <= MAX_CATCHUP_MAX_ITEMS:
            raise MedicineValidationError("maxBatchItems 非法")
    max_payload = payload.get("maxPayloadBytes")
    if max_payload is not None:
        if not _is_int(max_payload) or not 1 <= max_payload <= MAX_PAYLOAD_BYTES:
            raise MedicineValidationError("maxPayloadBytes 非法")
    channels = payload.get("channels")
    if channels is not None:
        if not isinstance(channels, list) or any(
            not isinstance(item, str)
            or not item
            or len(item) > 32
            or CONTROL_RE.search(item)
            for item in channels
        ):
            raise MedicineValidationError("channels 非法")
    fw_version = _opt_str(payload, "fwVersion", 32)
    protocol_version = _opt_str(payload, "protocolVersion", 16)
    ts_source = _opt_str(payload, "tsSource", 16)
    if ts_source is not None and ts_source not in ("synced", "unsynced"):
        raise MedicineValidationError("tsSource 非法")
    return {
        "device_id": device_id,
        "from_seq": values["fromSeq"],
        "to_seq": values["toSeq"],
        "pending_count": values["pendingCount"],
        "oldest_ts": cache.get("oldestTs"),
        "newest_ts": cache.get("newestTs"),
        "max_batch_items": max_batch,
        "max_payload_bytes": max_payload,
        "channels": channels or [],
        "fw_version": fw_version,
        "protocol_version": protocol_version,
        "ts_source": ts_source,
    }


def validate_sync_batch_structure(
    payload: dict, *, max_items: int
) -> tuple[dict | None, str | None]:
    """校验 sync/batch 批次结构（允许稀疏 cacheSeq）；返回 (结构, 错误码)。"""
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return None, "invalid_items"
    count = payload.get("count")
    from_seq = payload.get("fromSeq")
    to_seq = payload.get("toSeq")
    if not _is_int(count) or not _is_int(from_seq) or not _is_int(to_seq):
        return None, "invalid_batch_fields"
    if count != len(items):
        return None, "count_mismatch"
    if count < 1 or count > max_items:
        return None, "too_many_items"
    if from_seq < 1 or to_seq < 1 or from_seq > to_seq:
        return None, "invalid_range"
    previous: int | None = None
    for item in items:
        if not isinstance(item, dict):
            return None, "invalid_item"
        cache_seq = item.get("cacheSeq")
        channel = item.get("channel")
        item_payload = item.get("payload")
        if not _is_int(cache_seq) or cache_seq < 1:
            return None, "invalid_cache_seq"
        if previous is not None and cache_seq <= previous:
            return None, "cache_seq_not_increasing"
        previous = cache_seq
        if not isinstance(channel, str) or not channel:
            return None, "invalid_channel"
        if not isinstance(item_payload, dict):
            return None, "invalid_payload"
    if (
        from_seq != items[0]["cacheSeq"]
        or to_seq != items[-1]["cacheSeq"]
    ):
        return None, "range_mismatch"
    return {
        "count": count,
        "from_seq": from_seq,
        "to_seq": to_seq,
        "items": items,
    }, None


def extract_rejected_item_results(
    items, reason: str
) -> list[dict]:
    """从结构非法的批次中提取可报告的 rejected 项（脱敏，仅 ID/序号/状态）。"""
    results: list[dict] = []
    if not isinstance(items, list):
        return results
    for item in items:
        if not isinstance(item, dict):
            continue
        cache_seq = item.get("cacheSeq")
        if not _is_int(cache_seq) or cache_seq < 0:
            continue
        channel = item.get("channel")
        channel_text = (
            CONTROL_RE.sub("", channel)[:32]
            if isinstance(channel, str)
            else ""
        )
        item_payload = item.get("payload")
        raw_msg_id = (
            item_payload.get("msgId")
            if isinstance(item_payload, dict)
            else None
        )
        msg_id = (
            CONTROL_RE.sub("", raw_msg_id)[:MAX_MESSAGE_ID]
            if isinstance(raw_msg_id, str)
            else ""
        )
        results.append(
            {
                "cacheSeq": cache_seq,
                "channel": channel_text,
                "msgId": msg_id,
                "status": "rejected",
                "reason": reason,
            }
        )
    return results


def build_sync_ack_payload(
    box_id: str,
    batch_id: str,
    acked_seq: int,
    *,
    accepted: int = 0,
    duplicate: int = 0,
    conflict: int = 0,
    rejected: int = 0,
    error: int = 0,
    results: list[dict] | None = None,
    next_seq: int | None = None,
    retry_after_ms: int | None = None,
    now: datetime | None = None,
    msg_id: str | None = None,
) -> dict:
    """构造紧凑 sync/ack：results[] 仅列非 accepted 项，全部 accepted 时省略。"""
    moment = now or datetime.now(timezone.utc)
    payload: dict = {
        "schemaVersion": SCHEMA_VERSION,
        "msgId": msg_id or _new_message_id("cmp-syncack"),
        "type": "sync.ack",
        "boxId": box_id,
        "ts": format_utc(moment),
        "batchId": batch_id,
        "ackedSeq": int(acked_seq),
        "acceptedCount": int(accepted),
        "duplicateCount": int(duplicate),
        "conflictCount": int(conflict),
        "rejectedCount": int(rejected),
        "errorCount": int(error),
    }
    if next_seq is not None:
        payload["nextSeq"] = int(next_seq)
    if results:
        payload["results"] = results
    if retry_after_ms is not None and error > 0:
        payload["retryAfterMs"] = int(retry_after_ms)
    return payload


def encode_sync_ack_payload(payload: dict) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def fit_sync_ack_payload(payload: dict) -> bytes | None:
    """确保 sync/ack 序列化后 ≤4096 字节；超限时先省 retryAfterMs 再从尾部截断 results。

    修改传入 payload；返回可发布字节或 None（极端仍超限）。
    """
    data = encode_sync_ack_payload(payload)
    if len(data) <= MAX_PAYLOAD_BYTES:
        return data
    if "retryAfterMs" in payload:
        payload.pop("retryAfterMs", None)
        data = encode_sync_ack_payload(payload)
        if len(data) <= MAX_PAYLOAD_BYTES:
            return data
    results = payload.get("results")
    if isinstance(results, list):
        while results and len(data) > MAX_PAYLOAD_BYTES:
            results.pop()
            if not results:
                payload.pop("results", None)
            data = encode_sync_ack_payload(payload)
        if len(data) <= MAX_PAYLOAD_BYTES:
            return data
    return None


def build_sync_request_payload(
    box_id: str,
    *,
    from_seq: int,
    to_seq: int,
    reason: str = "gap_detected",
    now: datetime | None = None,
    cmd_id: str | None = None,
    msg_id: str | None = None,
) -> dict:
    moment = now or datetime.now(timezone.utc)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "msgId": msg_id or _new_message_id("cmp-syncreq"),
        "type": "sync.request",
        "boxId": box_id,
        "ts": format_utc(moment),
        "cmdId": cmd_id or _new_message_id("cmd-syncreq"),
        "fromSeq": int(from_seq),
        "toSeq": int(to_seq),
        "validUntil": format_utc(
            moment + timedelta(seconds=TIME_SYNC_VALID_UNTIL_SEC)
        ),
        "reason": reason,
    }


def map_event_to_cloud_type(raw_event: str) -> str:
    return EVENT_CLOUD_TYPE_MAP.get(raw_event, "other")


def build_event_input_from_message(
    msg: MedicineMessage,
    *,
    source: str = "box_mqtt",
    cache_seq: int | None = None,
    device_id: str | None = None,
):
    """把已校验的 v1 频道消息归一化为本地 events 行输入（脱敏由存储层负责）。"""
    payload = msg.payload
    ts_source = (
        payload.get("tsSource")
        if payload.get("tsSource") in ("synced", "unsynced")
        else "unsynced"
    )
    if msg.channel == "reminder/triggered":
        raw_event = "reminder.triggered"
        event_type = "reminded"
        detail = {
            "doseText": payload.get("doseText"),
            "reminderId": payload.get("reminderId"),
            "scheduleId": payload.get("scheduleId"),
            "source": payload.get("source"),
            "localAlert": payload.get("localAlert"),
            "rawEvent": raw_event,
            "schemaVersion": payload.get("schemaVersion", 1),
            "tsSource": ts_source,
        }
        if "displayText" in payload:
            detail["displayText"] = payload.get("displayText")
        detail = {key: value for key, value in detail.items() if value is not None}
        reminder_id = payload.get("reminderId")
        schedule_id = payload.get("scheduleId")
    else:
        raw_event = payload.get("event")
        event_type = map_event_to_cloud_type(raw_event)
        base_detail = (
            payload.get("detail")
            if isinstance(payload.get("detail"), dict)
            else {}
        )
        detail = dict(base_detail)
        detail.setdefault("rawEvent", raw_event)
        detail.setdefault("schemaVersion", payload.get("schemaVersion", 1))
        detail.setdefault("tsSource", ts_source)
        raw_reminder = payload.get("reminderId")
        if not isinstance(raw_reminder, str):
            raw_reminder = detail.get("reminderId")
        reminder_id = raw_reminder if isinstance(raw_reminder, str) else None
        raw_schedule = payload.get("scheduleId")
        if not isinstance(raw_schedule, str):
            raw_schedule = detail.get("scheduleId")
        schedule_id = raw_schedule if isinstance(raw_schedule, str) else None
    if cache_seq is not None:
        detail["cacheSeq"] = cache_seq
        detail["catchup"] = True
    if source == "box_catchup":
        raw_channel = "sync.batch"
    elif source == "cloud_sync":
        raw_channel = "cloud"
    else:
        raw_channel = msg.channel
    event_id = payload.get("eventId")
    if not isinstance(event_id, str) or not event_id:
        event_id = None
    med_name = payload.get("medName")
    if not isinstance(med_name, str):
        med_name = None
    raw_version = payload.get("version")
    version = (
        raw_version
        if _is_int(raw_version) and raw_version >= 1
        else 1
    )
    return medicine_store.EventInput(
        box_id=msg.box_id,
        msg_id=msg.msg_id,
        msg_id_synth=0,
        event_id=event_id,
        type=event_type,
        raw_channel=raw_channel,
        raw_event=raw_event,
        ts=msg.ts,
        ts_source=ts_source,
        compartment=payload.get("slot"),
        medicine=med_name,
        detail=detail,
        reminder_id=reminder_id,
        schedule_id=schedule_id,
        seq=payload.get("seq"),
        source=source,
        version=version,
        device_id=device_id,
    )


# ---------------------------------------------------------------------------
# 幂等去重 LRU（64 条 / 10 分钟，仅内存）
# ---------------------------------------------------------------------------
class DedupeCache:
    """按 key 的最近使用去重表：容量上限 + 时间窗口，仅内存不落盘。"""

    def __init__(
        self,
        max_size: int = DEDUPE_CACHE_SIZE,
        window_sec: float = DEDUPE_WINDOW_SEC,
        clock: Callable[[], float] | None = None,
    ):
        self._max_size = max_size
        self._window_sec = window_sec
        self._clock = clock or time.monotonic
        self._entries: dict[str, float] = {}
        self._lock = threading.Lock()

    def _purge_expired_locked(self, now: float) -> None:
        expired = [
            key
            for key, ts in self._entries.items()
            if now - ts > self._window_sec
        ]
        for key in expired:
            del self._entries[key]

    def contains_or_add(self, key: str) -> bool:
        """key 在窗口内已存在返回 True（重复）；否则记录并返回 False。"""
        with self._lock:
            now = self._clock()
            self._purge_expired_locked(now)
            if key in self._entries:
                # LRU：标记为最近使用（不延长窗口）
                self._entries.pop(key)
                self._entries[key] = now
                return True
            self._entries[key] = now
            while len(self._entries) > self._max_size:
                oldest = next(iter(self._entries))
                del self._entries[oldest]
            return False

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked(self._clock())
            return len(self._entries)


# ---------------------------------------------------------------------------
# paho 客户端构造（延迟导入 + 可注入）
# ---------------------------------------------------------------------------
def _import_paho_client():
    """延迟导入 paho-mqtt；仅在药盒 MQTT 启用时调用。"""
    import paho.mqtt.client as mqtt  # noqa: PLC0415

    return mqtt


def create_mqtt_client(config: MedicineConfig, *, paho_loader=None):
    """创建并配置 MQTT 客户端（不发起网络连接，便于离线测试 TLS/参数）。"""
    loader = paho_loader or _import_paho_client
    mqtt = loader()
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=config.client_id,
        protocol=mqtt.MQTTv311,
        clean_session=True,
    )
    client.reconnect_delay_set(
        min_delay=RECONNECT_MIN_DELAY_SEC,
        max_delay=RECONNECT_MAX_DELAY_SEC,
    )
    if config.username:
        client.username_pw_set(config.username, config.password)
    if config.use_tls:
        client.tls_set(
            ca_certs=config.ca_cert,
            certfile=config.client_cert,
            keyfile=config.client_key,
            cert_reqs=ssl.CERT_REQUIRED,
            tls_version=ssl.PROTOCOL_TLS_CLIENT,
        )
        client.tls_insecure_set(False)
    return client


# ---------------------------------------------------------------------------
# 提醒重试条目
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _PendingReminder:
    box_id: str
    reminder_id: str
    text: str
    deadline: float
    token: int
    local: bool = False


def _reason_is_success(reason_code) -> bool:
    """兼容 paho 2.x ReasonCode（.value/.is_failure）与整数 reason code。"""
    value = getattr(reason_code, "value", None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value == 0
    try:
        return int(reason_code) == 0
    except (TypeError, ValueError):
        return bool(reason_code == 0 and not getattr(reason_code, "is_failure", False))


def _reason_value(reason_code) -> int:
    value = getattr(reason_code, "value", None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(reason_code)
    except (TypeError, ValueError):
        return -1


def _publish_rc_ok(rc) -> bool:
    """paho publish 返回的 MQTTMessageInfo.rc 是否成功（0/None 视为成功）。"""
    if rc is None:
        return True
    value = getattr(rc, "value", rc)
    if isinstance(value, int) and not isinstance(value, bool):
        return value == 0
    try:
        return int(value) == 0
    except (TypeError, ValueError):
        return bool(value == 0)


# ---------------------------------------------------------------------------
# 服务实现
# ---------------------------------------------------------------------------
class MedicineMqttService:
    """药盒 MQTT 客户端服务：订阅事件、接入提醒播报、发布回执与 time/sync。"""

    def __init__(
        self,
        config: MedicineConfig,
        controller: remote.RemoteController,
        client,
        *,
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        worker_interval: float | None = None,
        store: medicine_store.MedicineStore | None = None,
        sync_engine=None,
        q25_runtime=None,
    ):
        self.config = config
        self._controller = controller
        self._client = client
        self._store = store
        self._sync_engine = sync_engine
        self._q25 = q25_runtime
        self._claim_lock = threading.Lock()
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or (
            lambda: datetime.now(timezone.utc)
        )
        self._worker_interval = (
            REMINDER_RETRY_INTERVAL_SEC
            if worker_interval is None
            else max(0.01, float(worker_interval))
        )
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._started = False
        self._stopped = False
        self._worker_thread: threading.Thread | None = None
        self._loop_thread: threading.Thread | None = None

        self._connected = False
        self._known_box_ids: set[str] = set(config.box_ids)
        self._synced_box_ids: set[str] = set()
        self._last_time_sync: float | None = None
        self._last_store_maintenance: float | None = self._clock()
        self._throttle: dict[str, float] = {}

        self._pending_retries: list[_PendingReminder] = []
        self._pending_token = 0
        # token -> (boxId, reminderId, accepted_at monotonic)
        # 以每次提交的唯一 token 为键，避免多药盒同 reminderId 相互覆盖/错发回执
        self._pending_accepted: dict[str, tuple[str, str, float]] = {}
        # Q-25 接管态本地提醒待播（无 MQTT 回执；仅更新本地 reminders/events）
        self._pending_local_accepted: dict[str, tuple[str, str, float]] = {}

        self._box_state: dict[str, str] = {}
        self._last_heartbeat_at: dict[str, float] = {}
        self._heartbeat_warned: set[str] = set()

        self._dedupe = DedupeCache(
            DEDUPE_CACHE_SIZE, DEDUPE_WINDOW_SEC, self._clock
        )
        self.stats: dict[str, int] = {
            "received": 0,
            "dropped_invalid": 0,
            "unknown_topic": 0,
            "unknown_types": 0,
            "unknown_events": 0,
            "duplicates": 0,
            "duplicate_results": 0,
            "accepted": 0,
            "played": 0,
            "failed": 0,
            "skipped": 0,
            "rejected": 0,
            "plan_state_ignored": 0,
            "results_published": 0,
            "time_sync_published": 0,
            "store_errors": 0,
            "sync_hello": 0,
            "catchup_batches": 0,
            "catchup_items": 0,
            "catchup_accepted": 0,
            "catchup_duplicate": 0,
            "catchup_conflict": 0,
            "catchup_rejected": 0,
            "catchup_error": 0,
            "catchup_history_reminders": 0,
            "catchup_acks_published": 0,
            "catchup_request_published": 0,
            "box_present_skipped": 0,
            "q25_local_triggers": 0,
            "q25_local_played": 0,
            "q25_local_skipped": 0,
            "q25_local_failed": 0,
            "q25_transitions": 0,
            "q25_invalid_frames": 0,
            "q25_replay_rejected": 0,
            "q25_plan_missing": 0,
        }

        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    # ---- 生命周期 ----
    def start(self) -> None:
        """启动后台网络线程与重试/定时任务线程；重复调用幂等。"""
        with self._lifecycle_lock:
            if self._started or self._stopped:
                return
            self._started = True
        self._stop_event.clear()
        attached = False
        try:
            self._controller.add_announcement_listener(
                self._on_announcement_finished
            )
            self._controller.add_shutdown_listener(self._on_shutdown)
            attached = True
            self._client.connect_async(
                self.config.host,
                self.config.port,
                keepalive=KEEPALIVE_SEC,
            )
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="xiaoyao-medicine-worker",
                daemon=True,
            )
            self._loop_thread = threading.Thread(
                target=self._client_loop,
                name="xiaoyao-medicine-mqtt",
                daemon=True,
            )
            self._worker_thread.start()
            self._loop_thread.start()
        except Exception:
            self._cleanup_after_start_failure(attached)
            raise
        runtime = self._q25
        if runtime is not None:
            try:
                runtime.start()
            except Exception as exc:
                logger.error(
                    "Q-25 分身模式启动失败（%s），已回退 v1.0 基线；"
                    "机器人主程序继续运行",
                    type(exc).__name__,
                )
                try:
                    runtime.stop()
                except Exception:
                    pass
                self._q25 = None

    def _cleanup_after_start_failure(self, attached: bool) -> None:
        with self._lifecycle_lock:
            self._started = False
            self._stopped = True
        self._stop_event.set()
        if self._q25 is not None:
            try:
                self._q25.stop()
            except Exception:
                logger.debug("Q-25 启动失败清理异常", exc_info=True)
        if self._sync_engine is not None:
            try:
                self._sync_engine.stop()
            except Exception:
                logger.debug("药盒 MQTT 启动失败清理云同步线程异常", exc_info=True)
        self._close_store()
        if attached:
            try:
                self._controller.remove_announcement_listener(
                    self._on_announcement_finished
                )
            except Exception:
                logger.exception("移除播报完成监听器失败")
            try:
                self._controller.remove_shutdown_listener(self._on_shutdown)
            except Exception:
                logger.exception("移除关机监听器失败")
        try:
            self._client.disconnect()
        except Exception:
            logger.debug("药盒 MQTT 启动失败清理 disconnect 异常", exc_info=True)

    def stop(self) -> None:
        """停止重试/定时任务、断开连接并限时回收线程；重复调用幂等，不抛异常。"""
        with self._lifecycle_lock:
            if self._stopped:
                self._close_store()
                return
            self._stopped = True
            started = self._started
            self._started = False
        self._stop_event.set()
        budget_deadline = time.monotonic() + SHUTDOWN_TOTAL_BUDGET_SEC
        if self._q25 is not None:
            try:
                self._q25.stop()
            except Exception:
                logger.debug("停止 Q-25 运行时异常", exc_info=True)
        if self._sync_engine is not None:
            remaining_budget = max(0.0, budget_deadline - time.monotonic())
            sync_timeout = min(SYNC_STOP_BUDGET_SEC, remaining_budget)
            try:
                self._sync_engine.stop(timeout=sync_timeout)
            except TypeError:
                # 兼容测试替身/旧实现 stop() 无 timeout 参数
                try:
                    self._sync_engine.stop()
                except Exception:
                    logger.exception("停止云同步线程失败")
            except Exception:
                logger.exception("停止云同步线程失败")
        with self._lock:
            self._pending_retries.clear()
            self._pending_accepted.clear()
            self._pending_local_accepted.clear()
            self._connected = False
        if started:
            try:
                self._controller.remove_announcement_listener(
                    self._on_announcement_finished
                )
            except Exception:
                logger.exception("移除播报完成监听器失败")
            try:
                self._controller.remove_shutdown_listener(self._on_shutdown)
            except Exception:
                logger.exception("移除关机监听器失败")
        try:
            self._client.disconnect()
        except Exception as exc:
            logger.debug("药盒 MQTT disconnect 异常: %s", exc)

        threads_deadline = time.monotonic() + STOP_TIMEOUT_SEC
        for thread, label in (
            (self._loop_thread, "网络线程"),
            (self._worker_thread, "后台任务线程"),
        ):
            if (
                thread is None
                or not thread.is_alive()
                or thread is threading.current_thread()
            ):
                continue
            remaining = min(threads_deadline, budget_deadline) - time.monotonic()
            if remaining <= 0:
                remaining = 0.0
            thread.join(timeout=remaining)
            if thread.is_alive():
                logger.warning(
                    "药盒 MQTT %s未在 %.1f 秒内退出，已分离（daemon）",
                    label,
                    STOP_TIMEOUT_SEC,
                )
        self._close_store()

    def _close_store(self) -> None:
        store = self._store
        if store is None:
            return
        try:
            if not getattr(store, "closed", False):
                store.close()
        except Exception:
            logger.exception("关闭本地存储失败")

    def _subscribe_topics(self) -> list[tuple[str, int]]:
        topics = list(SUBSCRIBE_TOPICS)
        if self._store is not None:
            topics.extend(SYNC_SUBSCRIBE_TOPICS)
        return topics

    def attach_q25(self, runtime) -> None:
        """挂接 Q-25 运行时（须在 start 前调用；仅 start_medicine_service 使用）。"""
        if self._started or self._stopped:
            raise RuntimeError("服务已启动或已停止，无法挂接 Q-25")
        self._q25 = runtime

    @property
    def q25(self):
        return self._q25

    @property
    def started(self) -> bool:
        with self._lifecycle_lock:
            return self._started

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    # ---- 线程入口 ----
    def _client_loop(self) -> None:
        try:
            self._client.loop_forever(retry_first_connection=True)
        except Exception as exc:
            if self._stop_event.is_set():
                logger.debug("药盒 MQTT 网络线程退出: %s", exc)
            else:
                logger.error(
                    "药盒 MQTT 网络线程异常退出: %s；机器人主程序继续运行", exc
                )

    def _worker_loop(self) -> None:
        while not self._stop_event.wait(self._worker_interval):
            try:
                self._tick()
            except Exception:
                logger.exception("药盒 MQTT 后台任务异常")

    def _tick(self) -> None:
        if self._stop_event.is_set():
            return
        if self._controller.shutting_down:
            self._on_shutdown()
            return
        self._process_pending_retries()
        self._maybe_periodic_time_sync()
        self._check_heartbeat_timeouts()
        self._warn_stale_accepted()
        self._maybe_store_maintenance()
        self._poll_q25()

    # ---- Q-25 分身模式（在场检测 + 本地独立提醒） ----
    def _poll_q25(self) -> None:
        runtime = self._q25
        if runtime is None or self._stop_event.is_set():
            return
        try:
            runtime.poll()
        except Exception:
            logger.exception("Q-25 轮询异常（已忽略，不影响主程序）")
        try:
            snapshot = runtime.snapshot()
            machine_stats = snapshot.get("stats", {})
            self.stats["q25_invalid_frames"] = int(
                machine_stats.get("invalid_frames", 0)
            )
            self.stats["q25_replay_rejected"] = int(
                machine_stats.get("replay_rejected", 0)
            )
            self.stats["q25_plan_missing"] = int(
                runtime.stats.get("plan_missing_warnings", 0)
            )
        except Exception:
            logger.debug("同步 Q-25 统计信息异常", exc_info=True)

    def on_q25_presence_change(
        self, box_id: str, old_state: str, new_state: str, reason: str
    ) -> None:
        self._bump("q25_transitions")
        if new_state == medicine_presence.STATE_BOX_PRESENT:
            # 回场恢复静默：取消尚未播报的本地接管提醒（记录 skipped/box_present）
            self._cancel_pending_local_for_box(box_id)

    def is_box_present_silent(self, box_id: str) -> bool:
        runtime = self._q25
        if runtime is None:
            return False
        try:
            return bool(runtime.should_be_silent(box_id))
        except Exception:
            logger.debug("Q-25 在场静默判定异常，按不静默处理", exc_info=True)
            return False

    def _cancel_pending_local_for_box(self, box_id: str) -> None:
        cancelled: list[tuple[str, str]] = []
        with self._lock:
            kept_retries = []
            for item in self._pending_retries:
                if item.local and item.box_id == box_id:
                    cancelled.append((item.box_id, item.reminder_id))
                else:
                    kept_retries.append(item)
            self._pending_retries = kept_retries
            for token, (acc_box, reminder_id, _at) in list(
                self._pending_local_accepted.items()
            ):
                if acc_box == box_id:
                    cancelled.append((acc_box, reminder_id))
                    del self._pending_local_accepted[token]
        for acc_box, reminder_id in cancelled:
            logger.info(
                "药盒回场，取消待播 Q-25 本地提醒（boxId=%s, reminderId=%s）",
                acc_box,
                reminder_id,
            )
            self._send_result(
                acc_box,
                reminder_id,
                "skipped",
                MSG_BOX_PRESENT,
                reason="box_present",
                local=True,
            )

    def handle_local_reminder(
        self, reminder: medicine_q25.LocalReminder
    ) -> bool:
        """Q-25 接管态到点触发：本地 reminders/events 落盘 + 复用播报链路。"""
        if self._stop_event.is_set():
            return False
        if self._q25 is None or self._store is None:
            return False
        box_id = reminder.box_id
        reminder_id = reminder.reminder_id
        trigger_wall = self._wall_clock()
        if trigger_wall.tzinfo is None:
            trigger_wall = trigger_wall.replace(tzinfo=timezone.utc)
        trigger_ts = format_utc(trigger_wall)
        store_ok = True
        with self._claim_lock:
            try:
                existing = self._store.get_reminder(reminder_id)
            except medicine_store.MedicineStoreError:
                self._log_store_error()
                existing = None
                store_ok = False
            if existing is not None:
                # 双端确定性 reminderId 去重：药盒/补传/本地已记录则不重复播报
                return True
            try:
                self._store.record_reminder(
                    box_id,
                    reminder_id=reminder_id,
                    msg_id=reminder.msg_id,
                    schedule_id=reminder.schedule_id,
                    slot=reminder.slot,
                    med_name=reminder.med_name,
                    dose_text=reminder.dose_text,
                    scheduled_ts=reminder.scheduled_ts,
                    triggered_ts=trigger_ts,
                    late_sec=reminder.late_sec,
                    source="local_companion",
                    local_alert=False,
                    historical=False,
                    now=trigger_wall,
                )
                detail = {
                    "reminderId": reminder_id,
                    "scheduleId": reminder.schedule_id,
                    "scheduledTs": reminder.scheduled_ts,
                    "source": "local_companion",
                    "localAlert": False,
                    "rawEvent": "local.reminder",
                    "schemaVersion": SCHEMA_VERSION,
                    "tsSource": "synced",
                    "lateSec": reminder.late_sec,
                }
                if reminder.dose_text is not None:
                    detail["doseText"] = reminder.dose_text
                event_input = medicine_store.EventInput(
                    box_id=box_id,
                    msg_id=reminder.msg_id,
                    msg_id_synth=0,
                    event_id=reminder.event_id,
                    type="reminded",
                    raw_channel="local",
                    raw_event="local.reminder",
                    ts=trigger_ts,
                    ts_source="synced",
                    compartment=reminder.slot,
                    medicine=reminder.med_name,
                    detail=detail,
                    reminder_id=reminder_id,
                    schedule_id=reminder.schedule_id,
                    seq=None,
                    source="local",
                    version=1,
                )
                outcome = self._store.ingest_event(event_input)
                self._notify_sync()
                if outcome.status == "duplicate":
                    logger.info(
                        "Q-25 本地提醒事件已存在，跳过重复播报（boxId=%s, reminderId=%s）",
                        box_id,
                        reminder_id,
                    )
                    self._send_result(
                        box_id,
                        reminder_id,
                        "skipped",
                        MSG_DUPLICATE,
                        reason="duplicate",
                        local=True,
                    )
                    return True
            except medicine_store.MedicineStoreError:
                self._log_store_error()
                store_ok = False
            self._dedupe.contains_or_add(f"rem:{box_id}:{reminder_id}")
            self._dedupe.contains_or_add(f"msg:{box_id}:{reminder.msg_id}")
        text = render_reminder_text(
            self.config.tts_template,
            reminder.med_name,
            reminder.dose_text,
        )
        if not text:
            self._send_result(
                box_id, reminder_id, "rejected", MSG_REJECTED, local=True
            )
            return True
        self._bump("q25_local_triggers")
        logger.info(
            "Q-25 接管态触发本地提醒（boxId=%s, reminderId=%s, scheduleId=%s, "
            "lateSec=%d, 存储=%s）",
            box_id,
            reminder_id,
            reminder.schedule_id,
            reminder.late_sec,
            "ok" if store_ok else "degraded",
        )
        self._submit_reminder(box_id, reminder_id, text, local=True)
        return True

    def _maybe_store_maintenance(self, *, force: bool = False) -> None:
        """低频本地存储维护：保留期清理、WAL checkpoint、积压告警（L3）。"""
        store = self._store
        if store is None or self._stop_event.is_set():
            return
        now = self._clock()
        last = self._last_store_maintenance
        if (
            not force
            and last is not None
            and now - last < STORE_MAINTENANCE_INTERVAL_SEC
        ):
            return
        self._last_store_maintenance = now
        try:
            store.cleanup_retention(sync_enabled=self._sync_engine is not None)
            checkpoint = getattr(store, "wal_checkpoint_truncate", None)
            if callable(checkpoint):
                checkpoint()
            counter = getattr(store, "pending_write_count", None)
            pending = int(counter()) if callable(counter) else 0
        except medicine_store.MedicineStoreError:
            self._log_store_error()
            return
        except Exception:
            logger.debug("本地存储定期维护异常", exc_info=True)
            return
        if pending >= PENDING_BACKLOG_WARN_THRESHOLD:
            self._log_throttled(
                "store_backlog",
                logging.WARNING,
                "本地待同步/未闭环事件积压达 %d 条（阈值 %d），"
                "请检查云端连通性与存储空间",
                pending,
                PENDING_BACKLOG_WARN_THRESHOLD,
            )

    # ---- paho 回调（CallbackAPIVersion.VERSION2） ----
    def _on_connect(
        self, client, userdata, flags, reason_code, properties=None
    ) -> None:
        if not _reason_is_success(reason_code):
            self._log_throttled(
                "connect_reject",
                logging.WARNING,
                "药盒 MQTT 连接被拒绝或认证失败（reason=%s），"
                "将按 1~60 秒退避重试",
                _reason_value(reason_code),
            )
            return
        now = self._clock()
        with self._lock:
            self._connected = True
            self._synced_box_ids = set()
            self._last_time_sync = now
            boxes = sorted(self._known_box_ids)
            self._synced_box_ids.update(boxes)
            self._throttle.pop("disconnect", None)
        logger.info(
            "药盒 MQTT 已连接（%s:%d，%s，clientId=%s）",
            self.config.host,
            self.config.port,
            "TLS" if self.config.use_tls else "明文",
            self.config.client_id,
        )
        try:
            client.subscribe(self._subscribe_topics())
        except Exception as exc:
            logger.warning("药盒 MQTT 订阅主题失败: %s", exc)
        for box_id in boxes:
            self._publish_time_sync(box_id)

    def _on_disconnect(
        self, client, userdata, disconnect_flags, reason_code, properties=None
    ) -> None:
        with self._lock:
            self._connected = False
            self._synced_box_ids = set()
        if self._stop_event.is_set():
            logger.debug("药盒 MQTT 客户端已停止")
            return
        self._log_throttled(
            "disconnect",
            logging.WARNING,
            "药盒 MQTT 连接断开（reason=%s），后台将按 1~60 秒退避自动重连",
            _reason_value(reason_code),
        )

    def _on_message(self, client, userdata, message) -> None:
        try:
            topic = getattr(message, "topic", None)
            raw = getattr(message, "payload", b"")
            retained = bool(getattr(message, "retain", False))
            self._handle_message(topic, raw, retained)
        except Exception:
            logger.exception("处理药盒 MQTT 消息异常")

    def _log_throttled(self, key: str, level: int, msg: str, *args) -> None:
        now = self._clock()
        with self._lock:
            last = self._throttle.get(key)
            if last is not None and now - last < LOG_THROTTLE_SEC:
                return
            self._throttle[key] = now
        logger.log(level, msg, *args)

    def _bump(self, key: str, delta: int = 1) -> None:
        """线程安全地累加统计计数；不得在持有 self._lock 时调用。"""
        with self._lock:
            self.stats[key] = self.stats.get(key, 0) + delta

    # ---- 入站消息处理 ----
    def _handle_message(
        self, topic, raw, retained: bool = False
    ) -> None:
        self._bump("received")
        if not isinstance(topic, str):
            self._bump("unknown_topic")
            logger.warning("忽略药盒 MQTT 消息：主题非字符串")
            return
        parsed = parse_topic(topic)
        if parsed is None:
            self._bump("unknown_topic")
            logger.warning("忽略未知药盒主题（长度 %d）", len(topic))
            return
        topic_box_id, channel = parsed
        if not isinstance(raw, (bytes, bytearray)):
            self._log_dropped(topic_box_id, channel, 0, "payload 类型非法")
            return
        data = bytes(raw)
        size = len(data)
        if size > MAX_PAYLOAD_BYTES:
            self._log_dropped(
                topic_box_id, channel, size, "载荷超过 4096 字节"
            )
            return
        if retained and channel not in RETAINED_CHANNELS:
            self._log_dropped(
                topic_box_id, channel, size, "非 retained 主题收到 retained 消息"
            )
            return
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            self._log_dropped(topic_box_id, channel, size, "UTF-8 解码失败")
            return
        try:
            payload = json.loads(text)
        except ValueError:
            self._log_dropped(topic_box_id, channel, size, "JSON 解析失败")
            return
        if not isinstance(payload, dict):
            self._log_dropped(
                topic_box_id, channel, size, "载荷不是 JSON 对象"
            )
            return

        # 离线补传扩展主题（sync/hello、sync/batch）：需本地存储启用
        if channel in SYNC_CHANNEL_TYPES:
            if self._store is None:
                self._bump("unknown_topic")
                logger.info(
                    "本地存储未启用，忽略药盒 sync 主题（boxId=%s, channel=%s）",
                    topic_box_id,
                    channel,
                )
                return
            self._handle_sync_message(topic_box_id, channel, payload, size)
            return

        # 外层/关键标识校验：非法直接丢弃，不回任何回执
        try:
            envelope = validate_envelope(
                payload,
                topic_box_id=topic_box_id,
                channel=channel,
                allowed_box_ids=self.config.box_ids,
            )
        except UnknownMessageTypeError:
            self._bump("unknown_types")
            logger.info(
                "忽略未知 type 的药盒消息（boxId=%s, channel=%s, 长度=%d）",
                topic_box_id,
                channel,
                size,
            )
            return
        except MedicineValidationError as exc:
            self._log_dropped(topic_box_id, channel, size, exc.reason)
            return

        # 业务字段校验：仅当外层身份合法（含合法 reminderId）时，
        # 提醒消息才回 rejected；其它频道仍按丢弃处理。
        try:
            validate_business_fields(payload, channel)
        except MedicineValidationError as exc:
            if channel == "reminder/triggered":
                self._bump("rejected")
                logger.warning(
                    "拒绝药盒提醒（boxId=%s, msgId=%s, reminderId=%s）：%s",
                    envelope.box_id,
                    envelope.msg_id,
                    envelope.reminder_id,
                    exc.reason,
                )
                self._send_result(
                    envelope.box_id,
                    envelope.reminder_id,
                    "rejected",
                    MSG_REJECTED,
                )
            else:
                self._log_dropped(topic_box_id, channel, size, exc.reason)
            return

        msg = MedicineMessage(
            topic_box_id=envelope.topic_box_id,
            channel=envelope.channel,
            msg_type=envelope.msg_type,
            msg_id=envelope.msg_id,
            box_id=envelope.box_id,
            ts=envelope.ts,
            payload=payload,
        )

        if self._dedupe.contains_or_add(f"msg:{msg.box_id}:{msg.msg_id}"):
            self._bump("duplicates")
            logger.info(
                "忽略重复药盒消息（boxId=%s, type=%s, msgId=%s）",
                msg.box_id,
                msg.msg_type,
                msg.msg_id,
            )
            if msg.channel == "reminder/triggered":
                self._bump("duplicate_results")
                self._send_result(
                    msg.box_id,
                    msg.payload["reminderId"],
                    "duplicate",
                    MSG_DUPLICATE,
                )
            return

        self._remember_box(msg.box_id)

        if channel == "reminder/triggered":
            self._handle_reminder_triggered(msg)
        elif channel == "event":
            self._handle_event(msg)
        elif channel == "status":
            self._handle_status(msg)
        elif channel == "heartbeat":
            self._handle_heartbeat(msg)
        elif channel == "ack":
            self._handle_ack(msg)
        elif channel == "plan/state":
            self._handle_plan_state(msg)

    def _log_dropped(
        self, box_id: str | None, channel: str | None, size: int, reason: str
    ) -> None:
        self._bump("dropped_invalid")
        logger.warning(
            "丢弃无效药盒消息（boxId=%s, channel=%s, 长度=%d）：%s",
            box_id or "-",
            channel or "-",
            size,
            reason,
        )

    def _remember_box(self, box_id: str) -> None:
        publish_now = False
        with self._lock:
            self._known_box_ids.add(box_id)
            if (
                self._connected
                and box_id not in self._synced_box_ids
                and not self._stop_event.is_set()
            ):
                self._synced_box_ids.add(box_id)
                publish_now = True
        if publish_now:
            self._publish_time_sync(box_id)

    # ---- 本地存储/补传（13.10 / 13.12） ----
    def _log_store_error(self) -> None:
        self._bump("store_errors")
        self._log_throttled(
            "store_error",
            logging.WARNING,
            "本地存储读写失败（已降级为 v1 继续播报/回执，不影响主程序）",
        )

    def _notify_sync(self) -> None:
        engine = self._sync_engine
        if engine is None:
            return
        try:
            engine.notify()
        except Exception:
            logger.debug("唤醒云同步线程失败", exc_info=True)

    def _now_utc_str(self) -> str:
        return format_utc(self._wall_clock())

    def _store_realtime_event(self, msg: MedicineMessage) -> None:
        if self._store is None:
            return
        try:
            event_input = build_event_input_from_message(
                msg, source="box_mqtt"
            )
            self._store.ingest_event(event_input)
            self._notify_sync()
        except medicine_store.MedicineStoreError:
            self._log_store_error()

    def _store_realtime_reminder(self, msg: MedicineMessage) -> bool:
        """实时提醒写入本地账本；返回 True 表示跨路径/重启幂等命中（不应再播报）。"""
        if self._store is None:
            return False
        payload = msg.payload
        reminder_id = payload["reminderId"]
        try:
            existing = self._store.get_reminder(reminder_id)
            pre_existing = (
                existing is not None
                and existing.get("box_id") == msg.box_id
            )
            event_input = build_event_input_from_message(
                msg, source="box_mqtt"
            )
            outcome = self._store.ingest_event(event_input)
            self._store.record_reminder(
                msg.box_id,
                reminder_id=reminder_id,
                msg_id=msg.msg_id,
                schedule_id=payload.get("scheduleId"),
                slot=payload.get("slot"),
                med_name=payload.get("medName"),
                dose_text=payload.get("doseText"),
                scheduled_ts=payload.get("scheduledTs"),
                triggered_ts=msg.ts,
                late_sec=payload.get("lateSec"),
                source=payload.get("source"),
                local_alert=payload.get("localAlert"),
                historical=False,
                now=self._wall_clock(),
            )
            if outcome.status == "accepted":
                self._notify_sync()
            is_duplicate = pre_existing or outcome.status in (
                "duplicate",
                "conflict",
            )
            if is_duplicate:
                self._dedupe.contains_or_add(f"msg:{msg.box_id}:{msg.msg_id}")
                self._dedupe.contains_or_add(f"rem:{msg.box_id}:{reminder_id}")
            return is_duplicate
        except medicine_store.MedicineStoreError:
            self._log_store_error()
            return False

    def _store_realtime_status(self, msg: MedicineMessage, state: str) -> None:
        if self._store is None:
            return
        payload = msg.payload
        status_map = {
            "online": "online",
            "offline": "offline",
            "error": "error",
        }
        box_status = status_map.get(state, "unknown")
        mode = "secondary" if state in ("online", "error") else None
        fw_version = payload.get("fwVersion")
        protocol_version = payload.get("protocolVersion")
        ts_source = payload.get("tsSource")
        capabilities = payload.get("capabilities")
        try:
            self._store.ensure_box(
                msg.box_id,
                mode=mode,
                status=box_status,
                fw_version=fw_version if isinstance(fw_version, str) else None,
                protocol_version=(
                    protocol_version
                    if isinstance(protocol_version, str)
                    else None
                ),
                ts_source=(
                    ts_source
                    if ts_source in ("synced", "unsynced")
                    else None
                ),
                capabilities=(
                    capabilities if isinstance(capabilities, dict) else None
                ),
                last_seen_ts=self._now_utc_str(),
            )
        except medicine_store.MedicineStoreError:
            self._log_store_error()

    def _store_realtime_heartbeat(self, msg: MedicineMessage) -> None:
        if self._store is None:
            return
        try:
            self._store.ensure_box(
                msg.box_id,
                status="online",
                last_seen_ts=self._now_utc_str(),
            )
        except medicine_store.MedicineStoreError:
            self._log_store_error()

    def _store_time_sync_ack(self, msg: MedicineMessage, result: str) -> None:
        if self._store is None:
            return
        payload = msg.payload
        ts_source = payload.get("tsSource")
        try:
            self._store.record_time_sync_ack(
                msg.box_id,
                result,
                ts_source=(
                    ts_source
                    if ts_source in ("synced", "unsynced")
                    else None
                ),
                now=self._wall_clock(),
            )
        except medicine_store.MedicineStoreError:
            self._log_store_error()

    # ---- sync/hello、sync/batch 接收处理 ----
    def _handle_sync_message(
        self,
        topic_box_id: str,
        channel: str,
        payload: dict,
        size: int,
    ) -> None:
        try:
            envelope = validate_sync_envelope(
                payload,
                topic_box_id=topic_box_id,
                channel=channel,
                allowed_box_ids=self.config.box_ids,
            )
        except MedicineValidationError as exc:
            self._log_dropped(topic_box_id, channel, size, exc.reason)
            return
        if channel == SYNC_HELLO_CHANNEL:
            self._handle_sync_hello(envelope, payload)
        else:
            self._handle_sync_batch(envelope, payload, size)

    def _handle_sync_hello(
        self, envelope: MedicineEnvelope, payload: dict
    ) -> None:
        box_id = envelope.box_id
        try:
            info = parse_sync_hello(payload)
        except MedicineValidationError as exc:
            logger.warning(
                "丢弃无效 sync/hello（boxId=%s, msgId=%s）：%s",
                box_id,
                envelope.msg_id,
                exc.reason,
            )
            self._bump("dropped_invalid")
            return
        now_dt = self._wall_clock()
        try:
            self._store.ensure_box(
                box_id,
                device_id=info["device_id"],
                mode="secondary",
                status="online",
                fw_version=info["fw_version"],
                protocol_version=info["protocol_version"],
                ts_source=info["ts_source"],
                last_seen_ts=format_utc(now_dt),
            )
            cache_info = {
                "fromSeq": info["from_seq"],
                "toSeq": info["to_seq"],
                "pendingCount": info["pending_count"],
                "oldestTs": info["oldest_ts"],
                "newestTs": info["newest_ts"],
                "maxBatchItems": info["max_batch_items"],
                "maxPayloadBytes": info["max_payload_bytes"],
                "channels": info["channels"],
            }
            self._store.record_box_hello(
                box_id, cache_info, now=now_dt
            )
            state = self._store.get_sync_state(
                f"box:{box_id}", "box_catchup"
            )
        except medicine_store.MedicineStoreError as exc:
            self._bump("dropped_invalid")
            logger.warning(
                "拒绝 sync/hello（boxId=%s）：映射/存储校验失败（%s）",
                box_id,
                exc,
            )
            return
        self._bump("sync_hello")
        logger.info(
            "收到补传握手（boxId=%s, fromSeq=%d, toSeq=%d, pendingCount=%d, "
            "maxBatchItems=%s, channels=%d）",
            box_id,
            info["from_seq"],
            info["to_seq"],
            info["pending_count"],
            info["max_batch_items"],
            len(info["channels"]),
        )
        last_acked = state.get("last_acked_seq") if state else None
        if (
            last_acked is not None
            and info["from_seq"] > last_acked + 1
        ):
            self._publish_sync_request(
                box_id,
                from_seq=last_acked + 1,
                to_seq=info["from_seq"] - 1,
                reason="gap_detected",
            )

    def _publish_sync_request(
        self, box_id: str, *, from_seq: int, to_seq: int, reason: str
    ) -> bool:
        if from_seq > to_seq:
            return False
        payload = build_sync_request_payload(
            box_id,
            from_seq=from_seq,
            to_seq=to_seq,
            reason=reason,
            now=self._wall_clock(),
        )
        ok = self._publish(
            topic_for(box_id, SYNC_REQUEST_CHANNEL),
            payload,
            qos=QOS,
            retain=False,
        )
        if ok:
            self._bump("catchup_request_published")
            logger.info(
                "已向药盒发布 sync/request（boxId=%s, fromSeq=%d, toSeq=%d, reason=%s）",
                box_id,
                from_seq,
                to_seq,
                reason,
            )
        return ok

    def _handle_sync_batch(
        self, envelope: MedicineEnvelope, payload: dict, size: int
    ) -> None:
        box_id = envelope.box_id
        try:
            device_id = payload.get("deviceId")
            if (
                not isinstance(device_id, str)
                or not DEVICE_ID_RE.fullmatch(device_id)
            ):
                raise MedicineValidationError("deviceId 缺失或非法")
            batch_id = payload.get("batchId")
            if not isinstance(batch_id, str) or not ID_RE.fullmatch(batch_id):
                raise MedicineValidationError("batchId 缺失或非法")
        except MedicineValidationError as exc:
            self._log_dropped(box_id, SYNC_BATCH_CHANNEL, size, exc.reason)
            return
        now_dt = self._wall_clock()
        try:
            self._store.ensure_box(
                box_id,
                device_id=device_id,
                mode="secondary",
                status="online",
                last_seen_ts=format_utc(now_dt),
            )
        except medicine_store.MedicineStoreError as exc:
            self._bump("dropped_invalid")
            logger.warning(
                "拒绝补传批次（boxId=%s, batchId=%s）：boxId/deviceId 映射校验失败（%s）",
                box_id,
                batch_id,
                exc,
            )
            return

        max_items = min(
            self.config.catchup_max_items, MAX_CATCHUP_MAX_ITEMS
        )
        structure, error_code = validate_sync_batch_structure(
            payload, max_items=max_items
        )
        if error_code is not None:
            if error_code == "invalid_items":
                self._log_dropped(
                    box_id, SYNC_BATCH_CHANNEL, size, "items 缺失或为空"
                )
                return
            items = payload.get("items")
            results = extract_rejected_item_results(items, error_code)
            rejected_count = len(results)
            if rejected_count == 0:
                count_value = payload.get("count")
                rejected_count = (
                    count_value
                    if _is_int(count_value) and count_value > 0
                    else 1
                )
            from_seq = payload.get("fromSeq")
            ack = build_sync_ack_payload(
                box_id,
                batch_id,
                0,
                rejected=rejected_count,
                results=results,
                next_seq=(
                    from_seq
                    if _is_int(from_seq) and from_seq >= 1
                    else None
                ),
                now=now_dt,
            )
            encoded = fit_sync_ack_payload(ack)
            self._bump("catchup_batches")
            self._bump("catchup_rejected", rejected_count)
            logger.warning(
                "补传批次结构非法，整批 rejected（boxId=%s, batchId=%s, reason=%s）",
                box_id,
                batch_id,
                error_code,
            )
            if encoded is None:
                logger.warning(
                    "结构非法批次的 sync/ack 无法压缩至 %d 字节以内（boxId=%s, batchId=%s）",
                    MAX_PAYLOAD_BYTES,
                    box_id,
                    batch_id,
                )
                return
            self._publish_sync_ack(box_id, ack)
            return

        items = structure["items"]
        counts = {
            "accepted": 0,
            "duplicate": 0,
            "conflict": 0,
            "rejected": 0,
            "error": 0,
        }
        results: list[dict] = []
        first_error_seq: int | None = None
        acked_seq = 0
        self._bump("catchup_batches")
        for item in items:
            cache_seq = item["cacheSeq"]
            channel = item["channel"]
            item_payload = item["payload"]
            status: str
            reason: str | None = None
            if channel not in CATCHUP_ITEM_CHANNELS:
                status = "rejected"
                reason = "unknown_channel"
                self._bump("catchup_rejected")
            else:
                envelope_item: MedicineEnvelope | None = None
                try:
                    envelope_item = validate_envelope(
                        item_payload,
                        topic_box_id=box_id,
                        channel=channel,
                        allowed_box_ids=self.config.box_ids,
                    )
                except UnknownMessageTypeError:
                    status = "rejected"
                    reason = "unknown_type"
                    self._bump("catchup_rejected")
                except MedicineValidationError:
                    status = "rejected"
                    reason = "invalid_envelope"
                    self._bump("catchup_rejected")
                else:
                    try:
                        validate_business_fields(item_payload, channel)
                    except MedicineValidationError:
                        status = "rejected"
                        reason = "invalid_business_fields"
                        self._bump("catchup_rejected")
                    else:
                        if (
                            channel == "event"
                            and item_payload["event"] not in KNOWN_EVENTS
                        ):
                            status = "rejected"
                            reason = "unknown_event"
                            self._bump("catchup_rejected")
                        else:
                            message = MedicineMessage(
                                topic_box_id=box_id,
                                channel=channel,
                                msg_type=envelope_item.msg_type,
                                msg_id=envelope_item.msg_id,
                                box_id=envelope_item.box_id,
                                ts=envelope_item.ts,
                                payload=item_payload,
                            )
                            try:
                                if channel == "event":
                                    event_input = build_event_input_from_message(
                                        message,
                                        source="box_catchup",
                                        cache_seq=cache_seq,
                                        device_id=device_id,
                                    )
                                    outcome = self._store.ingest_event(
                                        event_input
                                    )
                                else:
                                    outcome = self._ingest_catchup_reminder(
                                        message,
                                        cache_seq=cache_seq,
                                        device_id=device_id,
                                    )
                            except medicine_store.MedicineStoreError:
                                status = "error"
                                reason = "store_error"
                                self._bump("catchup_error")
                                self._log_store_error()
                            else:
                                status = outcome.status
                                if status not in ("accepted", "duplicate", "conflict"):
                                    status = "error"
                                    reason = "store_error"
                                    self._bump("catchup_error")
                                else:
                                    self._bump(f"catchup_{status}")
                                    self._dedupe.contains_or_add(
                                        f"msg:{box_id}:{envelope_item.msg_id}"
                                    )
                                    self._notify_sync()
            self._bump("catchup_items")
            if status == "error":
                if first_error_seq is None:
                    first_error_seq = cache_seq
                counts["error"] += 1
            else:
                counts[status] += 1
                if first_error_seq is None:
                    acked_seq = cache_seq
            if status != "accepted":
                raw_msg_id = (
                    item_payload.get("msgId")
                    if isinstance(item_payload, dict)
                    else None
                )
                msg_id_text = (
                    CONTROL_RE.sub("", raw_msg_id)[:MAX_MESSAGE_ID]
                    if isinstance(raw_msg_id, str)
                    else ""
                )
                entry: dict = {
                    "cacheSeq": cache_seq,
                    "channel": CONTROL_RE.sub("", channel)[:32],
                    "msgId": msg_id_text,
                    "status": status,
                }
                if reason is not None:
                    entry["reason"] = reason
                results.append(entry)

        # 先落盘（事件/提醒逐项事务已提交）并记录水位，再发布 ack；
        # ackedSeq=0 表示无推进，不写水位（避免把 NULL 变 0 / 清 last_error）
        if acked_seq > 0:
            try:
                self._store.record_box_catchup_watermark(
                    box_id,
                    acked_seq=acked_seq,
                    now=now_dt,
                )
            except medicine_store.MedicineStoreError:
                self._log_store_error()
                logger.warning(
                    "更新补传确认水位失败（boxId=%s, batchId=%s），本次不发送 sync/ack（药盒将重试）",
                    box_id,
                    batch_id,
                )
                return

        next_seq = (
            first_error_seq
            if first_error_seq is not None
            else acked_seq + 1
        )
        ack = build_sync_ack_payload(
            box_id,
            batch_id,
            acked_seq,
            accepted=counts["accepted"],
            duplicate=counts["duplicate"],
            conflict=counts["conflict"],
            rejected=counts["rejected"],
            error=counts["error"],
            results=results,
            next_seq=next_seq,
            retry_after_ms=(
                CATCHUP_ACK_RETRY_AFTER_MS if counts["error"] else None
            ),
            now=now_dt,
        )
        encoded = fit_sync_ack_payload(ack)
        if encoded is None:
            logger.warning(
                "sync/ack 载荷无法压缩至 %d 字节以内，已跳过发布（boxId=%s, batchId=%s）",
                MAX_PAYLOAD_BYTES,
                box_id,
                batch_id,
            )
            return
        self._publish_sync_ack(box_id, ack)
        if counts["rejected"] or counts["error"]:
            logger.warning(
                "补传批次含未受理项（boxId=%s, batchId=%s, rejected=%d, error=%d）",
                box_id,
                batch_id,
                counts["rejected"],
                counts["error"],
            )
        logger.info(
            "处理补传批次（boxId=%s, batchId=%s, count=%d, ackedSeq=%d, "
            "accepted=%d, duplicate=%d, conflict=%d, rejected=%d, error=%d）",
            box_id,
            batch_id,
            structure["count"],
            acked_seq,
            counts["accepted"],
            counts["duplicate"],
            counts["conflict"],
            counts["rejected"],
            counts["error"],
        )

    def _ingest_catchup_reminder(
        self,
        msg: MedicineMessage,
        *,
        cache_seq: int,
        device_id: str,
    ):
        payload = msg.payload
        event_input = build_event_input_from_message(
            msg,
            source="box_catchup",
            cache_seq=cache_seq,
            device_id=device_id,
        )
        outcome = self._store.ingest_event(event_input)
        # 历史提醒仅入库（events + reminders 历史记录），不播报、不发布回执
        self._store.record_reminder(
            msg.box_id,
            reminder_id=payload["reminderId"],
            msg_id=msg.msg_id,
            schedule_id=payload.get("scheduleId"),
            slot=payload.get("slot"),
            med_name=payload.get("medName"),
            dose_text=payload.get("doseText"),
            scheduled_ts=payload.get("scheduledTs"),
            triggered_ts=msg.ts,
            late_sec=payload.get("lateSec"),
            source=payload.get("source"),
            local_alert=payload.get("localAlert"),
            historical=True,
            now=self._wall_clock(),
        )
        self._bump("catchup_history_reminders")
        # 写入内存去重加速后续实时/重投命中（跨路径不重复播报）
        self._dedupe.contains_or_add(f"msg:{msg.box_id}:{msg.msg_id}")
        self._dedupe.contains_or_add(f"rem:{msg.box_id}:{payload['reminderId']}")
        return outcome

    def _publish_sync_ack(self, box_id: str, payload: dict) -> bool:
        ok = self._publish(
            topic_for(box_id, SYNC_ACK_CHANNEL),
            payload,
            qos=QOS,
            retain=False,
        )
        if ok:
            self._bump("catchup_acks_published")
        return ok

    # ---- 各频道处理 ----
    def _handle_reminder_triggered(self, msg: MedicineMessage) -> None:
        payload = msg.payload
        reminder_id = payload["reminderId"]
        med_name = payload.get("medName")
        dose_text = payload.get("doseText")
        text = render_reminder_text(
            self.config.tts_template,
            med_name,
            dose_text,
        )
        if not text:
            self._bump("rejected")
            logger.warning(
                "药盒提醒渲染结果无效（boxId=%s, msgId=%s, reminderId=%s）",
                msg.box_id,
                msg.msg_id,
                reminder_id,
            )
            self._send_result(
                msg.box_id, reminder_id, "rejected", MSG_REJECTED
            )
            return

        # Q-25 分身模式：药盒在场时 companion 完全静默（不播报、不独立提醒），
        # 回执 skipped(reason="box_present")（v1.x 演进扩展，不破坏 v1.0 枚举）。
        if self.is_box_present_silent(msg.box_id):
            self._store_realtime_reminder(msg)
            self._bump("skipped")
            self._bump("box_present_skipped")
            logger.info(
                "药盒在场，Q-25 静默跳过提醒（boxId=%s, msgId=%s, reminderId=%s）",
                msg.box_id,
                msg.msg_id,
                reminder_id,
            )
            self._send_result(
                msg.box_id,
                reminder_id,
                "skipped",
                MSG_BOX_PRESENT,
                reason="box_present",
            )
            return

        if self._dedupe.contains_or_add(f"rem:{msg.box_id}:{reminder_id}"):
            self._bump("duplicates")
            self._bump("duplicate_results")
            logger.info(
                "忽略重复药盒提醒（boxId=%s, msgId=%s, reminderId=%s）",
                msg.box_id,
                msg.msg_id,
                reminder_id,
            )
            self._send_result(
                msg.box_id, reminder_id, "duplicate", MSG_DUPLICATE
            )
            return

        if self.config.log_redact:
            logger.info(
                "收到药盒提醒（boxId=%s, msgId=%s, reminderId=%s, 文本长度=%d）",
                msg.box_id,
                msg.msg_id,
                reminder_id,
                len(text),
            )
        else:
            logger.info(
                "收到药盒提醒（boxId=%s, msgId=%s, reminderId=%s, text=%s）",
                msg.box_id,
                msg.msg_id,
                reminder_id,
                text,
            )
        if self._store_realtime_reminder(msg):
            self._bump("duplicates")
            self._bump("duplicate_results")
            logger.info(
                "忽略重复药盒提醒（存储幂等命中；boxId=%s, msgId=%s, reminderId=%s）",
                msg.box_id,
                msg.msg_id,
                reminder_id,
            )
            self._send_result(
                msg.box_id, reminder_id, "duplicate", MSG_DUPLICATE
            )
            return
        self._submit_reminder(msg.box_id, reminder_id, text)

    def _handle_event(self, msg: MedicineMessage) -> None:
        payload = msg.payload
        event = payload["event"]
        self._store_realtime_event(msg)
        if event not in KNOWN_EVENTS:
            self._bump("unknown_events")
            if self.config.log_redact:
                logger.info(
                    "忽略未知药盒事件（boxId=%s, msgId=%s, event 长度=%d）",
                    msg.box_id,
                    msg.msg_id,
                    len(event),
                )
            else:
                logger.info(
                    "忽略未知药盒事件（boxId=%s, msgId=%s, event=%s）",
                    msg.box_id,
                    msg.msg_id,
                    event,
                )
            return
        extras = []
        if "slot" in payload:
            extras.append(f"slot={payload['slot']}")
        if "batteryPercent" in payload:
            extras.append(f"batteryPercent={payload['batteryPercent']}")
        if "reminderId" in payload:
            extras.append(f"reminderId={payload['reminderId']}")
        suffix = ("，" + ", ".join(extras)) if extras else ""
        logger.info(
            "收到药盒事件（boxId=%s, msgId=%s, event=%s%s）",
            msg.box_id,
            msg.msg_id,
            event,
            suffix,
        )

    def _handle_status(self, msg: MedicineMessage) -> None:
        payload = msg.payload
        state = payload["state"]
        now = self._clock()
        with self._lock:
            if state == "online":
                self._box_state[msg.box_id] = "online"
                self._last_heartbeat_at.setdefault(msg.box_id, now)
                self._heartbeat_warned.discard(msg.box_id)
            elif state == "offline":
                self._box_state.pop(msg.box_id, None)
                self._last_heartbeat_at.pop(msg.box_id, None)
                self._heartbeat_warned.discard(msg.box_id)
            elif state == "error":
                self._box_state[msg.box_id] = "error"
        if state in STATUS_STATES:
            extras = []
            if payload.get("reason") == "lwt":
                extras.append("reason=lwt")
            if "batteryPercent" in payload:
                extras.append(f"batteryPercent={payload['batteryPercent']}")
            if "planVersion" in payload:
                extras.append(f"planVersion={payload['planVersion']}")
            if "tsSource" in payload:
                extras.append(f"tsSource={payload['tsSource']}")
            suffix = ("，" + ", ".join(extras)) if extras else ""
            logger.info(
                "收到药盒状态（boxId=%s, msgId=%s, state=%s%s）",
                msg.box_id,
                msg.msg_id,
                state,
                suffix,
            )
        else:
            logger.info(
                "收到药盒状态（boxId=%s, msgId=%s, state=未知（%d 字符））",
                msg.box_id,
                msg.msg_id,
                len(state),
            )
        protocol_version = payload.get("protocolVersion")
        if protocol_version is not None and protocol_version != "1":
            logger.warning(
                "药盒协议版本不匹配（boxId=%s, protocolVersion=%s，期望 1）",
                msg.box_id,
                protocol_version,
            )
        self._store_realtime_status(msg, state)

    def _handle_heartbeat(self, msg: MedicineMessage) -> None:
        now = self._clock()
        with self._lock:
            self._last_heartbeat_at[msg.box_id] = now
            self._heartbeat_warned.discard(msg.box_id)
        payload = msg.payload
        logger.debug(
            "收到药盒心跳（boxId=%s, uptimeSec=%s, batteryPercent=%s, "
            "rssiDbm=%s, tsSource=%s）",
            msg.box_id,
            payload.get("uptimeSec"),
            payload.get("batteryPercent"),
            payload.get("rssiDbm"),
            payload.get("tsSource", "-"),
        )
        self._store_realtime_heartbeat(msg)

    def _handle_ack(self, msg: MedicineMessage) -> None:
        payload = msg.payload
        cmd_id = payload["cmdId"]
        result = payload["result"]
        key = f"ack:{msg.box_id}:{cmd_id}"
        if self._dedupe.contains_or_add(key):
            self._bump("duplicates")
            logger.info(
                "忽略重复药盒 ack（boxId=%s, cmdId=%s）",
                msg.box_id,
                cmd_id,
            )
            return
        result_desc = (
            result if result in ACK_RESULTS else f"未知（{len(result)} 字符）"
        )
        logger.info(
            "收到药盒 ack（boxId=%s, msgId=%s, cmdId=%s, result=%s）",
            msg.box_id,
            msg.msg_id,
            cmd_id,
            result_desc,
        )
        if payload.get("cmd") == "time.sync":
            self._store_time_sync_ack(msg, result)

    def _handle_plan_state(self, msg: MedicineMessage) -> None:
        self._bump("plan_state_ignored")
        payload = msg.payload
        extras = []
        if "planVersion" in payload:
            extras.append(f"planVersion={payload['planVersion']}")
        if "scheduleCount" in payload:
            extras.append(f"scheduleCount={payload['scheduleCount']}")
        suffix = ("，" + ", ".join(extras)) if extras else ""
        logger.info(
            "收到药盒 plan/state（保留未启用，已忽略；boxId=%s, msgId=%s%s）",
            msg.box_id,
            msg.msg_id,
            suffix,
        )

    # ---- 提醒提交 / 重试 / 完成回执 ----
    def _priority_failure(self) -> str | None:
        """收到/重试提醒时的判定优先级（澄清 L-4）：
        shutting_down > listening_mode > no_speaker > 忙碌有限重试。
        """
        if self._controller.shutting_down:
            return "shutting_down"
        if self._controller.mode == "listening":
            return "listening"
        if not self._controller.speaker_available():
            return "no_speaker"
        return None

    def _submit_reminder(
        self, box_id: str, reminder_id: str, text: str, *, local: bool = False
    ) -> None:
        if self._stop_event.is_set():
            return
        priority = self._priority_failure()
        if priority is not None:
            self._send_terminal_failure(
                priority, box_id, reminder_id, local=local
            )
            return
        token = uuid.uuid4().hex
        try:
            self._controller.submit_medicine_reminder(
                text, reminder_id, token=token
            )
        except remote.RemoteApiError as exc:
            outcome = self._classify_submit_error(exc)
            if outcome == "busy":
                if self.config.reminder_ttl_sec <= 0:
                    self._bump("skipped")
                    logger.info(
                        "设备正忙且不重试，跳过提醒（boxId=%s, reminderId=%s, local=%s）",
                        box_id,
                        reminder_id,
                        bool(local),
                    )
                    self._send_result(
                        box_id,
                        reminder_id,
                        "skipped",
                        MSG_BUSY_TIMEOUT,
                        reason="busy_timeout",
                        local=local,
                    )
                else:
                    self._schedule_retry(
                        box_id, reminder_id, text, local=local
                    )
            else:
                self._send_terminal_failure(
                    outcome, box_id, reminder_id, local=local
                )
        except Exception:
            logger.exception(
                "提交提醒播报异常（boxId=%s, reminderId=%s, local=%s）",
                box_id,
                reminder_id,
                bool(local),
            )
            self._bump("rejected")
            self._send_result(
                box_id, reminder_id, "rejected", MSG_REJECTED, local=local
            )
        else:
            self._register_accepted(
                box_id, reminder_id, token, local=local
            )
            self._bump("accepted")
            logger.info(
                "提醒已受理（boxId=%s, reminderId=%s, local=%s）",
                box_id,
                reminder_id,
                bool(local),
            )
            self._send_result(
                box_id,
                reminder_id,
                "accepted",
                MSG_ACCEPTED,
                local=local,
            )

    def _classify_submit_error(self, exc: remote.RemoteApiError) -> str:
        if exc.status == 400:
            return "invalid"
        if exc.status == 503:
            return "no_speaker"
        if exc.status == 409:
            if (
                self._controller.shutting_down
                or exc.message == remote.SHUTDOWN_BUSY_MESSAGE
            ):
                return "shutting_down"
            if self._controller.mode == "listening":
                return "listening"
            return "busy"
        return "error"

    def _send_terminal_failure(
        self,
        outcome: str,
        box_id: str,
        reminder_id: str,
        *,
        local: bool = False,
    ) -> None:
        if outcome == "listening":
            self._bump("skipped")
            logger.info(
                "监听模式不支持播报，跳过提醒（boxId=%s, reminderId=%s, local=%s）",
                box_id,
                reminder_id,
                bool(local),
            )
            self._send_result(
                box_id,
                reminder_id,
                "skipped",
                MSG_LISTENING_MODE,
                reason="listening_mode",
                local=local,
            )
        elif outcome == "no_speaker":
            self._bump("skipped")
            logger.info(
                "语音播报不可用，跳过提醒（boxId=%s, reminderId=%s, local=%s）",
                box_id,
                reminder_id,
                bool(local),
            )
            self._send_result(
                box_id,
                reminder_id,
                "skipped",
                MSG_NO_SPEAKER,
                reason="no_speaker",
                local=local,
            )
        elif outcome == "shutting_down":
            self._bump("skipped")
            logger.info(
                "设备关机中，跳过提醒（boxId=%s, reminderId=%s, local=%s）",
                box_id,
                reminder_id,
                bool(local),
            )
            self._send_result(
                box_id,
                reminder_id,
                "skipped",
                MSG_SHUTTING_DOWN,
                reason="shutting_down",
                local=local,
            )
        else:
            self._bump("rejected")
            logger.warning(
                "提醒受理失败（boxId=%s, reminderId=%s, outcome=%s, local=%s）",
                box_id,
                reminder_id,
                outcome,
                bool(local),
            )
            self._send_result(
                box_id, reminder_id, "rejected", MSG_REJECTED, local=local
            )

    def _schedule_retry(
        self,
        box_id: str,
        reminder_id: str,
        text: str,
        *,
        local: bool = False,
    ) -> None:
        now = self._clock()
        deadline = now + self.config.reminder_ttl_sec
        with self._lock:
            self._pending_token += 1
            token = self._pending_token
            self._pending_retries.append(
                _PendingReminder(
                    box_id=box_id,
                    reminder_id=reminder_id,
                    text=text,
                    deadline=deadline,
                    token=token,
                    local=local,
                )
            )
        logger.info(
            "设备正忙，提醒进入有限重试（boxId=%s, reminderId=%s, TTL=%.0fs, local=%s）",
            box_id,
            reminder_id,
            self.config.reminder_ttl_sec,
            bool(local),
        )

    def _register_accepted(
        self,
        box_id: str,
        reminder_id: str,
        token: str,
        *,
        local: bool = False,
    ) -> None:
        with self._lock:
            target = (
                self._pending_local_accepted if local else self._pending_accepted
            )
            target[token] = (
                box_id,
                reminder_id,
                self._clock(),
            )

    def _process_pending_retries(self) -> None:
        """重试等待中的药盒提醒（约 0.5s 一次；可被单测用假时钟直接驱动）。"""
        if self._stop_event.is_set():
            return
        if self._controller.shutting_down:
            self._on_shutdown()
            return
        with self._lock:
            snapshot = list(self._pending_retries)
        if not snapshot:
            return

        kept: list[_PendingReminder] = []
        for item in snapshot:
            if self._stop_event.is_set():
                break
            priority = self._priority_failure()
            if priority is not None:
                self._send_terminal_failure(
                    priority,
                    item.box_id,
                    item.reminder_id,
                    local=item.local,
                )
                continue
            token = uuid.uuid4().hex
            try:
                self._controller.submit_medicine_reminder(
                    item.text, item.reminder_id, token=token
                )
            except remote.RemoteApiError as exc:
                outcome = self._classify_submit_error(exc)
                if outcome == "busy":
                    if self._clock() >= item.deadline:
                        self._bump("skipped")
                        logger.info(
                            "提醒等待超时未播报（boxId=%s, reminderId=%s, local=%s）",
                            item.box_id,
                            item.reminder_id,
                            bool(item.local),
                        )
                        self._send_result(
                            item.box_id,
                            item.reminder_id,
                            "skipped",
                            MSG_BUSY_TIMEOUT,
                            reason="busy_timeout",
                            local=item.local,
                        )
                    else:
                        kept.append(item)
                else:
                    self._send_terminal_failure(
                        outcome,
                        item.box_id,
                        item.reminder_id,
                        local=item.local,
                    )
            except Exception:
                logger.exception(
                    "重试提交提醒异常（boxId=%s, reminderId=%s, local=%s）",
                    item.box_id,
                    item.reminder_id,
                    bool(item.local),
                )
                if self._clock() >= item.deadline:
                    self._bump("skipped")
                    self._send_result(
                        item.box_id,
                        item.reminder_id,
                        "skipped",
                        MSG_BUSY_TIMEOUT,
                        reason="busy_timeout",
                        local=item.local,
                    )
                else:
                    kept.append(item)
            else:
                self._register_accepted(
                    item.box_id,
                    item.reminder_id,
                    token,
                    local=item.local,
                )
                self._bump("accepted")
                logger.info(
                    "提醒已受理（补播；boxId=%s, reminderId=%s, local=%s）",
                    item.box_id,
                    item.reminder_id,
                    bool(item.local),
                )
                self._send_result(
                    item.box_id,
                    item.reminder_id,
                    "accepted",
                    MSG_ACCEPTED,
                    local=item.local,
                )

        with self._lock:
            if self._stop_event.is_set():
                return
            current = {
                item.token: item for item in self._pending_retries
            }
            for item in snapshot:
                current.pop(item.token, None)
            for item in kept:
                current[item.token] = item
            self._pending_retries = list(current.values())

    def _on_announcement_finished(
        self,
        reminder_id: str | None,
        ok: bool,
        token: str | None = None,
    ) -> None:
        if reminder_id is None or not isinstance(reminder_id, str):
            return
        if not isinstance(token, str) or not token:
            # 仅药盒内部提交携带 token；HTTP play_reminder 等无 token，不匹配待回执
            return
        local_entry = None
        entry = None
        with self._lock:
            local_candidate = self._pending_local_accepted.get(token)
            if local_candidate is not None and local_candidate[1] == reminder_id:
                local_entry = self._pending_local_accepted.pop(token, None)
            else:
                candidate = self._pending_accepted.get(token)
                if candidate is not None and candidate[1] == reminder_id:
                    entry = self._pending_accepted.pop(token, None)
        if local_entry is not None:
            box_id, _entry_reminder_id, _accepted_at = local_entry
            logger.info(
                "Q-25 本地提醒播报结束（boxId=%s, reminderId=%s, ok=%s）",
                box_id,
                reminder_id,
                bool(ok),
            )
            if ok:
                self._bump("played")
                self._send_result(
                    box_id, reminder_id, "played", MSG_PLAYED, local=True
                )
            elif self._controller.shutting_down:
                self._bump("skipped")
                self._send_result(
                    box_id,
                    reminder_id,
                    "skipped",
                    MSG_SHUTTING_DOWN,
                    reason="shutting_down",
                    local=True,
                )
            else:
                self._bump("failed")
                self._send_result(
                    box_id,
                    reminder_id,
                    "failed",
                    MSG_PLAYBACK_FAILED,
                    local=True,
                )
            return
        if entry is None:
            return
        box_id, _entry_reminder_id, _accepted_at = entry
        logger.info(
            "药盒提醒播报结束（boxId=%s, reminderId=%s, ok=%s）",
            box_id,
            reminder_id,
            bool(ok),
        )
        if not self.config.played_receipt:
            return
        if ok:
            # 仅正常完成播报才回 played
            self._bump("played")
            self._send_result(box_id, reminder_id, "played", MSG_PLAYED)
        elif self._controller.shutting_down:
            self._bump("skipped")
            self._send_result(
                box_id,
                reminder_id,
                "skipped",
                MSG_SHUTTING_DOWN,
                reason="shutting_down",
            )
        else:
            # 播报异常或被取消：回 failed，绝不发 played（澄清 M-2）
            self._bump("failed")
            self._send_result(
                box_id,
                reminder_id,
                "failed",
                MSG_PLAYBACK_FAILED,
            )

    def _on_shutdown(self) -> None:
        """关机受理回调：清空待播重试/待播条目并回 skipped(shutting_down)。"""
        with self._lock:
            retries = list(self._pending_retries)
            self._pending_retries.clear()
            accepted = list(self._pending_accepted.items())
            self._pending_accepted.clear()
            local_accepted = list(self._pending_local_accepted.items())
            self._pending_local_accepted.clear()
        for item in retries:
            self._bump("skipped")
            logger.info(
                "设备关机，跳过等待中的提醒（boxId=%s, reminderId=%s, local=%s）",
                item.box_id,
                item.reminder_id,
                bool(item.local),
            )
            self._send_result(
                item.box_id,
                item.reminder_id,
                "skipped",
                MSG_SHUTTING_DOWN,
                reason="shutting_down",
                local=item.local,
            )
        for _token, (box_id, reminder_id, _accepted_at) in accepted:
            self._bump("skipped")
            logger.info(
                "设备关机，取消待播药盒提醒（boxId=%s, reminderId=%s）",
                box_id,
                reminder_id,
            )
            self._send_result(
                box_id,
                reminder_id,
                "skipped",
                MSG_SHUTTING_DOWN,
                reason="shutting_down",
            )
        for _token, (box_id, reminder_id, _accepted_at) in local_accepted:
            self._bump("skipped")
            logger.info(
                "设备关机，取消待播 Q-25 本地提醒（boxId=%s, reminderId=%s）",
                box_id,
                reminder_id,
            )
            self._send_result(
                box_id,
                reminder_id,
                "skipped",
                MSG_SHUTTING_DOWN,
                reason="shutting_down",
                local=True,
            )

    # ---- time/sync ----
    def _publish_time_sync(self, box_id: str) -> bool:
        if self._stop_event.is_set():
            return False
        moment = self._wall_clock()
        payload = build_time_sync_payload(box_id, now=moment)
        ok = self._publish(
            topic_for(box_id, "time/sync"),
            payload,
            qos=QOS,
            retain=False,
        )
        if ok:
            self._bump("time_sync_published")
            logger.info("已向药盒发布 time/sync（boxId=%s）", box_id)
            if self._store is not None:
                try:
                    self._store.record_time_sync_sent(
                        box_id, payload["ts"], now=moment
                    )
                except medicine_store.MedicineStoreError:
                    self._log_store_error()
        return ok

    def _maybe_periodic_time_sync(self) -> None:
        interval = self.config.time_sync_interval_sec
        if interval <= 0:
            return
        if not self.connected:
            return
        now = self._clock()
        with self._lock:
            last = self._last_time_sync
            if last is not None and now - last < interval:
                return
            self._last_time_sync = now
            boxes = sorted(self._known_box_ids)
            self._synced_box_ids.update(boxes)
        for box_id in boxes:
            self._publish_time_sync(box_id)

    # ---- 回执发布 ----
    def _send_result(
        self,
        box_id: str,
        reminder_id: str,
        result: str,
        message: str,
        *,
        reason: str | None = None,
        local: bool = False,
    ) -> None:
        if local:
            # Q-25 接管态本地提醒：不产生 MQTT reminder/result 回执，仅本地闭环记录
            if self._store is not None:
                try:
                    self._store.update_reminder_result(
                        box_id,
                        reminder_id,
                        result,
                        reason=reason,
                        result_msg_id=None,
                        now=self._wall_clock(),
                    )
                except medicine_store.MedicineStoreError:
                    self._log_store_error()
            if result == "played":
                self._bump("q25_local_played")
            elif result == "skipped":
                self._bump("q25_local_skipped")
            elif result == "failed":
                self._bump("q25_local_failed")
            return
        payload = build_result_payload(
            box_id,
            reminder_id,
            result,
            message,
            reason=reason,
            now=self._wall_clock(),
        )
        if self._store is not None:
            try:
                self._store.update_reminder_result(
                    box_id,
                    reminder_id,
                    result,
                    reason=reason,
                    result_msg_id=payload.get("msgId"),
                    now=self._wall_clock(),
                )
            except medicine_store.MedicineStoreError:
                self._log_store_error()
        if self._publish(
            topic_for(box_id, "reminder/result"),
            payload,
            qos=QOS,
            retain=False,
        ):
            self._bump("results_published")

    def _publish(
        self, topic: str, payload: dict, *, qos: int, retain: bool
    ) -> bool:
        if not self.connected:
            logger.debug(
                "药盒 MQTT 未连接，跳过发布（channel=%s）",
                "/".join(topic.split("/")[3:]),
            )
            return False
        try:
            data = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            if len(data) > MAX_PAYLOAD_BYTES:
                logger.warning(
                    "药盒 MQTT 发布载荷超过 %d 字节，已跳过",
                    MAX_PAYLOAD_BYTES,
                )
                return False
            info = self._client.publish(
                topic, payload=data, qos=qos, retain=retain
            )
            rc = getattr(info, "rc", 0)
            if not _publish_rc_ok(rc):
                logger.warning(
                    "药盒 MQTT 发布未成功（topic=%s, rc=%s）",
                    topic,
                    rc,
                )
                return False
            return True
        except Exception as exc:
            logger.warning("药盒 MQTT 发布失败（topic=%s）: %s", topic, exc)
            return False

    # ---- 告警/清理 ----
    def _check_heartbeat_timeouts(self) -> None:
        now = self._clock()
        to_warn: list[str] = []
        with self._lock:
            for box_id, state in self._box_state.items():
                if state != "online":
                    continue
                last = self._last_heartbeat_at.get(box_id)
                if (
                    last is not None
                    and now - last > HEARTBEAT_TIMEOUT_SEC
                    and box_id not in self._heartbeat_warned
                ):
                    self._heartbeat_warned.add(box_id)
                    to_warn.append(box_id)
        for box_id in to_warn:
            logger.warning(
                "药盒心跳超时（boxId=%s，超过 %.0f 秒未收到心跳；"
                "不自动判离线，以 LWT/status 为准）",
                box_id,
                HEARTBEAT_TIMEOUT_SEC,
            )

    def _warn_stale_accepted(self) -> None:
        now = self._clock()
        stale: list[tuple[str, str]] = []
        stale_local: list[tuple[str, str]] = []
        with self._lock:
            for token, (box_id, reminder_id, accepted_at) in list(
                self._pending_accepted.items()
            ):
                if now - accepted_at > ACCEPTED_STALE_WARN_SEC:
                    stale.append((box_id, reminder_id))
                    del self._pending_accepted[token]
            for token, (box_id, reminder_id, accepted_at) in list(
                self._pending_local_accepted.items()
            ):
                if now - accepted_at > ACCEPTED_STALE_WARN_SEC:
                    stale_local.append((box_id, reminder_id))
                    del self._pending_local_accepted[token]
        for box_id, reminder_id in stale:
            logger.warning(
                "药盒提醒已受理但超过 %.0f 秒未收到播报完成回调"
                "（boxId=%s, reminderId=%s）",
                ACCEPTED_STALE_WARN_SEC,
                box_id,
                reminder_id,
            )
        for box_id, reminder_id in stale_local:
            logger.warning(
                "Q-25 本地提醒已受理但超过 %.0f 秒未收到播报完成回调"
                "（boxId=%s, reminderId=%s）",
                ACCEPTED_STALE_WARN_SEC,
                box_id,
                reminder_id,
            )


def start_medicine_service(
    controller: remote.RemoteController,
    environ=None,
    *,
    paho_loader=None,
    client_factory=None,
    clock: Callable[[], float] | None = None,
    wall_clock: Callable[[], datetime] | None = None,
    worker_interval: float | None = None,
    q25_scanner_factory=None,
) -> MedicineMqttService | None:
    """按环境变量启动药盒 MQTT 服务；默认关闭/任何失败只记日志并返回 None。"""
    env = os.environ if environ is None else environ

    def _flag(env_map, name: str) -> bool:
        raw = env_map.get(name)
        return isinstance(raw, str) and raw.strip() == "1"

    config = load_medicine_config(environ)
    if config is None:
        if _flag(env, medicine_store.STORE_ENABLE_ENV) or _flag(
            env, SYNC_ENABLE_ENV
        ):
            logger.warning(
                "药盒 MQTT 未启用，%s/%s 已忽略（保持 v1 行为）",
                medicine_store.STORE_ENABLE_ENV,
                SYNC_ENABLE_ENV,
            )
        if _flag(env, medicine_presence.Q25_ENABLE_ENV):
            logger.warning(
                "药盒 MQTT 未启用，%s 已忽略（Q-25 保持关闭）",
                medicine_presence.Q25_ENABLE_ENV,
            )
        return None
    if not config.use_tls:
        logger.warning(
            "药盒 MQTT 已禁用 TLS（%s=0，明文端口 %d）：仅限可信局域网"
            "临时联调，上线前必须启用 TLS 并使用强密码",
            TLS_ENV,
            config.port,
        )
    if not config.log_redact:
        logger.warning(
            "药盒 MQTT 日志脱敏已关闭（%s=0），日志可能包含用药原文，"
            "仅限排障临时使用",
            LOG_REDACT_ENV,
        )
    try:
        if client_factory is not None:
            client = client_factory(config)
        else:
            client = create_mqtt_client(config, paho_loader=paho_loader)
    except ImportError as exc:
        logger.error(
            "药盒 MQTT 启动失败：未安装 paho-mqtt>=2.0（%s）；"
            "药盒联动未启用，机器人主程序继续运行",
            exc,
        )
        return None
    except Exception as exc:
        logger.error(
            "药盒 MQTT 客户端初始化失败: %s；药盒联动未启用，机器人主程序继续运行",
            exc,
        )
        return None

    # 本地存储（默认关闭）：打开/迁移失败仅告警并降级为 v1
    sync_raw = env.get(SYNC_ENABLE_ENV)
    sync_text = sync_raw.strip() if isinstance(sync_raw, str) else ""
    if sync_text and sync_text != "1":
        logger.warning(
            "%s 配置值无效（仅值为 1 时启用），云同步保持关闭",
            SYNC_ENABLE_ENV,
        )
    sync_requested = sync_text == "1"
    store_config = medicine_store.load_store_config(env)
    store = None
    sync_engine = None
    if store_config.enabled:
        try:
            store = medicine_store.MedicineStore(store_config)
        except Exception as exc:
            logger.error(
                "本地存储打开/迁移失败（%s），已降级为 v1"
                "（不落盘、不订阅 sync/*、不 ack 补传），机器人主程序继续运行",
                exc,
            )
            store = None
        if store is not None:
            try:
                store.cleanup_retention(sync_enabled=sync_requested)
            except Exception:
                logger.debug("启动时保留期清理失败", exc_info=True)
            if sync_requested:
                sync_config = None
                try:
                    from . import medicine_sync  # noqa: PLC0415

                    sync_config = medicine_sync.load_sync_config(env)
                except Exception as exc:
                    logger.error("加载云同步配置失败（%s）；云同步未启用", exc)
                if sync_config is not None and sync_config.enabled:
                    try:
                        sync_engine = medicine_sync.MedicineSyncEngine(
                            store, sync_config
                        )
                    except Exception as exc:
                        logger.error(
                            "初始化云同步引擎失败（%s）；云同步未启用", exc
                        )
                        sync_engine = None
                else:
                    logger.warning(
                        "云同步配置不完整/无效，已保持关闭（本地存储/补传继续）"
                    )
            logger.info(
                "本地存储已启用（schema_version=%d，明细保留 %d 天，"
                "冲突日志保留 %d 天，补传单批上限 %d）",
                medicine_store.SCHEMA_VERSION,
                store_config.retention_days,
                store_config.conflict_retention_days,
                config.catchup_max_items,
            )
    elif sync_requested:
        logger.warning(
            "本地存储未启用/不可用，%s 已保持关闭（云同步需同时启用 %s）",
            SYNC_ENABLE_ENV,
            medicine_store.STORE_ENABLE_ENV,
        )

    service = MedicineMqttService(
        config,
        controller,
        client,
        clock=clock,
        wall_clock=wall_clock,
        worker_interval=worker_interval,
        store=store,
        sync_engine=sync_engine,
    )

    # Q-25 分身模式（默认关闭；依赖 STORE_ENABLE=1 + SYNC_ENABLE=1）
    q25_requested = _flag(env, medicine_presence.Q25_ENABLE_ENV)
    q25_config = (
        medicine_presence.load_q25_config(env) if q25_requested else None
    )
    if q25_requested and q25_config is None:
        logger.warning(
            "Q-25 配置无效或缺失，已降级回退 v1.0 基线（不影响主程序）"
        )
    if q25_config is not None:
        if store is None or sync_engine is None:
            logger.warning(
                "Q-25 已启用但本地存储/云同步未就绪（需 %s=1 且 %s=1 且配置完整），"
                "已降级回退 v1.0 基线（不影响主程序）",
                medicine_store.STORE_ENABLE_ENV,
                SYNC_ENABLE_ENV,
            )
        else:
            try:
                scanner = (
                    q25_scanner_factory(q25_config)
                    if q25_scanner_factory is not None
                    else None
                )
                runtime = medicine_q25.Q25Runtime(
                    q25_config,
                    store,
                    scanner=scanner,
                    allowed_box_ids=config.box_ids,
                    clock=clock,
                    wall_clock=wall_clock,
                    submit_callback=service.handle_local_reminder,
                    on_change=service.on_q25_presence_change,
                )
                service.attach_q25(runtime)
                logger.info(
                    "Q-25 分身模式已启用（依赖本地存储与云同步；默认接管调度，"
                    "收到有效认证广播后按在场/离场切换）"
                )
            except Exception as exc:
                logger.error(
                    "Q-25 初始化失败（%s），已降级回退 v1.0 基线；"
                    "机器人主程序继续运行",
                    type(exc).__name__,
                )
                runtime = None
    try:
        service.start()
    except Exception as exc:
        logger.error(
            "药盒 MQTT 服务启动失败: %s；机器人主程序继续运行", exc
        )
        try:
            service.stop()
        except Exception:
            logger.exception("药盒 MQTT 启动失败清理异常")
        if store is not None:
            try:
                store.close()
            except Exception:
                pass
        return None
    if sync_engine is not None:
        try:
            if sync_engine.start():
                logger.info(
                    "云同步引擎已启动（后台线程，周期兜底 %.0f 秒）",
                    sync_engine.config.interval_sec,
                )
        except Exception as exc:
            logger.error(
                "云同步线程启动失败（%s）；本地存储/补传继续运行", exc
            )
            try:
                sync_engine.stop()
            except Exception:
                pass
    logger.info(
        "药盒 MQTT 服务已启动：%s:%d（TLS=%s，clientId=%s，白名单=%s）",
        config.host,
        config.port,
        "开启" if config.use_tls else "关闭",
        config.client_id,
        ",".join(config.box_ids) if config.box_ids else "任意合法 boxId",
    )
    return service
