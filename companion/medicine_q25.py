"""Q-25 companion 独立提醒（药盒「用药提醒分身」）运行时。

职责：
- 基于本地已确认计划副本（``plans`` 表，``source='cloud_confirmed'``）按
  计划时区（默认 ``Asia/Shanghai``）与 ``daysOfWeek`` 计算到点时刻；
- 仅在 ``COMPANION_TAKEOVER`` 且计划副本有效时触发本地提醒；``BOX_PRESENT``
  时完全静默；
- 双端确定性 ``reminderId = {boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}``
  （超过 64 字符时确定性截断 + SHA-256 前 16 位十六进制，见
  ``docs/protocol-medicine.md`` §13.16.4）；
- 触发回调交给 ``MedicineMqttService`` 复用 ``play_reminder`` TTS 链路、
  忙碌重试、关机中/``--mic`` skipped 规则，并写入本地 ``reminders`` 与
  ``events(source='local')`` 参与云同步；
- 依赖 ``STORE_ENABLE=1`` 与 ``SYNC_ENABLE=1``（由 ``start_medicine_service``
  检查）；默认关闭、缺配置/计划时告警降级回退 v1.0 基线；不新增常驻进程。

日志脱敏：仅输出 boxId/reminderId/scheduleId/状态/计数，不输出药名、剂量、
密钥、广播原文或蓝牙 MAC。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
import logging
import os
import re
import threading
import time as time_module
from zoneinfo import ZoneInfo

from . import medicine_presence, medicine_store

logger = logging.getLogger(__name__)

MAX_REMINDER_ID = 64
OVERFLOW_PREFIX_LEN = 47
OVERFLOW_HASH_LEN = 16
LOCAL_MSG_PREFIX = "cmpq25-"
LOCAL_EVENT_PREFIX = "cmpq25-evt-"

BOX_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SCHEDULE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
PLAN_WARN_INTERVAL_SEC = 300.0

_TZ_FALLBACKS = {
    "Asia/Shanghai": timezone(timedelta(hours=8), name="Asia/Shanghai"),
    "UTC": timezone.utc,
    "Etc/UTC": timezone.utc,
}
_TZ_CACHE: dict[str, object] = {}
_TZ_WARNED: set[str] = set()
_TZ_LOCK = threading.Lock()


def load_timezone(name: str):
    """解析计划时区（IANA 名称）；不可用时回落固定 UTC+8（Asia/Shanghai）。"""
    text = name.strip() if isinstance(name, str) and name.strip() else "Asia/Shanghai"
    with _TZ_LOCK:
        cached = _TZ_CACHE.get(text)
    if cached is not None:
        return cached
    tz = None
    try:
        tz = ZoneInfo(text)
    except Exception:
        tz = None
    if tz is None:
        tz = _TZ_FALLBACKS.get(text)
        if tz is None:
            with _TZ_LOCK:
                if text not in _TZ_WARNED:
                    _TZ_WARNED.add(text)
                    logger.warning(
                        "计划时区不可用（长度 %d），回落 Asia/Shanghai", len(text)
                    )
            tz = _TZ_FALLBACKS["Asia/Shanghai"]
    with _TZ_LOCK:
        _TZ_CACHE[text] = tz
    return tz


def compute_reminder_id(
    box_id: str, schedule_id: str, scheduled_local: datetime
) -> str:
    """双端确定性 reminderId（与药盒端规则一致）。

    - ``scheduled_local`` 须为计划时区下的带时区本地时刻；
    - 规范串 ``{boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}``；
    - ≤64 字符直接使用；超过时取规范串前 47 字符 + ``-`` + SHA-256(规范串
      UTF-8) 十六进制前 16 位（共 64 字符）。
    """
    if not isinstance(box_id, str) or not BOX_ID_RE.fullmatch(box_id):
        raise ValueError("invalid boxId")
    if not isinstance(schedule_id, str) or not SCHEDULE_ID_RE.fullmatch(
        schedule_id
    ):
        raise ValueError("invalid scheduleId")
    if not isinstance(scheduled_local, datetime) or scheduled_local.tzinfo is None:
        raise ValueError("scheduled_local must be timezone-aware")
    canonical = (
        f"{box_id}-{scheduled_local:%Y%m%d}-{scheduled_local:%H%M}-"
        f"{schedule_id}"
    )
    if len(canonical) <= MAX_REMINDER_ID:
        return canonical
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return (
        canonical[:OVERFLOW_PREFIX_LEN]
        + "-"
        + digest[:OVERFLOW_HASH_LEN]
    )


def local_event_ids(reminder_id: str) -> tuple[str, str]:
    """由 reminderId 派生本地 reminded 事件的确定性 msgId/eventId。"""
    digest = hashlib.sha256(
        ("xiaoyao-q25-local:" + reminder_id).encode("utf-8")
    ).hexdigest()
    return (
        f"{LOCAL_MSG_PREFIX}{digest[:32]}",
        f"{LOCAL_EVENT_PREFIX}{digest[:32]}",
    )


@dataclass(frozen=True)
class PlanSchedule:
    schedule_id: str
    hour: int
    minute: int
    days_of_week: frozenset[int]
    enabled: bool
    slot: int | None
    med_name: str | None
    dose_text: str | None


@dataclass(frozen=True)
class PlanSnapshot:
    box_id: str
    timezone_name: str
    timezone: object
    schedules: tuple[PlanSchedule, ...]


def parse_plan_snapshot(plan_row: dict | None) -> PlanSnapshot | None:
    """从 ``plans`` 行解析有效计划副本；非云端已确认或无效返回 None。"""
    if not isinstance(plan_row, dict):
        return None
    if plan_row.get("source") != "cloud_confirmed":
        return None
    box_id = plan_row.get("box_id")
    if not isinstance(box_id, str) or not BOX_ID_RE.fullmatch(box_id):
        return None
    try:
        payload = json.loads(plan_row.get("payload_json") or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    raw_tz = payload.get("timezone")
    if not isinstance(raw_tz, str) or not raw_tz.strip():
        raw_tz = plan_row.get("timezone")
    if not isinstance(raw_tz, str) or not raw_tz.strip():
        raw_tz = "Asia/Shanghai"
    raw_tz = raw_tz.strip()
    tz = load_timezone(raw_tz)
    raw_schedules = payload.get("schedules")
    if not isinstance(raw_schedules, list):
        return None
    schedules: list[PlanSchedule] = []
    for entry in raw_schedules:
        if not isinstance(entry, dict):
            continue
        schedule_id = entry.get("scheduleId")
        if not isinstance(schedule_id, str) or not SCHEDULE_ID_RE.fullmatch(
            schedule_id
        ):
            logger.warning(
                "忽略无效计划条目（boxId=%s，scheduleId 非法）", box_id
            )
            continue
        time_value = entry.get("time")
        if not isinstance(time_value, str):
            continue
        match = TIME_HHMM_RE.fullmatch(time_value.strip())
        if not match:
            logger.warning(
                "忽略无效计划条目（boxId=%s, scheduleId=%s，time 非 HH:MM）",
                box_id,
                schedule_id,
            )
            continue
        hour = int(match.group(1))
        minute = int(match.group(2))
        raw_days = entry.get("daysOfWeek")
        if raw_days is None:
            days = frozenset({1, 2, 3, 4, 5, 6, 7})
        elif isinstance(raw_days, list) and raw_days:
            parsed_days = {
                day
                for day in raw_days
                if isinstance(day, int)
                and not isinstance(day, bool)
                and 1 <= day <= 7
            }
            if not parsed_days:
                logger.warning(
                    "忽略无效计划条目（boxId=%s, scheduleId=%s，daysOfWeek 非法）",
                    box_id,
                    schedule_id,
                )
                continue
            days = frozenset(parsed_days)
        else:
            logger.warning(
                "忽略无效计划条目（boxId=%s, scheduleId=%s，daysOfWeek 非法）",
                box_id,
                schedule_id,
            )
            continue
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            enabled = True
        raw_slot = entry.get("slot")
        slot = (
            raw_slot
            if isinstance(raw_slot, int)
            and not isinstance(raw_slot, bool)
            and 1 <= raw_slot <= 99
            else None
        )
        med_name = entry.get("medName")
        dose_text = entry.get("doseText")
        schedules.append(
            PlanSchedule(
                schedule_id=schedule_id,
                hour=hour,
                minute=minute,
                days_of_week=days,
                enabled=enabled,
                slot=slot,
                med_name=med_name if isinstance(med_name, str) else None,
                dose_text=dose_text if isinstance(dose_text, str) else None,
            )
        )
    if not schedules:
        return None
    return PlanSnapshot(
        box_id=box_id,
        timezone_name=raw_tz,
        timezone=tz,
        schedules=tuple(schedules),
    )


@dataclass(frozen=True)
class LocalReminder:
    box_id: str
    reminder_id: str
    schedule_id: str
    scheduled_ts: str
    scheduled_local: datetime
    slot: int | None
    med_name: str | None
    dose_text: str | None
    late_sec: int
    msg_id: str
    event_id: str


class Q25Runtime:
    """Q-25 运行时：在场监控 + 本地计划调度（随 MedicineMqttService 启停）。"""

    def __init__(
        self,
        config: medicine_presence.Q25Config,
        store,
        *,
        scanner=None,
        allowed_box_ids: tuple[str, ...] = (),
        clock=None,
        wall_clock=None,
        submit_callback=None,
        on_change=None,
    ):
        self.config = config
        self.store = store
        self._clock = clock or time_module.monotonic
        self._wall_clock = wall_clock or (
            lambda: datetime.now(timezone.utc)
        )
        self._submit_callback = submit_callback
        self._external_on_change = on_change
        self._lock = threading.Lock()
        self._throttle: dict[str, float] = {}
        self._plan_cache: dict[str, tuple[str, PlanSnapshot | None]] = {}
        self._fired: set[str] = set()
        self._started = False
        self.monitor = medicine_presence.PresenceMonitor(
            config,
            scanner=scanner,
            allowed_box_ids=allowed_box_ids,
            clock=self._clock,
            wall_clock=self._wall_clock,
            on_change=self._handle_change,
        )
        self.stats: dict[str, int] = {
            "local_triggers": 0,
            "plan_missing_warnings": 0,
            "transitions": 0,
            "plan_parse_errors": 0,
        }

    # ---- 生命周期 ----
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.monitor.start()

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self.monitor.stop()

    @property
    def state_machine(self) -> medicine_presence.PresenceStateMachine:
        return self.monitor.state_machine

    def state_for(self, box_id: str) -> str:
        return self.monitor.state_machine.state_for(box_id)

    # ---- 计划副本（只读镜像） ----
    def _log_throttled(self, key: str, msg: str, *args) -> None:
        now = self._clock()
        last = self._throttle.get(key)
        if last is not None and now - last < PLAN_WARN_INTERVAL_SEC:
            return
        self._throttle[key] = now
        logger.warning(msg, *args)

    def plan_for(self, box_id: str) -> PlanSnapshot | None:
        """读取当前已确认计划副本快照（带缓存；缺失时脱敏告警降级）。"""
        row = None
        try:
            row = self.store.get_plan(box_id)
        except medicine_store.MedicineStoreError:
            self._log_throttled(
                f"plan_store_error:{box_id}",
                "Q-25 读取计划副本失败（boxId=%s），本次不触发本地提醒",
                box_id,
            )
            return None
        except Exception:
            self._log_throttled(
                f"plan_store_error:{box_id}",
                "Q-25 读取计划副本异常（boxId=%s），本次不触发本地提醒",
                box_id,
            )
            return None
        if row is None:
            with self._lock:
                self._plan_cache.pop(box_id, None)
            self.stats["plan_missing_warnings"] += 1
            self._log_throttled(
                f"plan_missing:{box_id}",
                "Q-25 缺少有效已确认计划副本（boxId=%s），已降级回退 v1.0 基线",
                box_id,
            )
            return None
        if row.get("source") != "cloud_confirmed":
            with self._lock:
                self._plan_cache.pop(box_id, None)
            self.stats["plan_missing_warnings"] += 1
            self._log_throttled(
                f"plan_source:{box_id}",
                "Q-25 计划副本来源非云端已确认（boxId=%s），不用于独立调度"
                "（纯本地修改不同步；已降级回退 v1.0 基线）",
                box_id,
            )
            return None
        sha = row.get("sha256") or ""
        with self._lock:
            cached = self._plan_cache.get(box_id)
            if cached is not None and cached[0] == sha:
                snapshot = cached[1]
            else:
                snapshot = None
        if cached is not None and cached[0] == sha:
            if snapshot is None:
                self.stats["plan_missing_warnings"] += 1
                self._log_throttled(
                    f"plan_invalid:{box_id}",
                    "Q-25 已确认计划副本无有效条目（boxId=%s），已降级回退 v1.0 基线",
                    box_id,
                )
            return snapshot
        snapshot = parse_plan_snapshot(row)
        with self._lock:
            self._plan_cache[box_id] = (sha, snapshot)
        if snapshot is None:
            self.stats["plan_missing_warnings"] += 1
            self._log_throttled(
                f"plan_invalid:{box_id}",
                "Q-25 已确认计划副本无有效条目（boxId=%s），已降级回退 v1.0 基线",
                box_id,
            )
        return snapshot

    def has_valid_plan(self, box_id: str) -> bool:
        return self.plan_for(box_id) is not None

    def should_be_silent(self, box_id: str) -> bool:
        """是否应完全静默（仅当 Q-25 启用、计划副本有效且 BOX_PRESENT）。"""
        if not self.config.enabled:
            return False
        if not self.has_valid_plan(box_id):
            return False
        return (
            self.state_for(box_id)
            == medicine_presence.STATE_BOX_PRESENT
        )

    # ---- 状态回调 ----
    def _handle_change(
        self, box_id: str, old: str, new: str, reason: str
    ) -> None:
        with self._lock:
            self.stats["transitions"] += 1
        callback = self._external_on_change
        if callback is not None:
            try:
                callback(box_id, old, new, reason)
            except Exception:
                logger.debug("Q-25 状态切换外部回调异常", exc_info=True)

    # ---- 轮询：在场 + 到点调度 ----
    def poll(self) -> None:
        self.monitor.poll()
        now_wall = self._wall_clock()
        if now_wall.tzinfo is None:
            now_wall = now_wall.replace(tzinfo=timezone.utc)
        for box_id, _key in self.config.pairing_keys:
            if (
                self.state_for(box_id)
                != medicine_presence.STATE_COMPANION_TAKEOVER
            ):
                continue
            snapshot = self.plan_for(box_id)
            if snapshot is None or not snapshot.schedules:
                continue
            self._fire_due(box_id, snapshot, now_wall)

    def _fire_due(
        self,
        box_id: str,
        snapshot: PlanSnapshot,
        now_wall: datetime,
    ) -> int:
        window = timedelta(seconds=self.config.due_window_sec)
        tz = snapshot.timezone
        earliest = now_wall - window
        local_dates = {
            now_wall.astimezone(tz).date(),
            earliest.astimezone(tz).date(),
        }
        fired = 0
        for schedule in snapshot.schedules:
            if not schedule.enabled:
                continue
            for local_date in sorted(local_dates):
                if local_date.isoweekday() not in schedule.days_of_week:
                    continue
                scheduled_local = datetime.combine(
                    local_date,
                    time(schedule.hour, schedule.minute),
                    tzinfo=tz,
                )
                due_utc = scheduled_local.astimezone(timezone.utc)
                if not (
                    due_utc <= now_wall <= due_utc + window
                ):
                    continue
                try:
                    reminder_id = compute_reminder_id(
                        box_id, schedule.schedule_id, scheduled_local
                    )
                except ValueError:
                    continue
                with self._lock:
                    if reminder_id in self._fired:
                        continue
                try:
                    existing = self.store.get_reminder(reminder_id)
                except Exception:
                    existing = None
                if existing is not None:
                    continue
                late_sec = max(
                    0, int((now_wall - due_utc).total_seconds())
                )
                msg_id, event_id = local_event_ids(reminder_id)
                reminder = LocalReminder(
                    box_id=box_id,
                    reminder_id=reminder_id,
                    schedule_id=schedule.schedule_id,
                    scheduled_ts=_format_utc(due_utc),
                    scheduled_local=scheduled_local,
                    slot=schedule.slot,
                    med_name=schedule.med_name,
                    dose_text=schedule.dose_text,
                    late_sec=late_sec,
                    msg_id=msg_id,
                    event_id=event_id,
                )
                handled = False
                callback = self._submit_callback
                if callback is not None:
                    try:
                        handled = bool(callback(reminder))
                    except Exception:
                        logger.exception(
                            "Q-25 本地提醒触发异常（boxId=%s, reminderId=%s）",
                            box_id,
                            reminder_id,
                        )
                        handled = False
                else:
                    handled = False
                if handled:
                    with self._lock:
                        self._fired.add(reminder_id)
                        if len(self._fired) > 1024:
                            self._fired.clear()
                        self.stats["local_triggers"] += 1
                    fired += 1
        return fired

    def snapshot(self) -> dict:
        """可观测快照（脱敏，仅状态/计数）。"""
        machine = self.state_machine
        return {
            "enabled": self.config.enabled,
            "states": machine.states(),
            "degraded": machine.degraded,
            "unavailable": self.monitor.unavailable,
            "stats": {
                **self.stats,
                "valid_frames": machine.stats["valid_frames"],
                "invalid_frames": machine.stats["invalid_frames"],
                "stale_frames": machine.stats["stale_frames"],
                "replay_rejected": machine.stats["replay_rejected"],
                "transitions": self.stats["transitions"],
            },
        }


def _format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
