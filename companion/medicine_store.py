"""药盒双模式本地存储（companion 侧 SQLite，协议 13.10）。

仅使用标准库 ``sqlite3``；本模块不依赖 paho/网络，可离线单测。
- 开关 ``XIAOYAO_MEDICINE_STORE_ENABLE`` 默认关闭（仅值 ``1`` 启用）；
  未启用时不创建数据库文件、不启动任何线程。
- ``schema_version = 1``：``meta`` / ``time_sync`` / ``boxes`` / ``events`` /
  ``reminders`` / ``plans`` / ``plan_versions`` / ``drafts`` / ``drugs`` /
  ``sync_state`` / ``conflicts``。
- WAL 模式、``foreign_keys=ON``、``busy_timeout=5000``；目录 ``0700``、
  文件 ``0600``；日志脱敏（不含药名/剂量/原文/凭据）。
- ``events`` 双唯一键（``(box_id, msg_id)`` 与 ``(box_id, event_id)``）入库、
  标识补全、四类到达组合与跨行合并（单事务内先 DELETE 被合并行再 UPDATE
  保留行），冲突按最新 ``ts`` 取胜 + 确定性 tie-breaker，写脱敏 ``conflicts``。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
APP_VERSION = "0.1.0"

# ---------------------------------------------------------------------------
# 环境变量（13.14.2）
# ---------------------------------------------------------------------------
STORE_ENABLE_ENV = "XIAOYAO_MEDICINE_STORE_ENABLE"
DB_PATH_ENV = "XIAOYAO_MEDICINE_DB_PATH"
RETENTION_DAYS_ENV = "XIAOYAO_MEDICINE_RETENTION_DAYS"
CONFLICT_RETENTION_DAYS_ENV = "XIAOYAO_MEDICINE_CONFLICT_RETENTION_DAYS"
BOX_DEVICE_MAP_ENV = "XIAOYAO_MEDICINE_BOX_DEVICE_MAP"

DEFAULT_DB_PATH = "~/.local/share/xiaoyao/medicine/medicine.db"
DEFAULT_RETENTION_DAYS = 90
DEFAULT_CONFLICT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 3650

BOX_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")

SOURCE_PRIORITY = {
    "box_mqtt": 3,
    "box_catchup": 3,
    "local": 2,
    "cloud_sync": 1,
}
CONFLICT_WINNERS = frozenset({"local", "remote", "manual"})
EVENT_SOURCES = frozenset({"box_mqtt", "box_catchup", "cloud_sync", "local"})
SYNC_STATES = frozenset({"pending", "syncing", "synced", "conflict", "error"})


class MedicineStoreError(Exception):
    """存储不可用/读写失败（已脱敏，message 仅错误码/短文本）。"""


class StoreVersionError(MedicineStoreError):
    """数据库 schema 版本高于程序支持版本（拒绝写入，不删除文件）。"""


class UnknownBoxError(MedicineStoreError):
    """boxId 未配对/不在显式映射白名单中。"""


class DeviceMismatchError(MedicineStoreError):
    """上报 deviceId 与已绑定的 boxId↔device_id 映射不一致。"""


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class StoreConfig:
    enabled: bool = False
    db_path: str = field(default=DEFAULT_DB_PATH, repr=False)
    retention_days: int = DEFAULT_RETENTION_DAYS
    conflict_retention_days: int = DEFAULT_CONFLICT_RETENTION_DAYS
    box_device_map: tuple[tuple[str, str], ...] = ()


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


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _default_db_path() -> str:
    return os.path.expanduser(DEFAULT_DB_PATH)


def _is_inside_repo(path: str) -> bool:
    try:
        resolved = Path(path).expanduser().resolve(strict=False)
        root = _repo_root()
        resolved.relative_to(root)
        return True
    except (ValueError, OSError):
        return False


def parse_box_device_map(env) -> tuple[tuple[str, str], ...]:
    """解析 ``boxId:device_id`` 逗号列表；非法项告警忽略。"""
    raw = _env_str(env, BOX_DEVICE_MAP_ENV)
    if not raw:
        return ()
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if ":" not in token:
            logger.warning("忽略非法 %s 项（缺少分隔符）", BOX_DEVICE_MAP_ENV)
            continue
        box_id, device_id = token.split(":", 1)
        box_id = box_id.strip()
        device_id = device_id.strip()
        if not BOX_ID_RE.fullmatch(box_id) or not DEVICE_ID_RE.fullmatch(
            device_id
        ):
            logger.warning("忽略非法 %s 项（格式无效）", BOX_DEVICE_MAP_ENV)
            continue
        if box_id in seen:
            logger.warning("忽略重复 %s boxId 项", BOX_DEVICE_MAP_ENV)
            continue
        seen.add(box_id)
        pairs.append((box_id, device_id))
    return tuple(pairs)


def load_store_config(environ=None) -> StoreConfig:
    """读取存储配置；未启用（默认）返回 enabled=False 且无文件副作用。"""
    env = os.environ if environ is None else environ
    raw = env.get(STORE_ENABLE_ENV)
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return StoreConfig(enabled=False)
    if text != "1":
        logger.warning(
            "%s 配置值无效（仅值为 1 时启用），本地存储保持关闭",
            STORE_ENABLE_ENV,
        )
        return StoreConfig(enabled=False)

    db_text = _env_str(env, DB_PATH_ENV)
    if db_text and not _CONTROL_RE.search(db_text):
        db_path = os.path.expanduser(db_text)
    else:
        if db_text:
            logger.warning("%s 含非法字符，回落默认数据目录", DB_PATH_ENV)
        db_path = _default_db_path()
    if _is_inside_repo(db_path):
        logger.warning(
            "%s 指向仓库目录内，已拒绝并回落默认数据目录", DB_PATH_ENV
        )
        db_path = _default_db_path()

    retention = _parse_int(
        env,
        RETENTION_DAYS_ENV,
        DEFAULT_RETENTION_DAYS,
        MIN_RETENTION_DAYS,
        MAX_RETENTION_DAYS,
    )
    conflict_retention = _parse_int(
        env,
        CONFLICT_RETENTION_DAYS_ENV,
        DEFAULT_CONFLICT_RETENTION_DAYS,
        MIN_RETENTION_DAYS,
        MAX_RETENTION_DAYS,
    )
    return StoreConfig(
        enabled=True,
        db_path=db_path,
        retention_days=retention,
        conflict_retention_days=conflict_retention,
        box_device_map=parse_box_device_map(env),
    )


# ---------------------------------------------------------------------------
# 纯函数：时间/哈希/裁决
# ---------------------------------------------------------------------------
def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > 40:
        return None
    text = value
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        return None
    return parsed


def parse_ts_ms(value: Any) -> int:
    parsed = parse_utc(value)
    if parsed is None:
        return -1
    return int(parsed.timestamp() * 1000)


def canonical_detail(detail: Any) -> dict:
    """把 detail 规范化为可哈希的 dict（不修改值语义）。"""
    if isinstance(detail, dict):
        return detail
    if isinstance(detail, str):
        try:
            parsed = json.loads(detail)
        except ValueError:
            return {"rawDetail": detail}
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}
    if detail is None:
        return {}
    return {"value": detail}


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


_TRANSPORT_DETAIL_KEYS = frozenset({"cacheSeq", "catchup"})


def _hashable_detail(detail: Any) -> dict:
    """内容哈希用的 detail：去除补传/传输元数据（cacheSeq/catchup）。"""
    normalized = canonical_detail(detail)
    return {
        key: value
        for key, value in normalized.items()
        if key not in _TRANSPORT_DETAIL_KEYS
    }


def compute_event_content_hash(
    *,
    event_id: str | None = None,
    type: str,
    ts: str,
    ts_source: str,
    compartment: int | None,
    medicine: str | None,
    detail: Any,
    reminder_id: str | None,
    schedule_id: str | None,
    seq: int | None,
) -> str:
    """规范化内容 SHA-256（排除 msg_id/event_id/source/version/接收时间等元数据）。"""
    canonical = [
        type,
        ts,
        ts_source,
        compartment,
        medicine,
        _hashable_detail(detail),
        reminder_id,
        schedule_id,
        seq,
    ]
    encoded = canonical_json(canonical).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _row_get(row: Any, key: str, default=None):
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def source_priority(source: Any) -> int:
    return SOURCE_PRIORITY.get(source, 0)


def decide_lww(local: Any, remote: Any) -> tuple[str, str | None]:
    """13.11.2 冲突裁决：最新 ts 取胜；相等时依次来源优先级/version/seq/哈希。

    tie-breaker 顺序（主人 Q-08 已拍板）：``ts → source_priority → version →
    seq → content_hash``；``source_priority`` 为药盒源（``box_mqtt``/
    ``box_catchup`` 平级）> ``local`` > ``cloud_sync``。

    返回 ``(winner, tie_break)``：winner 为 ``local``/``remote``/``equal``；
    按 ts 直接分胜负时 tie_break 为 None。
    """
    local_ts = parse_ts_ms(_row_get(local, "ts"))
    remote_ts = parse_ts_ms(_row_get(remote, "ts"))
    if local_ts != remote_ts:
        return ("local" if local_ts > remote_ts else "remote"), None

    local_src = source_priority(_row_get(local, "source"))
    remote_src = source_priority(_row_get(remote, "source"))
    if local_src != remote_src:
        return ("local" if local_src > remote_src else "remote"), "source"

    local_ver = _row_get(local, "version")
    remote_ver = _row_get(remote, "version")
    local_ver = 1 if local_ver is None else int(local_ver)
    remote_ver = 1 if remote_ver is None else int(remote_ver)
    if local_ver != remote_ver:
        return ("local" if local_ver > remote_ver else "remote"), "version"

    local_seq = _row_get(local, "seq")
    remote_seq = _row_get(remote, "seq")
    local_seq = -1 if local_seq is None else int(local_seq)
    remote_seq = -1 if remote_seq is None else int(remote_seq)
    if local_seq != remote_seq:
        return ("local" if local_seq > remote_seq else "remote"), "seq"

    local_hash = _row_get(local, "content_hash") or ""
    remote_hash = _row_get(remote, "content_hash") or ""
    if local_hash != remote_hash:
        return ("local" if local_hash > remote_hash else "remote"), "hash"
    return "equal", None


# ---------------------------------------------------------------------------
# 输入/输出数据结构
# ---------------------------------------------------------------------------
@dataclass
class EventInput:
    box_id: str
    msg_id: str
    ts: str
    type: str = "other"
    raw_channel: str = "event"
    raw_event: str | None = None
    ts_source: str = "unsynced"
    compartment: int | None = None
    medicine: str | None = None
    detail: Any = field(default_factory=dict)
    reminder_id: str | None = None
    schedule_id: str | None = None
    seq: int | None = None
    source: str = "box_mqtt"
    version: int = 1
    msg_id_synth: int = 0
    event_id: str | None = None
    device_id: str | None = None
    remote_id: str | None = None
    remote_received_at: str | None = None
    synced_at: str | None = None
    sync_state: str | None = None


@dataclass(frozen=True)
class IngestOutcome:
    status: str  # accepted / duplicate / conflict
    msg_id: str | None = None
    msg_id_synth: int | None = None
    event_row_id: int | None = None
    winner: str | None = None  # local / remote（仅冲突）
    tie_break: str | None = None
    conflict_logged: bool = False
    merged: bool = False
    identifier_completed: bool = False


# ---------------------------------------------------------------------------
# DDL（schema_version = 1，13.10.3）
# ---------------------------------------------------------------------------
_SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE meta (
      key        TEXT PRIMARY KEY,
      value      TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE boxes (
      box_id            TEXT PRIMARY KEY,
      device_id         TEXT NOT NULL UNIQUE,
      alias             TEXT,
      mode              TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (mode IN ('primary','secondary','unknown')),
      status            TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (status IN ('online','offline','error','unknown')),
      last_seen_ts      TEXT,
      fw_version        TEXT,
      protocol_version  TEXT,
      ts_source         TEXT,
      capabilities_json TEXT,
      created_at        TEXT NOT NULL,
      updated_at        TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE time_sync (
      box_id          TEXT PRIMARY KEY REFERENCES boxes(box_id),
      last_sent_at    TEXT,
      last_ack_at     TEXT,
      last_result     TEXT,
      last_ts_source  TEXT,
      last_skew_sec   INTEGER,
      last_sync_ts    TEXT,
      unsynced_since  TEXT,
      updated_at      TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE events (
      id                 INTEGER PRIMARY KEY AUTOINCREMENT,
      event_id           TEXT,
      msg_id             TEXT NOT NULL,
      msg_id_synth       INTEGER NOT NULL DEFAULT 0
                         CHECK (msg_id_synth IN (0,1)),
      box_id             TEXT NOT NULL REFERENCES boxes(box_id),
      device_id          TEXT NOT NULL,
      type               TEXT NOT NULL,
      raw_channel        TEXT NOT NULL,
      raw_event          TEXT,
      ts                 TEXT NOT NULL,
      ts_source          TEXT NOT NULL DEFAULT 'unsynced'
                         CHECK (ts_source IN ('synced','unsynced')),
      compartment        INTEGER,
      medicine           TEXT,
      detail_json        TEXT NOT NULL DEFAULT '{}',
      reminder_id        TEXT,
      schedule_id        TEXT,
      seq                INTEGER,
      source             TEXT NOT NULL DEFAULT 'box_mqtt'
                         CHECK (source IN ('box_mqtt','box_catchup','cloud_sync','local')),
      content_hash       TEXT NOT NULL,
      version            INTEGER NOT NULL DEFAULT 1,
      received_at        TEXT NOT NULL,
      remote_id          TEXT,
      remote_received_at TEXT,
      sync_state         TEXT NOT NULL DEFAULT 'pending'
                         CHECK (sync_state IN ('pending','syncing','synced','conflict','error')),
      sync_attempts      INTEGER NOT NULL DEFAULT 0,
      next_retry_at      TEXT,
      last_error         TEXT,
      synced_at          TEXT,
      created_at         TEXT NOT NULL,
      updated_at         TEXT NOT NULL,
      UNIQUE (box_id, msg_id)
    )
    """,
    """
    CREATE UNIQUE INDEX ux_events_box_event_id
      ON events(box_id, event_id) WHERE event_id IS NOT NULL
    """,
    "CREATE INDEX ix_events_box_ts ON events(box_id, ts)",
    "CREATE INDEX ix_events_type_ts ON events(type, ts)",
    "CREATE INDEX ix_events_sync_queue ON events(sync_state, next_retry_at)",
    "CREATE INDEX ix_events_box_seq ON events(box_id, seq)",
    """
    CREATE TABLE reminders (
      reminder_id   TEXT PRIMARY KEY,
      box_id        TEXT NOT NULL REFERENCES boxes(box_id),
      msg_id        TEXT NOT NULL,
      schedule_id   TEXT,
      slot          INTEGER,
      med_name      TEXT,
      dose_text     TEXT,
      scheduled_ts  TEXT,
      triggered_ts  TEXT,
      late_sec      INTEGER,
      source        TEXT,
      local_alert   INTEGER,
      result        TEXT,
      reason        TEXT,
      result_msg_id TEXT,
      accepted_at   TEXT,
      played_at     TEXT,
      finished_at   TEXT,
      created_at    TEXT NOT NULL,
      updated_at    TEXT NOT NULL
    )
    """,
    "CREATE INDEX ix_reminders_box_ts ON reminders(box_id, triggered_ts)",
    """
    CREATE TABLE plans (
      box_id        TEXT PRIMARY KEY REFERENCES boxes(box_id),
      plan_version  INTEGER NOT NULL,
      base_version  INTEGER,
      timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
      source        TEXT NOT NULL DEFAULT 'cloud_confirmed'
                    CHECK (source IN ('cloud_confirmed','local_box','local_companion')),
      payload_json  TEXT NOT NULL,
      schedule_count INTEGER NOT NULL,
      sha256        TEXT NOT NULL,
      confirmed_by  TEXT,
      confirmed_at  TEXT,
      updated_ts    TEXT NOT NULL,
      applied_ts    TEXT,
      apply_state   TEXT NOT NULL DEFAULT 'synced'
                    CHECK (apply_state IN ('pending','synced','conflict','error')),
      sync_state    TEXT NOT NULL DEFAULT 'synced'
                    CHECK (sync_state IN ('pending','syncing','synced','conflict','error')),
      remote_id     TEXT,
      last_error    TEXT,
      created_at    TEXT NOT NULL,
      updated_at    TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE plan_versions (
      id           INTEGER PRIMARY KEY AUTOINCREMENT,
      box_id       TEXT NOT NULL REFERENCES boxes(box_id),
      plan_version INTEGER NOT NULL,
      payload_json TEXT NOT NULL,
      sha256       TEXT NOT NULL,
      source       TEXT NOT NULL,
      updated_ts   TEXT NOT NULL,
      confirmed_by TEXT,
      confirmed_at TEXT,
      received_at  TEXT NOT NULL,
      UNIQUE (box_id, plan_version, sha256)
    )
    """,
    "CREATE INDEX ix_plan_versions_box_updated ON plan_versions(box_id, updated_ts)",
    """
    CREATE TABLE drafts (
      id                 INTEGER PRIMARY KEY AUTOINCREMENT,
      box_id             TEXT NOT NULL REFERENCES boxes(box_id),
      device_id          TEXT NOT NULL,
      cloud_draft_id     INTEGER,
      drug_name          TEXT,
      raw_ocr            TEXT,
      orders             TEXT,
      method             TEXT,
      times_json         TEXT,
      frequency          TEXT,
      dose               TEXT,
      contraindications  TEXT,
      disclaimer         TEXT,
      status             TEXT NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending','confirmed')),
      confirmed_by       TEXT,
      created_at         TEXT,
      confirmed_at       TEXT,
      kb_ref             TEXT,
      updated_ts         TEXT NOT NULL,
      content_hash       TEXT NOT NULL,
      sync_state         TEXT NOT NULL DEFAULT 'synced'
                         CHECK (sync_state IN ('pending','syncing','synced','conflict','error')),
      remote_received_at TEXT,
      last_error         TEXT,
      synced_at          TEXT,
      local_updated_at   TEXT NOT NULL,
      UNIQUE (box_id, cloud_draft_id)
    )
    """,
    "CREATE INDEX ix_drafts_box_status ON drafts(box_id, status, updated_ts)",
    """
    CREATE TABLE drugs (
      id                INTEGER PRIMARY KEY,
      drug_name         TEXT NOT NULL,
      generic_name      TEXT,
      indication        TEXT,
      method            TEXT,
      frequency         TEXT,
      dose              TEXT,
      times_hint        TEXT,
      contraindications TEXT,
      precautions       TEXT,
      storage           TEXT,
      source            TEXT,
      confirmed         INTEGER,
      created_at        TEXT,
      updated_at        TEXT,
      synced_at         TEXT
    )
    """,
    """
    CREATE TABLE sync_state (
      peer          TEXT NOT NULL,
      stream        TEXT NOT NULL,
      cursor        TEXT,
      last_acked_seq INTEGER,
      last_push_at  TEXT,
      last_pull_at  TEXT,
      last_sync_at  TEXT,
      last_error    TEXT,
      fail_count    INTEGER NOT NULL DEFAULT 0,
      next_retry_at TEXT,
      pending_count INTEGER NOT NULL DEFAULT 0,
      updated_at    TEXT NOT NULL,
      PRIMARY KEY (peer, stream)
    )
    """,
    """
    CREATE TABLE conflicts (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      box_id          TEXT NOT NULL,
      device_id       TEXT,
      entity          TEXT NOT NULL CHECK (entity IN ('event','plan','draft')),
      business_key    TEXT NOT NULL,
      local_ts        TEXT,
      remote_ts       TEXT,
      local_version   INTEGER,
      remote_version  INTEGER,
      local_seq       INTEGER,
      remote_seq      INTEGER,
      local_hash      TEXT,
      remote_hash     TEXT,
      winner          TEXT NOT NULL CHECK (winner IN ('local','remote','manual')),
      tie_break       TEXT,
      created_at      TEXT NOT NULL,
      retention_until TEXT
    )
    """,
    "CREATE INDEX ix_conflicts_box_created ON conflicts(box_id, created_at)",
    "CREATE INDEX ix_conflicts_retention ON conflicts(retention_until)",
)

_UNSET = object()


def harden_permissions(path: str, mode: int) -> None:
    """收紧目录/文件权限（POSIX 下过宽则 chmod 并记脱敏告警）。"""
    try:
        st = os.stat(path)
        current = stat.S_IMODE(st.st_mode)
        if current == mode:
            return
        os.chmod(path, mode)
        if os.name != "nt" and (current & 0o077):
            logger.warning(
                "已收紧数据路径权限（目标 %04o，原权限过宽）", mode
            )
    except OSError:
        logger.debug("收紧数据路径权限失败", exc_info=True)


def _ensure_private_dir(dir_path: str | None) -> None:
    """创建目录并收紧到 0700（避免默认 umask 的权限窗口）。"""
    if not dir_path:
        return
    os.makedirs(dir_path, mode=0o700, exist_ok=True)
    harden_permissions(dir_path, 0o700)


def _precreate_private_file(path: str) -> None:
    """以 0600 权限预建/截断文件，消除创建瞬间的宽权限窗口。"""
    _ensure_private_dir(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if os.name != "nt" and hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
    finally:
        os.close(fd)
    harden_permissions(path, 0o600)


def _open_private_text_file(path: str):
    """以 0600 创建并打开文本文件（写入前权限即已收紧）。"""
    _ensure_private_dir(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if os.name != "nt" and hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
    except Exception:
        os.close(fd)
        raise
    try:
        return os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


class MedicineStore:
    """线程安全 SQLite 封装（单连接 + RLock；写操作走 BEGIN IMMEDIATE）。"""

    def __init__(
        self,
        config: StoreConfig,
        *,
        wall_clock: Callable[[], datetime] | None = None,
    ):
        self.config = config
        self._path = os.path.expanduser(config.db_path)
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._closed = False
        self._device_map = dict(config.box_device_map)
        self._warned_fallback: set[str] = set()
        self._open()

    # ---- 生命周期 ----
    @classmethod
    def open(cls, config: StoreConfig, **kwargs) -> "MedicineStore":
        return cls(config, **kwargs)

    def _open(self) -> None:
        try:
            parent = os.path.dirname(os.path.abspath(self._path))
            if parent:
                os.makedirs(parent, mode=0o700, exist_ok=True)
                harden_permissions(parent, 0o700)
            conn = sqlite3.connect(
                self._path,
                timeout=5.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("PRAGMA foreign_keys=ON")
                journal = conn.execute(
                    "PRAGMA journal_mode=WAL"
                ).fetchone()[0]
                if str(journal).lower() != "wal":
                    logger.warning("SQLite 未能启用 WAL 模式，已继续使用")
                conn.execute("PRAGMA synchronous=NORMAL")
                self._conn = conn
                self._migrate()
                check = conn.execute("PRAGMA quick_check(1)").fetchone()
                if check is None or str(check[0]).lower() != "ok":
                    logger.error(
                        "本地数据库完整性检查失败，已降级并拒绝打开"
                    )
                    raise MedicineStoreError("store_corrupt")
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                self._conn = None
                raise
            harden_permissions(self._path, 0o600)
            for suffix in ("-wal", "-shm"):
                side = self._path + suffix
                if os.path.exists(side):
                    harden_permissions(side, 0o600)
        except MedicineStoreError:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise MedicineStoreError("store_open_failed") from exc

    def _close_quietly(self, conn: sqlite3.Connection | None) -> None:
        if conn is None:
            return
        try:
            conn.close()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            conn = self._conn
            self._conn = None
            if conn is None:
                return
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                logger.debug("SQLite wal_checkpoint 失败", exc_info=True)
            self._close_quietly(conn)

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def wal_checkpoint_truncate(self) -> bool:
        """显式执行 WAL checkpoint(TRUNCATE)（定期维护/关机共用）。"""
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                return True
            except sqlite3.Error:
                logger.debug("SQLite wal_checkpoint(TRUNCATE) 失败", exc_info=True)
                return False

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None or self._closed:
            raise MedicineStoreError("store_closed")
        return self._conn

    def _now(self) -> datetime:
        return self._wall_clock()

    def _now_str(self, moment: datetime | None = None) -> str:
        return format_utc(moment or self._now())

    # ---- 事务/查询 ----
    @contextmanager
    def _write_tx(self):
        with self._lock:
            conn = self._require_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as exc:
                raise MedicineStoreError("store_begin_failed") from exc
            try:
                yield conn
            except MedicineStoreError:
                self._rollback(conn)
                raise
            except sqlite3.Error as exc:
                self._rollback(conn)
                raise MedicineStoreError("store_write_failed") from exc
            except BaseException:
                self._rollback(conn)
                raise
            else:
                try:
                    conn.execute("COMMIT")
                except sqlite3.Error as exc:
                    self._rollback(conn)
                    raise MedicineStoreError("store_commit_failed") from exc

    def _rollback(self, conn: sqlite3.Connection) -> None:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            logger.debug("SQLite ROLLBACK 失败", exc_info=True)

    def _read(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            conn = self._require_conn()
            try:
                return list(conn.execute(sql, tuple(params)).fetchall())
            except sqlite3.Error as exc:
                raise MedicineStoreError("store_read_failed") from exc

    def _read_one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        rows = self._read(sql, params)
        return rows[0] if rows else None

    # ---- 迁移 ----
    def _migrate(self) -> None:
        conn = self._require_conn()
        try:
            user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            meta_exists = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
                ).fetchone()
                is not None
            )
            meta_version = 0
            if meta_exists:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key='schema_version'"
                ).fetchone()
                if row is None:
                    logger.error(
                        "本地数据库 meta.schema_version 缺失，拒绝打开并降级"
                    )
                    raise StoreVersionError("schema_version_missing")
                raw_version = row[0]
                text_version = (
                    raw_version.strip()
                    if isinstance(raw_version, str)
                    else ""
                )
                if not text_version.isdigit():
                    logger.error(
                        "本地数据库 meta.schema_version 非法，拒绝打开并降级"
                    )
                    raise MedicineStoreError("schema_version_invalid")
                meta_version = int(text_version)
            current = max(user_version, meta_version)
            if current > SCHEMA_VERSION:
                logger.error(
                    "本地数据库 schema 版本高于程序支持版本，拒绝写入并降级"
                )
                raise StoreVersionError("schema_version_too_new")
            if current == SCHEMA_VERSION and meta_exists:
                if user_version != SCHEMA_VERSION:
                    conn.execute(
                        f"PRAGMA user_version={int(SCHEMA_VERSION)}"
                    )
                return
            if current == 0:
                self._create_schema(conn)
                return
            # 已有旧版本库：先在线备份，再在单事务内按版本顺序迁移
            self._backup_file(conn, current)
            try:
                conn.execute("BEGIN IMMEDIATE")
                if current < 1:
                    self._execute_schema_statements(conn)
                self._set_meta(conn, "schema_version", str(SCHEMA_VERSION))
                conn.execute(f"PRAGMA user_version={int(SCHEMA_VERSION)}")
                conn.execute("COMMIT")
            except Exception:
                self._rollback(conn)
                raise MedicineStoreError("store_migration_failed")
        except MedicineStoreError:
            raise
        except sqlite3.Error as exc:
            raise MedicineStoreError("store_migration_failed") from exc

    def _execute_schema_statements(self, conn: sqlite3.Connection) -> None:
        for statement in _SCHEMA_V1:
            conn.execute(statement)

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            """
            INSERT INTO meta(key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,
              updated_at=excluded.updated_at
            """,
            (key, value, self._now_str()),
        )

    def _create_schema(self, conn: sqlite3.Connection) -> None:
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._execute_schema_statements(conn)
            now = self._now_str()
            self._set_meta(conn, "schema_version", "1")
            self._set_meta(conn, "created_at", now)
            self._set_meta(conn, "app_version", APP_VERSION)
            self._set_meta(conn, "store_scope", "local_cloud")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            self._rollback(conn)
            raise

    def _backup_file(self, conn: sqlite3.Connection, version: int) -> str:
        dest_path = f"{self._path}.pre-v{version}.bak"
        try:
            if os.path.exists(dest_path):
                try:
                    os.chmod(dest_path, 0o600)
                    os.unlink(dest_path)
                except OSError:
                    pass
            _precreate_private_file(dest_path)
            dest = sqlite3.connect(dest_path)
            try:
                conn.backup(dest)
            finally:
                dest.close()
            harden_permissions(dest_path, 0o600)
            return dest_path
        except (sqlite3.Error, OSError) as exc:
            raise MedicineStoreError("store_backup_failed") from exc

    # ---- 备份/导出/清除/保留期 ----
    def backup(self, dest_path: str) -> str:
        """SQLite 在线备份 API 生成一致性备份（0600，预建即 0600）。"""
        with self._lock:
            conn = self._require_conn()
            dest_abs = os.path.abspath(os.path.expanduser(dest_path))
            try:
                _precreate_private_file(dest_abs)
                dest = sqlite3.connect(dest_abs)
                try:
                    conn.backup(dest)
                finally:
                    dest.close()
                harden_permissions(dest_abs, 0o600)
                return dest_abs
            except (sqlite3.Error, OSError) as exc:
                raise MedicineStoreError("store_backup_failed") from exc

    def export_events_jsonl(
        self,
        dest_path: str,
        *,
        box_id: str | None = None,
        start_ts: str | None = None,
        end_ts: str | None = None,
        include_conflicts: bool = False,
    ) -> str:
        """按 boxId/日期导出事件 JSONL（0600；显式运维操作）。"""
        clauses: list[str] = []
        params: list[Any] = []
        if box_id is not None:
            clauses.append("box_id = ?")
            params.append(box_id)
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(start_ts)
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(end_ts)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._read(
            f"SELECT * FROM events{where} ORDER BY id ASC", params
        )
        conflicts = (
            self._read(
                "SELECT * FROM conflicts"
                + ((" WHERE box_id = ?") if box_id is not None else "")
                + " ORDER BY id ASC",
                ([box_id] if box_id is not None else []),
            )
            if include_conflicts
            else []
        )
        dest_abs = os.path.abspath(os.path.expanduser(dest_path))
        try:
            with _open_private_text_file(dest_abs) as handle:
                for row in rows:
                    handle.write(
                        json.dumps(
                            {
                                "kind": "event",
                                **{key: row[key] for key in row.keys()},
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                for row in conflicts:
                    handle.write(
                        json.dumps(
                            {
                                "kind": "conflict",
                                **{key: row[key] for key in row.keys()},
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            harden_permissions(dest_abs, 0o600)
            return dest_abs
        except OSError as exc:
            raise MedicineStoreError("store_export_failed") from exc

    def clear_box(self, box_id: str) -> dict[str, int]:
        """显式清除指定 boxId 的本地明细（事件/提醒/冲突/草稿/计划/时间同步）。"""
        with self._write_tx() as conn:
            counts: dict[str, int] = {}
            for table in ("conflicts", "reminders", "events"):
                cursor = conn.execute(
                    f"DELETE FROM {table} WHERE box_id = ?", (box_id,)
                )
                counts[table] = cursor.rowcount
            for table in ("drafts", "plan_versions", "plans", "time_sync"):
                cursor = conn.execute(
                    f"DELETE FROM {table} WHERE box_id = ?", (box_id,)
                )
                counts[table] = cursor.rowcount
            cursor = conn.execute(
                "DELETE FROM sync_state WHERE peer = ?", (f"box:{box_id}",)
            )
            counts["sync_state"] = cursor.rowcount
            cursor = conn.execute(
                "DELETE FROM boxes WHERE box_id = ?", (box_id,)
            )
            counts["boxes"] = cursor.rowcount
            return counts

    def clear_all(self) -> dict[str, int]:
        with self._write_tx() as conn:
            counts: dict[str, int] = {}
            for table in (
                "conflicts",
                "reminders",
                "events",
                "drafts",
                "plan_versions",
                "plans",
                "time_sync",
                "sync_state",
                "boxes",
                "drugs",
            ):
                cursor = conn.execute(f"DELETE FROM {table}")
                counts[table] = cursor.rowcount
            return counts

    def cleanup_retention(
        self,
        *,
        now: datetime | None = None,
        sync_enabled: bool = False,
    ) -> dict[str, int]:
        """按保留期清理明细；云同步启用时未 synced 的行不自动清理。"""
        moment = now or self._now()
        cutoff = format_utc(
            moment - timedelta(days=self.config.retention_days)
        )
        now_str = format_utc(moment)
        counts: dict[str, int] = {}
        with self._write_tx() as conn:
            if sync_enabled:
                cursor = conn.execute(
                    "DELETE FROM events WHERE ts < ? AND sync_state = 'synced'",
                    (cutoff,),
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM events WHERE ts < ?", (cutoff,)
                )
            counts["events"] = cursor.rowcount
            cursor = conn.execute(
                "DELETE FROM reminders WHERE triggered_ts IS NOT NULL AND triggered_ts < ?",
                (cutoff,),
            )
            counts["reminders"] = cursor.rowcount
            cursor = conn.execute(
                "DELETE FROM conflicts WHERE retention_until IS NOT NULL AND retention_until < ?",
                (now_str,),
            )
            counts["conflicts"] = cursor.rowcount
        total = sum(counts.values())
        if total:
            logger.info(
                "本地存储保留期清理完成（events=%d, reminders=%d, conflicts=%d）",
                counts["events"],
                counts["reminders"],
                counts["conflicts"],
            )
        return counts

    # ---- boxes / device 映射 ----
    def resolve_device_id(
        self, box_id: str, reported_device_id: str | None = None
    ) -> str:
        """解析 boxId→device_id；显式映射优先，未配置时告警兜底/按上报绑定。

        全部共享连接访问与可变集合读写均在 RLock 内完成（RLock 允许
        ``_ensure_box_locked`` 在写事务中重入调用）。
        """
        with self._lock:
            conn = self._require_conn()
            row = None
            try:
                row = conn.execute(
                    "SELECT device_id FROM boxes WHERE box_id = ?", (box_id,)
                ).fetchone()
            except sqlite3.Error as exc:
                raise MedicineStoreError("store_read_failed") from exc
            mapped = self._device_map.get(box_id)
            if mapped is not None:
                if reported_device_id and reported_device_id != mapped:
                    raise DeviceMismatchError("device_id_mismatch")
                return mapped
            if row is not None:
                existing = row["device_id"]
                if reported_device_id and reported_device_id != existing:
                    # 未配置显式映射时，允许以 hello/batch 上报的 deviceId
                    # 纠正此前按 boxId==deviceId 兜底写入的占位绑定
                    if (
                        not self._device_map
                        and existing == box_id
                        and not self._device_bound_explicitly(box_id)
                    ):
                        other = None
                        try:
                            other = conn.execute(
                                "SELECT box_id FROM boxes WHERE device_id = ?",
                                (reported_device_id,),
                            ).fetchone()
                        except sqlite3.Error as exc:
                            raise MedicineStoreError("store_read_failed") from exc
                        if other is not None and other["box_id"] != box_id:
                            raise DeviceMismatchError("device_id_mismatch")
                        self._warned_fallback.add(box_id)
                        logger.warning(
                            "未配置 %s，已按药盒上报 deviceId 绑定 boxId",
                            BOX_DEVICE_MAP_ENV,
                        )
                        return reported_device_id
                    raise DeviceMismatchError("device_id_mismatch")
                return existing
            if self._device_map:
                # 显式配置了映射表但缺少该 boxId：未配对，拒绝
                raise UnknownBoxError("box_not_paired")
            if reported_device_id:
                if box_id not in self._warned_fallback:
                    self._warned_fallback.add(box_id)
                    logger.warning(
                        "未配置 %s，按上报 deviceId 绑定 boxId（建议显式配置映射）",
                        BOX_DEVICE_MAP_ENV,
                    )
                return reported_device_id
            if box_id not in self._warned_fallback:
                self._warned_fallback.add(box_id)
                logger.warning(
                    "未配置 %s，按 boxId==deviceId 兜底（建议显式配置映射）",
                    BOX_DEVICE_MAP_ENV,
                )
            return box_id

    def _device_bound_explicitly(self, box_id: str) -> bool:
        return box_id in self._device_map

    def _ensure_box_locked(
        self,
        conn: sqlite3.Connection,
        box_id: str,
        reported_device_id: str | None,
        now: str,
    ) -> str:
        device_id = self.resolve_device_id(box_id, reported_device_id)
        row = conn.execute(
            "SELECT device_id FROM boxes WHERE box_id = ?", (box_id,)
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO boxes(box_id, device_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (box_id, device_id, now, now),
            )
        elif row["device_id"] != device_id:
            if (
                not self._device_map
                and reported_device_id == device_id
                and row["device_id"] == box_id
            ):
                other = conn.execute(
                    "SELECT box_id FROM boxes WHERE device_id = ?",
                    (device_id,),
                ).fetchone()
                if other is not None and other["box_id"] != box_id:
                    raise DeviceMismatchError("device_id_mismatch")
                conn.execute(
                    "UPDATE boxes SET device_id = ?, updated_at = ? "
                    "WHERE box_id = ?",
                    (device_id, now, box_id),
                )
            else:
                raise DeviceMismatchError("device_id_mismatch")
        return device_id

    def ensure_box(
        self,
        box_id: str,
        *,
        device_id: str | None = None,
        alias: str | None = None,
        mode: str | None = None,
        status: str | None = None,
        fw_version: str | None = None,
        protocol_version: str | None = None,
        ts_source: str | None = None,
        capabilities: dict | None = None,
        last_seen_ts: str | None = None,
    ) -> str:
        if not BOX_ID_RE.fullmatch(box_id or ""):
            raise MedicineStoreError("invalid_box_id")
        if device_id is not None and not DEVICE_ID_RE.fullmatch(device_id):
            raise MedicineStoreError("invalid_device_id")
        now = self._now_str()
        with self._write_tx() as conn:
            resolved = self._ensure_box_locked(conn, box_id, device_id, now)
            updates: list[str] = []
            params: list[Any] = []
            if alias is not None:
                updates.append("alias = ?")
                params.append(alias)
            if mode in ("primary", "secondary", "unknown"):
                updates.append("mode = ?")
                params.append(mode)
            if status in ("online", "offline", "error", "unknown"):
                updates.append("status = ?")
                params.append(status)
            if fw_version is not None:
                updates.append("fw_version = ?")
                params.append(fw_version[:32])
            if protocol_version is not None:
                updates.append("protocol_version = ?")
                params.append(protocol_version[:16])
            if ts_source is not None:
                updates.append("ts_source = ?")
                params.append(ts_source[:16])
            if capabilities is not None:
                updates.append("capabilities_json = ?")
                params.append(canonical_json(capabilities))
            if last_seen_ts is not None:
                updates.append("last_seen_ts = ?")
                params.append(last_seen_ts)
            if updates:
                updates.append("updated_at = ?")
                params.append(now)
                params.append(box_id)
                conn.execute(
                    f"UPDATE boxes SET {', '.join(updates)} WHERE box_id = ?",
                    params,
                )
            return resolved

    def get_box(self, box_id: str) -> dict | None:
        row = self._read_one("SELECT * FROM boxes WHERE box_id = ?", (box_id,))
        return dict(row) if row is not None else None

    def list_boxes(self) -> list[dict]:
        return [dict(row) for row in self._read("SELECT * FROM boxes ORDER BY box_id")]

    def box_id_for_device(self, device_id: str) -> str | None:
        row = self._read_one(
            "SELECT box_id FROM boxes WHERE device_id = ?", (device_id,)
        )
        if row is not None:
            return row["box_id"]
        for box_id, mapped_device in self._device_map.items():
            if mapped_device == device_id:
                return box_id
        return None

    def list_box_device_pairs(self) -> list[tuple[str, str]]:
        pairs: dict[str, str] = {}
        for box in self.list_boxes():
            pairs[box["box_id"]] = box["device_id"]
        for box_id, device_id in self._device_map.items():
            pairs.setdefault(box_id, device_id)
        return sorted(pairs.items())

    # ---- 事件：双唯一键入库/合并 ----
    def ingest_event(self, event: EventInput) -> IngestOutcome:
        if event.source not in EVENT_SOURCES:
            raise MedicineStoreError("invalid_source")
        if event.ts_source not in ("synced", "unsynced"):
            event.ts_source = "unsynced"
        detail = canonical_detail(event.detail)
        detail_json = canonical_json(detail)
        content_hash = compute_event_content_hash(
            event_id=event.event_id,
            type=event.type,
            ts=event.ts,
            ts_source=event.ts_source,
            compartment=event.compartment,
            medicine=event.medicine,
            detail=detail,
            reminder_id=event.reminder_id,
            schedule_id=event.schedule_id,
            seq=event.seq,
        )
        incoming = {
            "ts": event.ts,
            "version": max(1, int(event.version or 1)),
            "seq": event.seq,
            "source": event.source,
            "content_hash": content_hash,
        }
        now_dt = self._now()
        now = format_utc(now_dt)
        retention_until = format_utc(
            now_dt + timedelta(days=self.config.conflict_retention_days)
        )

        with self._write_tx() as conn:
            device_id = self._ensure_box_locked(
                conn, event.box_id, event.device_id, now
            )
            default_state = (
                "synced"
                if event.source == "cloud_sync"
                else "pending"
            )
            now_sync_state = event.sync_state or default_state
            synced_at = event.synced_at or (
                now if event.source == "cloud_sync" else None
            )
            row_m = conn.execute(
                "SELECT * FROM events WHERE box_id = ? AND msg_id = ?",
                (event.box_id, event.msg_id),
            ).fetchone()
            row_e = None
            if event.event_id is not None:
                row_e = conn.execute(
                    "SELECT * FROM events WHERE box_id = ? AND event_id = ?",
                    (event.box_id, event.event_id),
                ).fetchone()

            # 1) 双未命中：插入新行
            if row_m is None and row_e is None:
                cursor = conn.execute(
                    """
                    INSERT INTO events(
                      event_id, msg_id, msg_id_synth, box_id, device_id, type,
                      raw_channel, raw_event, ts, ts_source, compartment,
                      medicine, detail_json, reminder_id, schedule_id, seq,
                      source, content_hash, version, received_at, remote_id,
                      remote_received_at, sync_state, synced_at, created_at,
                      updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        event.event_id,
                        event.msg_id,
                        1 if event.msg_id_synth else 0,
                        event.box_id,
                        device_id,
                        event.type,
                        event.raw_channel,
                        event.raw_event,
                        event.ts,
                        event.ts_source,
                        event.compartment,
                        event.medicine,
                        detail_json,
                        event.reminder_id,
                        event.schedule_id,
                        event.seq,
                        event.source,
                        content_hash,
                        incoming["version"],
                        now,
                        event.remote_id,
                        event.remote_received_at,
                        now_sync_state,
                        synced_at,
                        now,
                        now,
                    ),
                )
                return IngestOutcome(
                    status="accepted",
                    msg_id=event.msg_id,
                    msg_id_synth=1 if event.msg_id_synth else 0,
                    event_row_id=cursor.lastrowid,
                )

            # 2) M 命中且 E 未命中或与 M 同行
            if row_m is not None and (
                row_e is None or row_e["id"] == row_m["id"]
            ):
                return self._ingest_same_msg_row(
                    conn,
                    existing=row_m,
                    event=event,
                    detail_json=detail_json,
                    content_hash=content_hash,
                    incoming=incoming,
                    now=now,
                    now_sync_state=now_sync_state,
                    synced_at=synced_at,
                    retention_until=retention_until,
                )

            # 3) M、E 命中不同行：跨行合并
            if row_m is not None and row_e is not None and row_m["id"] != row_e["id"]:
                return self._merge_cross_rows(
                    conn,
                    row_a=row_m,
                    row_b=row_e,
                    event=event,
                    detail_json=detail_json,
                    content_hash=content_hash,
                    incoming=incoming,
                    now=now,
                    now_sync_state=now_sync_state,
                    synced_at=synced_at,
                    retention_until=retention_until,
                )

            # 4) 仅 E 命中（同 event_id、不同 msg_id）
            return self._ingest_only_event_row(
                conn,
                existing=row_e,
                event=event,
                detail_json=detail_json,
                content_hash=content_hash,
                incoming=incoming,
                now=now,
                now_sync_state=now_sync_state,
                synced_at=synced_at,
                retention_until=retention_until,
            )

    def _record_conflict_locked(
        self,
        conn: sqlite3.Connection,
        *,
        box_id: str,
        device_id: str | None,
        entity: str,
        business_key: str,
        local: Any,
        remote: Any,
        winner: str,
        tie_break: str | None,
        now: str,
        retention_until: str,
    ) -> bool:
        """写入一条脱敏冲突记录；同键同双方哈希/胜出方重复时去重不再刷库。"""
        local_hash = _row_get(local, "content_hash")
        remote_hash = _row_get(remote, "content_hash")
        existing = conn.execute(
            """
            SELECT 1 FROM conflicts
            WHERE box_id = ? AND entity = ? AND business_key = ?
              AND local_hash IS ? AND remote_hash IS ?
              AND winner = ? AND tie_break IS ?
            LIMIT 1
            """,
            (
                box_id,
                entity,
                business_key,
                local_hash,
                remote_hash,
                winner,
                tie_break,
            ),
        ).fetchone()
        if existing is not None:
            logger.debug(
                "重复内容冲突未重复入库（entity=%s, boxId=%s, businessKey=%s, winner=%s）",
                entity,
                box_id,
                business_key,
                winner,
            )
            return False
        conn.execute(
            """
            INSERT INTO conflicts(
              box_id, device_id, entity, business_key, local_ts, remote_ts,
              local_version, remote_version, local_seq, remote_seq,
              local_hash, remote_hash, winner, tie_break, created_at,
              retention_until
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                box_id,
                device_id,
                entity,
                business_key,
                _row_get(local, "ts"),
                _row_get(remote, "ts"),
                _row_get(local, "version"),
                _row_get(remote, "version"),
                _row_get(local, "seq"),
                _row_get(remote, "seq"),
                local_hash,
                remote_hash,
                winner,
                tie_break,
                now,
                retention_until,
            ),
        )
        logger.info(
            "同步内容冲突（entity=%s, boxId=%s, businessKey=%s, winner=%s, "
            "tieBreak=%s, localTs=%s, remoteTs=%s）",
            entity,
            box_id,
            business_key,
            winner,
            tie_break or "-",
            _row_get(local, "ts"),
            _row_get(remote, "ts"),
        )
        return True

    def _update_event_fields(
        self,
        conn: sqlite3.Connection,
        row_id: int,
        fields: dict[str, Any],
    ) -> None:
        if not fields:
            return
        columns = ", ".join(f"{key} = ?" for key in fields)
        conn.execute(
            f"UPDATE events SET {columns} WHERE id = ?",
            (*fields.values(), row_id),
        )

    def _ingest_same_msg_row(
        self,
        conn: sqlite3.Connection,
        *,
        existing: sqlite3.Row,
        event: EventInput,
        detail_json: str,
        content_hash: str,
        incoming: dict,
        now: str,
        now_sync_state: str,
        synced_at: str | None,
        retention_until: str,
    ) -> IngestOutcome:
        new_event_id = existing["event_id"] or event.event_id
        if existing["content_hash"] == content_hash:
            fields: dict[str, Any] = {"updated_at": now}
            if new_event_id != existing["event_id"]:
                fields["event_id"] = new_event_id
            if existing["remote_id"] is None and event.remote_id is not None:
                fields["remote_id"] = event.remote_id
            if (
                existing["remote_received_at"] is None
                and event.remote_received_at is not None
            ):
                fields["remote_received_at"] = event.remote_received_at
            if existing["synced_at"] is None and synced_at is not None:
                fields["synced_at"] = synced_at
            new_synth = existing["msg_id_synth"]
            completed = False
            if existing["msg_id_synth"] == 1 and event.msg_id_synth == 0:
                fields["msg_id_synth"] = 0
                new_synth = 0
                fields["source"] = event.source
                completed = True
            if (
                existing["sync_state"] == "pending"
                and event.source == "cloud_sync"
                and (event.remote_id or existing["remote_id"])
            ):
                fields["sync_state"] = "synced"
            self._update_event_fields(conn, existing["id"], fields)
            return IngestOutcome(
                status="duplicate",
                msg_id=event.msg_id,
                msg_id_synth=new_synth,
                event_row_id=existing["id"],
                identifier_completed=completed,
            )

        # 内容不同：LWW + tie-breaker（既有行=local，新来=remote）
        winner, tie_break = decide_lww(existing, incoming)
        if winner == "equal":  # 哈希相同不会到这里，保底
            return IngestOutcome(
                status="duplicate",
                msg_id=event.msg_id,
                msg_id_synth=existing["msg_id_synth"],
                event_row_id=existing["id"],
            )
        business_key = new_event_id or event.msg_id
        conflict_logged = self._record_conflict_locked(
            conn,
            box_id=event.box_id,
            device_id=existing["device_id"],
            entity="event",
            business_key=business_key,
            local=existing,
            remote={
                "ts": event.ts,
                "version": incoming["version"],
                "seq": event.seq,
                "content_hash": content_hash,
            },
            winner=winner,
            tie_break=tie_break,
            now=now,
            retention_until=retention_until,
        )
        if winner == "remote":
            final_synth = 0 if (
                existing["msg_id_synth"] == 0 or event.msg_id_synth == 0
            ) else 1
            fields = {
                "type": event.type,
                "raw_channel": event.raw_channel,
                "raw_event": event.raw_event,
                "ts": event.ts,
                "ts_source": event.ts_source,
                "compartment": event.compartment,
                "medicine": event.medicine,
                "detail_json": detail_json,
                "reminder_id": event.reminder_id,
                "schedule_id": event.schedule_id,
                "seq": event.seq,
                "source": event.source,
                "content_hash": content_hash,
                "version": incoming["version"],
                "event_id": new_event_id,
                "msg_id_synth": final_synth,
                "remote_id": event.remote_id
                if event.remote_id is not None
                else existing["remote_id"],
                "remote_received_at": event.remote_received_at
                if event.remote_received_at is not None
                else existing["remote_received_at"],
                # 新内容来自本地盒端时尚未上云：不得继承旧内容的 synced_at
                "synced_at": synced_at
                if event.source == "cloud_sync"
                else None,
                "sync_state": "synced"
                if event.source == "cloud_sync"
                else "pending",
                "last_error": None,
                "next_retry_at": None,
                "updated_at": now,
            }
            self._update_event_fields(conn, existing["id"], fields)
            return IngestOutcome(
                status="conflict",
                msg_id=event.msg_id,
                msg_id_synth=final_synth,
                event_row_id=existing["id"],
                winner="remote",
                tie_break=tie_break,
                conflict_logged=conflict_logged,
            )

        # local 胜出：保留既有内容，补齐非空远端元数据（不拷贝败出远程的 synced_at）
        fields = {"updated_at": now, "event_id": new_event_id}
        if existing["remote_id"] is None and event.remote_id is not None:
            fields["remote_id"] = event.remote_id
        if (
            existing["remote_received_at"] is None
            and event.remote_received_at is not None
        ):
            fields["remote_received_at"] = event.remote_received_at
        final_synth = existing["msg_id_synth"]
        if existing["msg_id_synth"] == 1 and event.msg_id_synth == 0:
            final_synth = 0
            fields["msg_id_synth"] = 0
        self._update_event_fields(conn, existing["id"], fields)
        return IngestOutcome(
            status="conflict",
            msg_id=event.msg_id,
            msg_id_synth=final_synth,
            event_row_id=existing["id"],
            winner="local",
            tie_break=tie_break,
            conflict_logged=conflict_logged,
        )

    def _ingest_only_event_row(
        self,
        conn: sqlite3.Connection,
        *,
        existing: sqlite3.Row,
        event: EventInput,
        detail_json: str,
        content_hash: str,
        incoming: dict,
        now: str,
        now_sync_state: str,
        synced_at: str | None,
        retention_until: str,
    ) -> IngestOutcome:
        exist_real = existing["msg_id_synth"] == 0
        in_real = event.msg_id_synth == 0
        same_content = existing["content_hash"] == content_hash
        new_event_id = existing["event_id"] or event.event_id
        business_key = new_event_id or event.msg_id

        def base_remote_fields(*, include_synced_at: bool = True) -> dict[str, Any]:
            fields: dict[str, Any] = {"updated_at": now}
            if new_event_id != existing["event_id"]:
                fields["event_id"] = new_event_id
            if existing["remote_id"] is None and event.remote_id is not None:
                fields["remote_id"] = event.remote_id
            if (
                existing["remote_received_at"] is None
                and event.remote_received_at is not None
            ):
                fields["remote_received_at"] = event.remote_received_at
            if (
                include_synced_at
                and existing["synced_at"] is None
                and synced_at is not None
            ):
                fields["synced_at"] = synced_at
            return fields

        def content_fields_from_incoming(
            *, msg_id: str, msg_synth: int
        ) -> dict[str, Any]:
            return {
                "msg_id": msg_id,
                "msg_id_synth": msg_synth,
                "type": event.type,
                "raw_channel": event.raw_channel,
                "raw_event": event.raw_event,
                "ts": event.ts,
                "ts_source": event.ts_source,
                "compartment": event.compartment,
                "medicine": event.medicine,
                "detail_json": detail_json,
                "reminder_id": event.reminder_id,
                "schedule_id": event.schedule_id,
                "seq": event.seq,
                "source": event.source,
                "content_hash": content_hash,
                "version": incoming["version"],
                "updated_at": now,
            }

        # 组合 A：既有合成 + 新来真实
        if not exist_real and in_real:
            if same_content:
                fields = base_remote_fields()
                fields["msg_id"] = event.msg_id
                fields["msg_id_synth"] = 0
                fields["source"] = event.source
                if existing["synced_at"] or existing["remote_id"] or synced_at:
                    fields["sync_state"] = "synced"
                elif event.source == "cloud_sync":
                    fields["sync_state"] = "synced"
                self._update_event_fields(conn, existing["id"], fields)
                return IngestOutcome(
                    status="accepted",
                    msg_id=event.msg_id,
                    msg_id_synth=0,
                    event_row_id=existing["id"],
                    identifier_completed=True,
                )
            winner, tie_break = decide_lww(existing, incoming)
            conflict_logged = self._record_conflict_locked(
                conn,
                box_id=event.box_id,
                device_id=existing["device_id"],
                entity="event",
                business_key=business_key,
                local=existing,
                remote={
                    "ts": event.ts,
                    "version": incoming["version"],
                    "seq": event.seq,
                    "content_hash": content_hash,
                },
                winner=winner,
                tie_break=tie_break,
                now=now,
                retention_until=retention_until,
            )
            if winner == "remote":
                fields = base_remote_fields(include_synced_at=False)
                fields.update(
                    content_fields_from_incoming(
                        msg_id=event.msg_id, msg_synth=0
                    )
                )
                # 保留既有远端元数据（非空优先）；synced_at 仅当新内容来自云端
                fields["remote_id"] = (
                    existing["remote_id"]
                    if existing["remote_id"] is not None
                    else event.remote_id
                )
                fields["remote_received_at"] = (
                    existing["remote_received_at"]
                    if existing["remote_received_at"] is not None
                    else event.remote_received_at
                )
                fields["synced_at"] = (
                    synced_at if event.source == "cloud_sync" else None
                )
                fields["sync_state"] = (
                    "synced" if event.source == "cloud_sync" else "pending"
                )
                self._update_event_fields(conn, existing["id"], fields)
                return IngestOutcome(
                    status="conflict",
                    msg_id=event.msg_id,
                    msg_id_synth=0,
                    event_row_id=existing["id"],
                    winner="remote",
                    tie_break=tie_break,
                    conflict_logged=conflict_logged,
                )
            fields = base_remote_fields(include_synced_at=False)
            fields["msg_id"] = event.msg_id
            fields["msg_id_synth"] = 0
            self._update_event_fields(conn, existing["id"], fields)
            return IngestOutcome(
                status="conflict",
                msg_id=event.msg_id,
                msg_id_synth=0,
                event_row_id=existing["id"],
                winner="local",
                tie_break=tie_break,
                conflict_logged=conflict_logged,
            )

        # 组合 B：既有真实 + 新来合成（反向到达）
        if exist_real and not in_real:
            if same_content:
                fields = base_remote_fields()
                if existing["source"] != "cloud_sync" and (
                    synced_at or event.remote_id
                ):
                    if existing["sync_state"] == "pending":
                        fields["sync_state"] = "synced"
                self._update_event_fields(conn, existing["id"], fields)
                return IngestOutcome(
                    status="duplicate",
                    msg_id=existing["msg_id"],
                    msg_id_synth=0,
                    event_row_id=existing["id"],
                )
            winner, tie_break = decide_lww(existing, incoming)
            conflict_logged = self._record_conflict_locked(
                conn,
                box_id=event.box_id,
                device_id=existing["device_id"],
                entity="event",
                business_key=business_key,
                local=existing,
                remote={
                    "ts": event.ts,
                    "version": incoming["version"],
                    "seq": event.seq,
                    "content_hash": content_hash,
                },
                winner=winner,
                tie_break=tie_break,
                now=now,
                retention_until=retention_until,
            )
            if winner == "remote":
                fields = base_remote_fields()
                fields.update(
                    content_fields_from_incoming(
                        msg_id=existing["msg_id"], msg_synth=0
                    )
                )
                if synced_at is not None:
                    fields["synced_at"] = synced_at
                fields["sync_state"] = "synced"
                self._update_event_fields(conn, existing["id"], fields)
            else:
                fields = base_remote_fields(include_synced_at=False)
                self._update_event_fields(conn, existing["id"], fields)
            return IngestOutcome(
                status="conflict",
                msg_id=existing["msg_id"],
                msg_id_synth=0,
                event_row_id=existing["id"],
                winner=winner,
                tie_break=tie_break,
                conflict_logged=conflict_logged,
            )

        # 组合 C/D：双方均真实或双方均合成（msg_id 不同）
        if same_content:
            fields = base_remote_fields()
            if existing["sync_state"] == "pending" and (
                event.source == "cloud_sync" or event.remote_id
            ):
                fields["sync_state"] = "synced"
            self._update_event_fields(conn, existing["id"], fields)
            return IngestOutcome(
                status="duplicate",
                msg_id=existing["msg_id"],
                msg_id_synth=existing["msg_id_synth"],
                event_row_id=existing["id"],
            )
        winner, tie_break = decide_lww(existing, incoming)
        conflict_logged = self._record_conflict_locked(
            conn,
            box_id=event.box_id,
            device_id=existing["device_id"],
            entity="event",
            business_key=business_key,
            local=existing,
            remote={
                "ts": event.ts,
                "version": incoming["version"],
                "seq": event.seq,
                "content_hash": content_hash,
            },
            winner=winner,
            tie_break=tie_break,
            now=now,
            retention_until=retention_until,
        )
        final_msg_id = existing["msg_id"]
        final_synth = existing["msg_id_synth"]
        if winner == "remote":
            fields = base_remote_fields(include_synced_at=False)
            if exist_real and in_real:
                # 真实+真实：胜出内容采用胜出记录的 msg_id（目标未被占用）
                final_msg_id = event.msg_id
                final_synth = 0
            # 合成+合成：保留既有 msg_id
            fields.update(
                content_fields_from_incoming(
                    msg_id=final_msg_id, msg_synth=final_synth
                )
            )
            fields["synced_at"] = (
                synced_at if event.source == "cloud_sync" else None
            )
            fields["sync_state"] = (
                "synced" if event.source == "cloud_sync" else "pending"
            )
            self._update_event_fields(conn, existing["id"], fields)
        else:
            fields = base_remote_fields(include_synced_at=False)
            if existing["source"] == "cloud_sync" or existing["synced_at"]:
                fields["sync_state"] = "synced"
            self._update_event_fields(conn, existing["id"], fields)
        return IngestOutcome(
            status="conflict",
            msg_id=final_msg_id,
            msg_id_synth=final_synth,
            event_row_id=existing["id"],
            winner=winner,
            tie_break=tie_break,
            conflict_logged=conflict_logged,
        )

    def _merge_cross_rows(
        self,
        conn: sqlite3.Connection,
        *,
        row_a: sqlite3.Row,
        row_b: sqlite3.Row,
        event: EventInput,
        detail_json: str,
        content_hash: str,
        incoming: dict,
        now: str,
        now_sync_state: str,
        synced_at: str | None,
        retention_until: str,
    ) -> IngestOutcome:
        same_ab = row_a["content_hash"] == row_b["content_hash"]
        final_event_id = row_a["event_id"] or row_b["event_id"] or event.event_id
        business_key = final_event_id or row_a["msg_id"]
        conflict_logged = False
        base_row = row_a
        winner_label: str | None = None
        tie_break: str | None = None

        # 1) 先裁决既有行 A/B
        if not same_ab:
            decided, tie_break = decide_lww(row_a, row_b)
            if decided == "remote":
                base_row = row_b
                winner_label = "remote"
            else:
                base_row = row_a
                winner_label = "local"
            conflict_logged = self._record_conflict_locked(
                conn,
                box_id=event.box_id,
                device_id=row_a["device_id"],
                entity="event",
                business_key=business_key,
                local=row_a,
                remote=row_b,
                winner=winner_label,
                tie_break=tie_break,
                now=now,
                retention_until=retention_until,
            ) or conflict_logged

        # 2) 再把本次新来事件与基准胜出记录比较（避免静默丢弃更新内容）
        incoming_view = {
            "ts": event.ts,
            "version": incoming["version"],
            "seq": event.seq,
            "source": event.source,
            "content_hash": content_hash,
        }
        incoming_wins = False
        incoming_differs = content_hash != base_row["content_hash"]
        incoming_matches_existing = content_hash in (
            row_a["content_hash"],
            row_b["content_hash"],
        )
        third_version = incoming_differs and not incoming_matches_existing
        if incoming_differs:
            decided_in, tie_in = decide_lww(base_row, incoming_view)
            if third_version:
                incoming_wins = decided_in == "remote"
                incoming_winner = "remote" if incoming_wins else "local"
                conflict_logged = self._record_conflict_locked(
                    conn,
                    box_id=event.box_id,
                    device_id=row_a["device_id"],
                    entity="event",
                    business_key=business_key,
                    local=base_row,
                    remote=incoming_view,
                    winner=incoming_winner,
                    tie_break=tie_in,
                    now=now,
                    retention_until=retention_until,
                ) or conflict_logged
                winner_label = incoming_winner
                tie_break = tie_in

        had_conflict = (not same_ab) or third_version

        # 3) 最终 msg_id / msg_id_synth（真实优先；同类型按胜出内容/同内容优先 B）
        a_real = row_a["msg_id_synth"] == 0
        b_real = row_b["msg_id_synth"] == 0
        if a_real and not b_real:
            final_msg_id = row_a["msg_id"]
            final_synth = 0
        elif b_real and not a_real:
            final_msg_id = row_b["msg_id"]
            final_synth = 0
        elif incoming_wins:
            final_msg_id = event.msg_id
            final_synth = 0 if event.msg_id_synth == 0 else 1
        elif content_hash == row_a["content_hash"] and content_hash == row_b["content_hash"]:
            final_msg_id = row_b["msg_id"]
            final_synth = row_b["msg_id_synth"]
        else:
            final_msg_id = base_row["msg_id"]
            final_synth = base_row["msg_id_synth"]

        # 4) 最终内容与状态/时间字段（本地胜出不继承败出远程的 synced_at）
        if incoming_wins:
            final_content = {
                "type": event.type,
                "raw_channel": event.raw_channel,
                "raw_event": event.raw_event,
                "ts": event.ts,
                "ts_source": event.ts_source,
                "compartment": event.compartment,
                "medicine": event.medicine,
                "detail_json": detail_json,
                "reminder_id": event.reminder_id,
                "schedule_id": event.schedule_id,
                "seq": event.seq,
                "source": event.source,
                "content_hash": content_hash,
                "version": incoming["version"],
            }
            if event.source == "cloud_sync":
                final_sync_state = "synced"
                final_synced_at = synced_at or event.synced_at
            else:
                final_sync_state = "pending"
                final_synced_at = None
        else:
            final_content = {
                "type": base_row["type"],
                "raw_channel": base_row["raw_channel"],
                "raw_event": base_row["raw_event"],
                "ts": base_row["ts"],
                "ts_source": base_row["ts_source"],
                "compartment": base_row["compartment"],
                "medicine": base_row["medicine"],
                "detail_json": base_row["detail_json"],
                "reminder_id": base_row["reminder_id"],
                "schedule_id": base_row["schedule_id"],
                "seq": base_row["seq"],
                "source": base_row["source"],
                "content_hash": base_row["content_hash"],
                "version": base_row["version"],
            }
            if same_ab:
                synced_any = bool(
                    row_a["source"] == "cloud_sync"
                    or row_b["source"] == "cloud_sync"
                    or row_a["synced_at"]
                    or row_b["synced_at"]
                )
                final_sync_state = "synced" if synced_any else "pending"
                final_synced_at = (
                    row_a["synced_at"] or row_b["synced_at"] or synced_at
                ) if synced_any else None
            else:
                synced_base = bool(
                    base_row["source"] == "cloud_sync"
                    or base_row["synced_at"]
                )
                final_sync_state = "synced" if synced_base else "pending"
                final_synced_at = (
                    base_row["synced_at"]
                    if synced_base
                    else None
                )

        merged_remote_id = (
            row_a["remote_id"] or row_b["remote_id"] or event.remote_id
        )
        merged_remote_received = (
            row_a["remote_received_at"]
            or row_b["remote_received_at"]
            or event.remote_received_at
        )

        fields = {
            "msg_id": final_msg_id,
            "msg_id_synth": final_synth,
            "event_id": final_event_id,
            **final_content,
            "remote_id": merged_remote_id,
            "remote_received_at": merged_remote_received,
            "synced_at": final_synced_at,
            "sync_state": final_sync_state,
            "last_error": None,
            "next_retry_at": None,
            "updated_at": now,
        }
        # 先 DELETE 被合并行（释放唯一键占用），再 UPDATE 保留行
        conn.execute("DELETE FROM events WHERE id = ?", (row_b["id"],))
        self._update_event_fields(conn, row_a["id"], fields)
        return IngestOutcome(
            status="conflict" if had_conflict else "accepted",
            msg_id=final_msg_id,
            msg_id_synth=final_synth,
            event_row_id=row_a["id"],
            winner=winner_label,
            tie_break=tie_break,
            conflict_logged=conflict_logged,
            merged=True,
        )

    # ---- 事件查询/推送队列 ----
    def get_event_by_msg(self, box_id: str, msg_id: str) -> dict | None:
        row = self._read_one(
            "SELECT * FROM events WHERE box_id = ? AND msg_id = ?",
            (box_id, msg_id),
        )
        return dict(row) if row is not None else None

    def get_event_by_event_id(self, box_id: str, event_id: str) -> dict | None:
        row = self._read_one(
            "SELECT * FROM events WHERE box_id = ? AND event_id = ?",
            (box_id, event_id),
        )
        return dict(row) if row is not None else None

    def list_events(
        self, *, box_id: str | None = None, limit: int | None = None
    ) -> list[dict]:
        sql = "SELECT * FROM events"
        params: list[Any] = []
        if box_id is not None:
            sql += " WHERE box_id = ?"
            params.append(box_id)
        sql += " ORDER BY id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(row) for row in self._read(sql, params)]

    def count_events(self, *, box_id: str | None = None) -> int:
        if box_id is None:
            row = self._read_one("SELECT COUNT(*) AS n FROM events")
        else:
            row = self._read_one(
                "SELECT COUNT(*) AS n FROM events WHERE box_id = ?", (box_id,)
            )
        return int(row["n"]) if row is not None else 0

    def list_pending_events(
        self,
        *,
        device_id: str | None = None,
        box_id: str | None = None,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[dict]:
        now_str = format_utc(now or self._now())
        clauses = [
            "sync_state = 'pending'",
            "(next_retry_at IS NULL OR next_retry_at <= ?)",
        ]
        params: list[Any] = [now_str]
        if device_id is not None:
            clauses.append("device_id = ?")
            params.append(device_id)
        if box_id is not None:
            clauses.append("box_id = ?")
            params.append(box_id)
        params.append(int(limit))
        sql = (
            "SELECT * FROM events WHERE "
            + " AND ".join(clauses)
            + " ORDER BY id ASC LIMIT ?"
        )
        return [dict(row) for row in self._read(sql, params)]

    def count_pending_events(self, device_id: str | None = None) -> int:
        if device_id is None:
            row = self._read_one(
                "SELECT COUNT(*) AS n FROM events WHERE sync_state = 'pending'"
            )
        else:
            row = self._read_one(
                "SELECT COUNT(*) AS n FROM events WHERE sync_state = 'pending' AND device_id = ?",
                (device_id,),
            )
        return int(row["n"]) if row is not None else 0

    def claim_events_syncing(self, ids: list[int], *, now: datetime | None = None) -> list[dict]:
        """把待推送事件标记 syncing 并返回实际认领的行（按 id 升序）。"""
        if not ids:
            return []
        now_str = format_utc(now or self._now())
        placeholders = ",".join("?" for _ in ids)
        with self._write_tx() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM events
                WHERE id IN ({placeholders}) AND sync_state = 'pending'
                ORDER BY id ASC
                """,
                tuple(ids),
            ).fetchall()
            claimed_ids = [row["id"] for row in rows]
            if claimed_ids:
                ph = ",".join("?" for _ in claimed_ids)
                conn.execute(
                    f"UPDATE events SET sync_state = 'syncing', updated_at = ? "
                    f"WHERE id IN ({ph})",
                    (now_str, *claimed_ids),
                )
            return [dict(row) for row in rows]

    def recover_stale_syncing(
        self, *, now: datetime | None = None, lease_sec: int = 120
    ) -> int:
        moment = now or self._now()
        cutoff = format_utc(moment - timedelta(seconds=lease_sec))
        now_str = format_utc(moment)
        with self._write_tx() as conn:
            cursor = conn.execute(
                """
                UPDATE events SET sync_state = 'pending',
                  sync_attempts = sync_attempts + 1, updated_at = ?
                WHERE sync_state = 'syncing' AND updated_at < ?
                """,
                (now_str, cutoff),
            )
            return cursor.rowcount

    def mark_event_synced(
        self,
        box_id: str,
        msg_id: str,
        *,
        remote_id: str | None = None,
        remote_received_at: str | None = None,
        now: datetime | None = None,
    ) -> None:
        moment = now or self._now()
        now_str = format_utc(moment)
        with self._write_tx() as conn:
            conn.execute(
                """
                UPDATE events SET sync_state = 'synced',
                  remote_id = COALESCE(?, remote_id),
                  remote_received_at = COALESCE(?, remote_received_at),
                  synced_at = ?, last_error = NULL, next_retry_at = NULL,
                  updated_at = ?
                WHERE box_id = ? AND msg_id = ?
                """,
                (
                    remote_id,
                    remote_received_at,
                    now_str,
                    now_str,
                    box_id,
                    msg_id,
                ),
            )

    def mark_event_retry(
        self,
        box_id: str,
        msg_id: str,
        error_code: str,
        *,
        next_retry_at: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        moment = now or self._now()
        now_str = format_utc(moment)
        retry_str = (
            format_utc(next_retry_at) if next_retry_at is not None else None
        )
        with self._write_tx() as conn:
            conn.execute(
                """
                UPDATE events SET sync_state = 'pending',
                  sync_attempts = sync_attempts + 1,
                  next_retry_at = ?, last_error = ?, updated_at = ?
                WHERE box_id = ? AND msg_id = ?
                """,
                (retry_str, error_code[:64], now_str, box_id, msg_id),
            )

    def mark_event_error(
        self,
        box_id: str,
        msg_id: str,
        error_code: str,
        *,
        sync_state: str = "error",
        now: datetime | None = None,
    ) -> None:
        now_str = format_utc(now or self._now())
        if sync_state not in ("error", "conflict", "pending"):
            sync_state = "error"
        with self._write_tx() as conn:
            conn.execute(
                """
                UPDATE events SET sync_state = ?, last_error = ?,
                  next_retry_at = NULL, updated_at = ?
                WHERE box_id = ? AND msg_id = ?
                """,
                (sync_state, error_code[:64], now_str, box_id, msg_id),
            )

    def mark_event_remote_reconcile(
        self,
        box_id: str,
        msg_id: str,
        *,
        remote_id: str | None,
        remote_received_at: str | None,
        error_code: str = "remote_wins_needs_reconcile",
        now: datetime | None = None,
    ) -> None:
        """推送冲突远端胜出但响应不含完整内容：标记待对账（不静默标 synced）。"""
        now_str = format_utc(now or self._now())
        with self._write_tx() as conn:
            conn.execute(
                """
                UPDATE events SET sync_state = 'conflict', last_error = ?,
                  remote_id = COALESCE(?, remote_id),
                  remote_received_at = COALESCE(?, remote_received_at),
                  next_retry_at = NULL, updated_at = ?
                WHERE box_id = ? AND msg_id = ?
                """,
                (
                    error_code[:64],
                    remote_id,
                    remote_received_at,
                    now_str,
                    box_id,
                    msg_id,
                ),
            )

    def apply_remote_event_win(
        self,
        box_id: str,
        msg_id: str,
        *,
        fields: dict,
        remote_id: str | None = None,
        remote_received_at: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """推送冲突远端胜出且响应携带完整事件内容：更新本地内容并标 synced。"""
        now_str = format_utc(now or self._now())
        with self._write_tx() as conn:
            existing = conn.execute(
                "SELECT * FROM events WHERE box_id = ? AND msg_id = ?",
                (box_id, msg_id),
            ).fetchone()
            if existing is None:
                return False
            detail = canonical_detail(
                fields.get("detail", existing["detail_json"])
            )
            detail_json = canonical_json(detail)
            event_type = fields.get("type") or existing["type"]
            event_ts = fields.get("ts") or existing["ts"]
            ts_source = fields.get("ts_source")
            if ts_source not in ("synced", "unsynced"):
                ts_source = existing["ts_source"]
            compartment = fields.get("compartment", existing["compartment"])
            if not isinstance(compartment, int) or isinstance(
                compartment, bool
            ):
                compartment = None
            medicine = fields.get("medicine", existing["medicine"])
            if medicine is not None and not isinstance(medicine, str):
                medicine = None
            reminder_id = fields.get("reminder_id", existing["reminder_id"])
            if reminder_id is not None and not isinstance(reminder_id, str):
                reminder_id = None
            schedule_id = fields.get("schedule_id", existing["schedule_id"])
            if schedule_id is not None and not isinstance(schedule_id, str):
                schedule_id = None
            seq = fields.get("seq", existing["seq"])
            if not isinstance(seq, int) or isinstance(seq, bool):
                seq = None
            event_id = fields.get("event_id")
            if not isinstance(event_id, str) or not event_id:
                event_id = existing["event_id"]
            version = fields.get("version")
            if (
                not isinstance(version, int)
                or isinstance(version, bool)
                or version < 1
            ):
                version = existing["version"]
            raw_event = fields.get("raw_event", existing["raw_event"])
            if raw_event is not None and not isinstance(raw_event, str):
                raw_event = existing["raw_event"]
            content_hash = compute_event_content_hash(
                event_id=event_id,
                type=event_type,
                ts=event_ts,
                ts_source=ts_source,
                compartment=compartment,
                medicine=medicine,
                detail=detail,
                reminder_id=reminder_id,
                schedule_id=schedule_id,
                seq=seq,
            )
            self._update_event_fields(
                conn,
                existing["id"],
                {
                    "event_id": event_id,
                    "type": event_type,
                    "raw_event": raw_event,
                    "raw_channel": "cloud",
                    "ts": event_ts,
                    "ts_source": ts_source,
                    "compartment": compartment,
                    "medicine": medicine,
                    "detail_json": detail_json,
                    "reminder_id": reminder_id,
                    "schedule_id": schedule_id,
                    "seq": seq,
                    "source": "cloud_sync",
                    "content_hash": content_hash,
                    "version": version,
                    "remote_id": remote_id
                    if remote_id is not None
                    else existing["remote_id"],
                    "remote_received_at": remote_received_at
                    if remote_received_at is not None
                    else existing["remote_received_at"],
                    "synced_at": now_str,
                    "sync_state": "synced",
                    "last_error": None,
                    "next_retry_at": None,
                    "updated_at": now_str,
                },
            )
            return True

    def reset_error_events(self, *, box_id: str | None = None) -> int:
        with self._write_tx() as conn:
            if box_id is None:
                cursor = conn.execute(
                    "UPDATE events SET sync_state = 'pending', last_error = NULL, "
                    "next_retry_at = NULL, updated_at = ? WHERE sync_state = 'error'",
                    (self._now_str(),),
                )
            else:
                cursor = conn.execute(
                    "UPDATE events SET sync_state = 'pending', last_error = NULL, "
                    "next_retry_at = NULL, updated_at = ? "
                    "WHERE sync_state = 'error' AND box_id = ?",
                    (self._now_str(), box_id),
                )
            return cursor.rowcount

    # ---- 冲突/同步状态 ----
    def record_conflict(
        self,
        *,
        box_id: str,
        device_id: str | None,
        entity: str,
        business_key: str,
        local_ts: str | None,
        remote_ts: str | None,
        local_version: int | None = None,
        remote_version: int | None = None,
        local_seq: int | None = None,
        remote_seq: int | None = None,
        local_hash: str | None = None,
        remote_hash: str | None = None,
        winner: str,
        tie_break: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        if entity not in ("event", "plan", "draft"):
            raise MedicineStoreError("invalid_conflict_entity")
        if winner not in CONFLICT_WINNERS:
            raise MedicineStoreError("invalid_conflict_winner")
        moment = now or self._now()
        now_str = format_utc(moment)
        retention_until = format_utc(
            moment + timedelta(days=self.config.conflict_retention_days)
        )
        with self._write_tx() as conn:
            return self._record_conflict_locked(
                conn,
                box_id=box_id,
                device_id=device_id,
                entity=entity,
                business_key=business_key,
                local={
                    "ts": local_ts,
                    "version": local_version,
                    "seq": local_seq,
                    "content_hash": local_hash,
                },
                remote={
                    "ts": remote_ts,
                    "version": remote_version,
                    "seq": remote_seq,
                    "content_hash": remote_hash,
                },
                winner=winner,
                tie_break=tie_break,
                now=now_str,
                retention_until=retention_until,
            )

    def list_conflicts(self, box_id: str | None = None) -> list[dict]:
        if box_id is None:
            rows = self._read("SELECT * FROM conflicts ORDER BY id ASC")
        else:
            rows = self._read(
                "SELECT * FROM conflicts WHERE box_id = ? ORDER BY id ASC",
                (box_id,),
            )
        return [dict(row) for row in rows]

    def get_sync_state(self, peer: str, stream: str) -> dict | None:
        row = self._read_one(
            "SELECT * FROM sync_state WHERE peer = ? AND stream = ?",
            (peer, stream),
        )
        return dict(row) if row is not None else None

    def update_sync_state(
        self,
        peer: str,
        stream: str,
        *,
        cursor=_UNSET,
        last_acked_seq=_UNSET,
        last_push_at=_UNSET,
        last_pull_at=_UNSET,
        last_sync_at=_UNSET,
        last_error=_UNSET,
        fail_count=_UNSET,
        next_retry_at=_UNSET,
        pending_count=_UNSET,
    ) -> None:
        now_str = self._now_str()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO sync_state(peer, stream, updated_at)
                VALUES (?, ?, ?) ON CONFLICT(peer, stream) DO NOTHING
                """,
                (peer, stream, now_str),
            )
            assignments: list[tuple[str, Any]] = [("updated_at", now_str)]
            if cursor is not _UNSET:
                assignments.append(("cursor", cursor))
            if last_acked_seq is not _UNSET:
                assignments.append(("last_acked_seq", last_acked_seq))
            if last_push_at is not _UNSET:
                assignments.append(("last_push_at", last_push_at))
            if last_pull_at is not _UNSET:
                assignments.append(("last_pull_at", last_pull_at))
            if last_sync_at is not _UNSET:
                assignments.append(("last_sync_at", last_sync_at))
            if last_error is not _UNSET:
                assignments.append(("last_error", last_error))
            if fail_count is not _UNSET:
                assignments.append(("fail_count", int(fail_count)))
            if next_retry_at is not _UNSET:
                assignments.append(("next_retry_at", next_retry_at))
            if pending_count is not _UNSET:
                assignments.append(("pending_count", int(pending_count)))
            columns: list[str] = []
            params: list[Any] = []
            for key, value in assignments:
                if key == "last_acked_seq" and value is not None:
                    # 确认水位单调不回退（允许稀疏，不越过 error 项由调用方计算）
                    columns.append(
                        "last_acked_seq = CASE WHEN last_acked_seq IS NULL "
                        "OR last_acked_seq < ? THEN ? ELSE last_acked_seq END"
                    )
                    params.extend([value, value])
                else:
                    columns.append(f"{key} = ?")
                    params.append(value)
            params.extend([peer, stream])
            conn.execute(
                f"UPDATE sync_state SET {', '.join(columns)} "
                "WHERE peer = ? AND stream = ?",
                params,
            )

    def record_box_catchup_watermark(
        self,
        box_id: str,
        *,
        acked_seq: int,
        pending_count: int | None = None,
        now: datetime | None = None,
    ) -> None:
        if acked_seq <= 0:
            # ackedSeq=0 表示无推进：不写 last_acked_seq、不写/清 last_error
            return
        now_str = format_utc(now or self._now())
        self.update_sync_state(
            f"box:{box_id}",
            "box_catchup",
            last_acked_seq=acked_seq,
            last_sync_at=now_str,
            last_error=None,
            next_retry_at=None,
            **({} if pending_count is None else {"pending_count": pending_count}),
        )

    def record_box_hello(
        self,
        box_id: str,
        cache_info: dict,
        *,
        now: datetime | None = None,
    ) -> None:
        self.update_sync_state(
            f"box:{box_id}",
            "box_catchup",
            cursor=canonical_json(cache_info),
            last_sync_at=format_utc(now or self._now()),
        )

    # ---- 提醒闭环 ----
    def record_reminder(
        self,
        box_id: str,
        *,
        reminder_id: str,
        msg_id: str,
        schedule_id: str | None = None,
        slot: int | None = None,
        med_name: str | None = None,
        dose_text: str | None = None,
        scheduled_ts: str | None = None,
        triggered_ts: str | None = None,
        late_sec: int | None = None,
        source: str | None = None,
        local_alert: bool | None = None,
        historical: bool = False,
        now: datetime | None = None,
    ) -> None:
        now_str = format_utc(now or self._now())
        local_alert_int = (
            None if local_alert is None else (1 if local_alert else 0)
        )
        with self._write_tx() as conn:
            existing = conn.execute(
                "SELECT reminder_id FROM reminders WHERE reminder_id = ?",
                (reminder_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO reminders(
                      reminder_id, box_id, msg_id, schedule_id, slot, med_name,
                      dose_text, scheduled_ts, triggered_ts, late_sec, source,
                      local_alert, result, reason, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        reminder_id,
                        box_id,
                        msg_id,
                        schedule_id,
                        slot,
                        med_name,
                        dose_text,
                        scheduled_ts,
                        triggered_ts,
                        late_sec,
                        source,
                        local_alert_int,
                        None,
                        "history_catchup" if historical else None,
                        now_str,
                        now_str,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE reminders SET
                      schedule_id = COALESCE(schedule_id, ?),
                      slot = COALESCE(slot, ?),
                      med_name = COALESCE(med_name, ?),
                      dose_text = COALESCE(dose_text, ?),
                      scheduled_ts = COALESCE(scheduled_ts, ?),
                      triggered_ts = COALESCE(triggered_ts, ?),
                      late_sec = COALESCE(late_sec, ?),
                      source = COALESCE(source, ?),
                      local_alert = COALESCE(local_alert, ?),
                      reason = CASE WHEN ? AND result IS NULL THEN 'history_catchup' ELSE reason END,
                      updated_at = ?
                    WHERE reminder_id = ?
                    """,
                    (
                        schedule_id,
                        slot,
                        med_name,
                        dose_text,
                        scheduled_ts,
                        triggered_ts,
                        late_sec,
                        source,
                        local_alert_int,
                        1 if historical else 0,
                        now_str,
                        reminder_id,
                    ),
                )

    def update_reminder_result(
        self,
        box_id: str,
        reminder_id: str,
        result: str,
        *,
        reason: str | None = None,
        result_msg_id: str | None = None,
        now: datetime | None = None,
    ) -> int:
        if result not in ("accepted", "played", "skipped", "failed", "rejected"):
            return 0
        moment = now or self._now()
        now_str = format_utc(moment)
        with self._write_tx() as conn:
            cursor = conn.execute(
                """
                UPDATE reminders SET
                  result = ?,
                  reason = COALESCE(?, reason),
                  result_msg_id = COALESCE(?, result_msg_id),
                  accepted_at = CASE WHEN ? = 'accepted' AND accepted_at IS NULL
                                     THEN ? ELSE accepted_at END,
                  played_at = CASE WHEN ? = 'played' AND played_at IS NULL
                                   THEN ? ELSE played_at END,
                  finished_at = CASE WHEN ? IN ('played','skipped','failed','rejected')
                                     THEN ? ELSE finished_at END,
                  updated_at = ?
                WHERE box_id = ? AND reminder_id = ?
                """,
                (
                    result,
                    reason,
                    result_msg_id,
                    result,
                    now_str,
                    result,
                    now_str,
                    result,
                    now_str,
                    now_str,
                    box_id,
                    reminder_id,
                ),
            )
            return cursor.rowcount

    def get_reminder(self, reminder_id: str) -> dict | None:
        row = self._read_one(
            "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
        )
        return dict(row) if row is not None else None

    def list_reminders(self, box_id: str | None = None) -> list[dict]:
        if box_id is None:
            rows = self._read("SELECT * FROM reminders ORDER BY triggered_ts")
        else:
            rows = self._read(
                "SELECT * FROM reminders WHERE box_id = ? ORDER BY triggered_ts",
                (box_id,),
            )
        return [dict(row) for row in rows]

    # ---- 时间同步状态 ----
    def record_time_sync_sent(
        self, box_id: str, sync_ts: str, *, now: datetime | None = None
    ) -> None:
        now_str = format_utc(now or self._now())
        with self._write_tx() as conn:
            self._ensure_box_locked(conn, box_id, None, now_str)
            row = conn.execute(
                "SELECT box_id FROM time_sync WHERE box_id = ?", (box_id,)
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO time_sync(box_id, last_sent_at, last_sync_ts,
                      updated_at) VALUES (?, ?, ?, ?)
                    """,
                    (box_id, now_str, sync_ts, now_str),
                )
            else:
                conn.execute(
                    """
                    UPDATE time_sync SET last_sent_at = ?, last_sync_ts = ?,
                      updated_at = ? WHERE box_id = ?
                    """,
                    (now_str, sync_ts, now_str, box_id),
                )

    def record_time_sync_ack(
        self,
        box_id: str,
        result: str,
        *,
        ts_source: str | None = None,
        now: datetime | None = None,
    ) -> None:
        now_str = format_utc(now or self._now())
        with self._write_tx() as conn:
            self._ensure_box_locked(conn, box_id, None, now_str)
            row = conn.execute(
                "SELECT box_id FROM time_sync WHERE box_id = ?", (box_id,)
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO time_sync(box_id, last_ack_at, last_result,
                      last_ts_source, updated_at) VALUES (?, ?, ?, ?, ?)
                    """,
                    (box_id, now_str, result[:32], ts_source, now_str),
                )
            else:
                conn.execute(
                    """
                    UPDATE time_sync SET last_ack_at = ?, last_result = ?,
                      last_ts_source = COALESCE(?, last_ts_source),
                      updated_at = ? WHERE box_id = ?
                    """,
                    (now_str, result[:32], ts_source, now_str, box_id),
                )

    # ---- 计划/草稿/知识库 ----
    def upsert_plan(
        self,
        box_id: str,
        *,
        plan_version: int,
        payload: Any,
        updated_ts: str,
        timezone: str = "Asia/Shanghai",
        source: str = "cloud_confirmed",
        base_version: int | None = None,
        confirmed_by: str | None = None,
        confirmed_at: str | None = None,
        applied_ts: str | None = None,
        apply_state: str = "synced",
        sync_state: str = "synced",
        remote_id: str | None = None,
        device_id: str | None = None,
        cloud_mirror: bool = False,
        now: datetime | None = None,
    ) -> IngestOutcome:
        if source not in ("cloud_confirmed", "local_box", "local_companion"):
            raise MedicineStoreError("invalid_plan_source")
        moment = now or self._now()
        now_str = format_utc(moment)
        payload_json = canonical_json(payload)
        sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        schedule_count = (
            len(payload.get("schedules", []))
            if isinstance(payload, dict)
            else (len(payload) if isinstance(payload, list) else 0)
        )
        tie_source = "cloud_sync" if source == "cloud_confirmed" else "local"
        incoming = {
            "ts": updated_ts,
            "version": plan_version,
            "seq": None,
            "source": tie_source,
            "content_hash": sha256,
        }
        retention_until = format_utc(
            moment + timedelta(days=self.config.conflict_retention_days)
        )
        with self._write_tx() as conn:
            resolved_device = self._ensure_box_locked(conn, box_id, device_id, now_str)
            conn.execute(
                """
                INSERT OR IGNORE INTO plan_versions(
                  box_id, plan_version, payload_json, sha256, source,
                  updated_ts, confirmed_by, confirmed_at, received_at
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    box_id,
                    plan_version,
                    payload_json,
                    sha256,
                    source,
                    updated_ts,
                    confirmed_by,
                    confirmed_at,
                    now_str,
                ),
            )
            existing = conn.execute(
                "SELECT * FROM plans WHERE box_id = ?", (box_id,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO plans(
                      box_id, plan_version, base_version, timezone, source,
                      payload_json, schedule_count, sha256, confirmed_by,
                      confirmed_at, updated_ts, applied_ts, apply_state,
                      sync_state, remote_id, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        box_id,
                        plan_version,
                        base_version,
                        timezone,
                        source,
                        payload_json,
                        schedule_count,
                        sha256,
                        confirmed_by,
                        confirmed_at,
                        updated_ts,
                        applied_ts,
                        apply_state,
                        sync_state,
                        remote_id,
                        now_str,
                        now_str,
                    ),
                )
                return IngestOutcome(
                    status="accepted", event_row_id=None
                )
            same = existing["sha256"] == sha256
            if same:
                conn.execute(
                    """
                    UPDATE plans SET plan_version = MAX(plan_version, ?),
                      updated_at = ? WHERE box_id = ?
                    """,
                    (plan_version, now_str, box_id),
                )
                return IngestOutcome(status="duplicate")
            local_view = {
                "ts": existing["updated_ts"],
                "version": existing["plan_version"],
                "seq": None,
                "source": "cloud_sync"
                if existing["source"] == "cloud_confirmed"
                else "local",
                "content_hash": existing["sha256"],
            }
            winner, tie_break = decide_lww(local_view, incoming)
            winner_label = "local" if winner == "local" else "remote"
            both_cloud_synced = (
                existing["source"] == "cloud_confirmed"
                and existing["sync_state"] == "synced"
                and source == "cloud_confirmed"
            )
            incoming_newer = (
                parse_ts_ms(updated_ts) > parse_ts_ms(existing["updated_ts"])
                or plan_version > existing["plan_version"]
            )

            def apply_plan_update() -> None:
                conn.execute(
                    """
                    UPDATE plans SET plan_version = ?, base_version = ?,
                      timezone = ?, source = ?, payload_json = ?,
                      schedule_count = ?, sha256 = ?, confirmed_by = ?,
                      confirmed_at = ?, updated_ts = ?, applied_ts = ?,
                      apply_state = ?, sync_state = ?, remote_id = ?,
                      updated_at = ?
                    WHERE box_id = ?
                    """,
                    (
                        plan_version,
                        base_version,
                        timezone,
                        source,
                        payload_json,
                        schedule_count,
                        sha256,
                        confirmed_by,
                        confirmed_at,
                        updated_ts,
                        applied_ts,
                        apply_state,
                        sync_state,
                        remote_id,
                        now_str,
                        box_id,
                    ),
                )

            # 正常云端单向更新/版本升级：不记为冲突
            if (cloud_mirror and both_cloud_synced) or (
                both_cloud_synced and incoming_newer and winner == "remote"
            ):
                apply_plan_update()
                return IngestOutcome(status="accepted", winner="remote")

            conflict_logged = self._record_conflict_locked(
                conn,
                box_id=box_id,
                device_id=resolved_device,
                entity="plan",
                business_key=str(plan_version),
                local=local_view,
                remote=incoming,
                winner=winner_label,
                tie_break=tie_break,
                now=now_str,
                retention_until=retention_until,
            )
            if winner == "remote":
                apply_plan_update()
                return IngestOutcome(
                    status="conflict",
                    winner="remote",
                    tie_break=tie_break,
                    conflict_logged=conflict_logged,
                )
            conn.execute(
                "UPDATE plans SET updated_at = ? WHERE box_id = ?",
                (now_str, box_id),
            )
            return IngestOutcome(
                status="conflict",
                winner="local",
                tie_break=tie_break,
                conflict_logged=conflict_logged,
            )

    def get_plan(self, box_id: str) -> dict | None:
        row = self._read_one("SELECT * FROM plans WHERE box_id = ?", (box_id,))
        return dict(row) if row is not None else None

    def list_plan_versions(self, box_id: str | None = None) -> list[dict]:
        if box_id is None:
            rows = self._read("SELECT * FROM plan_versions ORDER BY id ASC")
        else:
            rows = self._read(
                "SELECT * FROM plan_versions WHERE box_id = ? ORDER BY id ASC",
                (box_id,),
            )
        return [dict(row) for row in rows]

    def upsert_draft(
        self,
        box_id: str,
        *,
        device_id: str | None = None,
        cloud_draft_id: int | None = None,
        drug_name: str | None = None,
        raw_ocr: str | None = None,
        orders: str | None = None,
        method: str | None = None,
        times: list | None = None,
        frequency: str | None = None,
        dose: str | None = None,
        contraindications: str | None = None,
        disclaimer: str | None = None,
        status: str = "pending",
        confirmed_by: str | None = None,
        created_at: str | None = None,
        confirmed_at: str | None = None,
        kb_ref: str | None = None,
        updated_ts: str,
        sync_state: str = "synced",
        remote_received_at: str | None = None,
        now: datetime | None = None,
    ) -> IngestOutcome:
        if status not in ("pending", "confirmed"):
            raise MedicineStoreError("invalid_draft_status")
        moment = now or self._now()
        now_str = format_utc(moment)
        times_json = canonical_json(times) if times is not None else None
        content = {
            "drug_name": drug_name,
            "orders": orders,
            "method": method,
            "times": times_json,
            "frequency": frequency,
            "dose": dose,
            "contraindications": contraindications,
            "disclaimer": disclaimer,
            "status": status,
            "confirmed_by": confirmed_by,
            "confirmed_at": confirmed_at,
            "kb_ref": kb_ref,
        }
        content_hash = hashlib.sha256(
            canonical_json(content).encode("utf-8")
        ).hexdigest()
        tie_source = "cloud_sync"
        incoming = {
            "ts": updated_ts,
            "version": 1,
            "seq": None,
            "source": tie_source,
            "content_hash": content_hash,
        }
        retention_until = format_utc(
            moment + timedelta(days=self.config.conflict_retention_days)
        )
        with self._write_tx() as conn:
            resolved_device = self._ensure_box_locked(conn, box_id, device_id, now_str)
            existing = None
            if cloud_draft_id is not None:
                existing = conn.execute(
                    "SELECT * FROM drafts WHERE box_id = ? AND cloud_draft_id = ?",
                    (box_id, cloud_draft_id),
                ).fetchone()
            if existing is None:
                cursor = conn.execute(
                    """
                    INSERT INTO drafts(
                      box_id, device_id, cloud_draft_id, drug_name, raw_ocr,
                      orders, method, times_json, frequency, dose,
                      contraindications, disclaimer, status, confirmed_by,
                      created_at, confirmed_at, kb_ref, updated_ts,
                      content_hash, sync_state, remote_received_at, synced_at,
                      local_updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        box_id,
                        resolved_device,
                        cloud_draft_id,
                        drug_name,
                        raw_ocr,
                        orders,
                        method,
                        times_json,
                        frequency,
                        dose,
                        contraindications,
                        disclaimer,
                        status,
                        confirmed_by,
                        created_at,
                        confirmed_at,
                        kb_ref,
                        updated_ts,
                        content_hash,
                        sync_state,
                        remote_received_at,
                        now_str if sync_state == "synced" else None,
                        now_str,
                    ),
                )
                return IngestOutcome(
                    status="accepted", event_row_id=cursor.lastrowid
                )
            if existing["content_hash"] == content_hash:
                conn.execute(
                    "UPDATE drafts SET local_updated_at = ? WHERE id = ?",
                    (now_str, existing["id"]),
                )
                return IngestOutcome(
                    status="duplicate", event_row_id=existing["id"]
                )
            local_view = {
                "ts": existing["updated_ts"],
                "version": 1,
                "seq": None,
                "source": "cloud_sync",
                "content_hash": existing["content_hash"],
            }
            winner, tie_break = decide_lww(local_view, incoming)
            winner_label = "local" if winner == "local" else "remote"
            incoming_newer = parse_ts_ms(updated_ts) > parse_ts_ms(
                existing["updated_ts"]
            )
            existing_synced = existing["sync_state"] == "synced"

            def apply_draft_update() -> None:
                conn.execute(
                    """
                    UPDATE drafts SET drug_name = ?, raw_ocr = ?, orders = ?,
                      method = ?, times_json = ?, frequency = ?, dose = ?,
                      contraindications = ?, disclaimer = ?, status = ?,
                      confirmed_by = ?, created_at = ?, confirmed_at = ?,
                      kb_ref = ?, updated_ts = ?, content_hash = ?,
                      sync_state = ?, remote_received_at = ?, synced_at = ?,
                      local_updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        drug_name,
                        raw_ocr,
                        orders,
                        method,
                        times_json,
                        frequency,
                        dose,
                        contraindications,
                        disclaimer,
                        status,
                        confirmed_by,
                        created_at,
                        confirmed_at,
                        kb_ref,
                        updated_ts,
                        content_hash,
                        sync_state,
                        remote_received_at,
                        now_str if sync_state == "synced" else None,
                        now_str,
                        existing["id"],
                    ),
                )

            # 正常云端单向更新（如 pending -> confirmed、同源更新时间戳更新）：不记冲突
            if existing_synced and incoming_newer and winner == "remote":
                apply_draft_update()
                return IngestOutcome(
                    status="accepted",
                    event_row_id=existing["id"],
                    winner="remote",
                )
            conflict_logged = self._record_conflict_locked(
                conn,
                box_id=box_id,
                device_id=existing["device_id"],
                entity="draft",
                business_key=str(cloud_draft_id),
                local=local_view,
                remote=incoming,
                winner=winner_label,
                tie_break=tie_break,
                now=now_str,
                retention_until=retention_until,
            )
            if winner == "remote":
                apply_draft_update()
                return IngestOutcome(
                    status="conflict",
                    event_row_id=existing["id"],
                    winner="remote",
                    tie_break=tie_break,
                    conflict_logged=conflict_logged,
                )
            conn.execute(
                "UPDATE drafts SET local_updated_at = ? WHERE id = ?",
                (now_str, existing["id"]),
            )
            return IngestOutcome(
                status="conflict",
                event_row_id=existing["id"],
                winner="local",
                tie_break=tie_break,
                conflict_logged=conflict_logged,
            )

    def list_drafts(
        self, box_id: str | None = None, *, status: str | None = None
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if box_id is not None:
            clauses.append("box_id = ?")
            params.append(box_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._read(
            f"SELECT * FROM drafts{where} ORDER BY id ASC", params
        )
        return [dict(row) for row in rows]

    def upsert_drug(self, drug: dict, *, now: datetime | None = None) -> None:
        """可选只读知识库缓存（默认不同步；仅按需本地写入）。"""
        if not isinstance(drug, dict) or not drug.get("id") or not drug.get(
            "drug_name"
        ):
            raise MedicineStoreError("invalid_drug")
        now_str = format_utc(now or self._now())
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO drugs(
                  id, drug_name, generic_name, indication, method, frequency,
                  dose, times_hint, contraindications, precautions, storage,
                  source, confirmed, created_at, updated_at, synced_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                  drug_name=excluded.drug_name,
                  generic_name=excluded.generic_name,
                  indication=excluded.indication,
                  method=excluded.method,
                  frequency=excluded.frequency,
                  dose=excluded.dose,
                  times_hint=excluded.times_hint,
                  contraindications=excluded.contraindications,
                  precautions=excluded.precautions,
                  storage=excluded.storage,
                  source=excluded.source,
                  confirmed=excluded.confirmed,
                  created_at=excluded.created_at,
                  updated_at=excluded.updated_at,
                  synced_at=excluded.synced_at
                """,
                (
                    int(drug["id"]),
                    str(drug["drug_name"]),
                    drug.get("generic_name"),
                    drug.get("indication"),
                    drug.get("method"),
                    drug.get("frequency"),
                    drug.get("dose"),
                    drug.get("times_hint"),
                    drug.get("contraindications"),
                    drug.get("precautions"),
                    drug.get("storage"),
                    drug.get("source"),
                    drug.get("confirmed"),
                    drug.get("created_at"),
                    drug.get("updated_at"),
                    now_str,
                ),
            )

    def list_drugs(self) -> list[dict]:
        return [dict(row) for row in self._read("SELECT * FROM drugs ORDER BY id")]

    # ---- 自检/观测 ----
    def schema_version(self) -> int:
        row = self._read_one(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        )
        if row is not None:
            try:
                return int(row["value"])
            except (TypeError, ValueError):
                pass
        pragma = self._read("PRAGMA user_version")
        return int(pragma[0][0]) if pragma else 0

    def pragma_user_version(self) -> int:
        rows = self._read("PRAGMA user_version")
        return int(rows[0][0]) if rows else 0

    def journal_mode(self) -> str:
        rows = self._read("PRAGMA journal_mode")
        return str(rows[0][0]).lower() if rows else ""

    def foreign_key_check(self) -> list[dict]:
        rows = self._read("PRAGMA foreign_key_check")
        return [dict(row) for row in rows]

    def integrity_check(self) -> str:
        rows = self._read("PRAGMA integrity_check")
        return str(rows[0][0]) if rows else ""

    def pending_write_count(self) -> int:
        row = self._read_one(
            "SELECT COUNT(*) AS n FROM events WHERE sync_state IN ('pending','syncing','error','conflict')"
        )
        return int(row["n"]) if row is not None else 0
