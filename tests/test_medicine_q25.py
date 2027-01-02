"""Q-25 companion 独立提醒 + 分身在场切换离线单元测试（无真实 BLE/硬件/网络）。

覆盖：默认关闭与配置回落、认证帧与防伪造/重放/追踪边界、BLE 扫描器
可插拔与 fail-safe、在场状态机（阈值/滞回/防抖/广播丢失超时 T/初始态）、
BOX_PRESENT 完全静默与 skipped(box_present)、COMPANION_TAKEOVER 接管
（play_reminder/TTS/忙碌重试/--mic/关机中/本地 reminders+events 落盘与云同步）、
回场恢复静默、双端确定性 reminderId 与去重、计划副本镜像与开关依赖、
日志脱敏、missed 事件 detail 规范。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import random
import threading
from types import SimpleNamespace

import pytest

from companion import medicine
from companion import medicine_presence as presence
from companion import medicine_q25 as q25
from companion import medicine_store as ms
from companion import medicine_sync as sync_mod
from companion import remote
from companion.medicine_presence import (
    MANUFACTURER_COMPANY_ID,
    Q25Config,
    ScanObservation,
    STATE_BOX_PRESENT,
    STATE_COMPANION_TAKEOVER,
    ScannerUnavailable,
    build_auth_frame,
    load_q25_config,
)
from companion.medicine_store import MedicineStore, StoreConfig

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

KEY = bytes.fromhex("0123456789abcdef" * 4)
KEY_HEX = KEY.hex()
BOX = "box01"
PLAN_TS = datetime(2027, 1, 2, 0, 0, 0, tzinfo=timezone.utc)  # 08:00 Asia/Shanghai
RID_DEFAULT = "box01-20270102-0800-s1"
SECRET_MED = "秘密药名阿司匹林XYZ"
SECRET_DOSE = "两片半XYZ"


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------
class FakeClock:
    def __init__(self, now: float = 1000.0):
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeWallClock:
    def __init__(self, moment: datetime | None = None):
        self.moment = moment or PLAN_TS

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment = self.moment + timedelta(seconds=seconds)


class FakeMessage:
    def __init__(self, topic, payload, retain=False, qos=1):
        self.topic = topic
        self.qos = qos
        self.retain = retain
        if isinstance(payload, (bytes, bytearray)):
            self.payload = bytes(payload)
        else:
            self.payload = json.dumps(
                payload, ensure_ascii=False
            ).encode("utf-8")


class FakeClient:
    def __init__(self, config=None):
        self.config = config
        self.on_connect = None
        self.on_disconnect = None
        self.on_message = None
        self.subscribed = []
        self.published = []
        self.connect_async_calls = []
        self.disconnect_calls = 0
        self._stop_loop = threading.Event()
        self._lock = threading.Lock()

    def connect_async(self, host, port=1883, keepalive=60, **kwargs):
        self.connect_async_calls.append((host, port, keepalive))

    def loop_forever(self, timeout=1.0, retry_first_connection=False):
        self._stop_loop.wait(5.0)
        return 0

    def disconnect(self):
        self.disconnect_calls += 1
        self._stop_loop.set()
        return 0

    def subscribe(self, topics, qos=0, **kwargs):
        with self._lock:
            self.subscribed.append(topics)
        return (0, 1)

    def publish(self, topic, payload=None, qos=0, retain=False, **kwargs):
        with self._lock:
            self.published.append(
                {
                    "topic": topic,
                    "payload": bytes(payload or b""),
                    "qos": qos,
                    "retain": retain,
                }
            )
        return SimpleNamespace(rc=0)

    def simulate_connect(self, reason_code=0):
        assert self.on_connect is not None
        self.on_connect(self, None, SimpleNamespace(), reason_code, None)

    def deliver(self, topic, payload, retain=False, qos=1):
        assert self.on_message is not None
        self.on_message(
            self, None, FakeMessage(topic, payload, retain=retain, qos=qos)
        )

    def payloads(self, channel: str | None = None) -> list[dict]:
        out = []
        for item in self.published:
            if channel is not None and not item["topic"].endswith(
                "/" + channel
            ):
                continue
            out.append(json.loads(item["payload"].decode("utf-8")))
        return out

    def result_payloads(self) -> list[dict]:
        return self.payloads("reminder/result")


class FakeScanner:
    """可插拔假 BLE 扫描器：队列注入观测，可注入启动/轮询异常。"""

    def __init__(self):
        self.queue: list[ScanObservation] = []
        self.start_calls = 0
        self.stop_calls = 0
        self.fail_start: Exception | None = None
        self.fail_poll: Exception | None = None
        self.healthy = True
        self.started = False

    def start(self) -> None:
        self.start_calls += 1
        if self.fail_start is not None:
            raise self.fail_start
        self.started = True
        self.healthy = True

    def poll(self) -> list[ScanObservation]:
        if self.fail_poll is not None:
            raise self.fail_poll
        if not self.started:
            raise ScannerUnavailable("not started")
        out = list(self.queue)
        self.queue.clear()
        return out

    def stop(self) -> None:
        self.stop_calls += 1
        self.started = False


class FakeCloudClient:
    def __init__(self):
        self.push_calls: list[dict] = []
        self.plans_outcomes: list = []
        self.pull_calls: list = []

    def push_events(self, request: dict) -> dict:
        self.push_calls.append(json.loads(json.dumps(request)))
        return {
            "batchId": request.get("batchId"),
            "results": [
                {
                    "msgId": event["msgId"],
                    "status": "accepted",
                    "remoteId": index + 1,
                    "remoteReceivedAt": "2027-01-02T00:00:05Z",
                }
                for index, event in enumerate(request.get("events", []))
            ],
            "serverTime": "2027-01-02T00:00:05Z",
        }

    def pull_events(self, device_id: str, cursor: str | None, limit: int) -> dict:
        self.pull_calls.append((device_id, cursor, limit))
        return {"events": [], "nextCursor": cursor, "hasMore": False}

    def pull_plans(self, device_id: str, cursor: str | None, limit: int) -> dict:
        if self.plans_outcomes:
            outcome = self.plans_outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return {"plans": [], "nextCursor": cursor, "hasMore": False}


@pytest.fixture
def services():
    created = []
    yield created
    for svc in created:
        try:
            svc.stop()
        except Exception:
            pass


@pytest.fixture
def stores():
    created = []
    yield created
    for store in created:
        try:
            if not store.closed:
                store.close()
        except Exception:
            pass


def make_config(**overrides) -> Q25Config:
    values = {
        "enabled": True,
        "pairing_keys": ((BOX, KEY),),
        "rssi_near_dbm": -60,
        "rssi_far_dbm": -75,
        "debounce_samples": 3,
        "absence_timeout_sec": 15.0,
        "rotate_sec": 5,
        "replay_window_slices": 1,
        "clock_skew_slices": 1,
        "due_window_sec": 120,
    }
    values.update(overrides)
    return Q25Config(**values)


def make_store(tmp_path, wall, stores, **kwargs) -> MedicineStore:
    values = {
        "enabled": True,
        "db_path": str(tmp_path / "medicine.db"),
        "box_device_map": ((BOX, "medbox"),),
    }
    values.update(kwargs)
    store = MedicineStore(StoreConfig(**values), wall_clock=wall)
    stores.append(store)
    return store


def default_schedule(**overrides) -> dict:
    schedule = {
        "scheduleId": "s1",
        "slot": 1,
        "time": "08:00",
        "daysOfWeek": [1, 2, 3, 4, 5, 6, 7],
        "medName": SECRET_MED,
        "doseText": SECRET_DOSE,
        "instructions": "饭后",
        "enabled": True,
    }
    schedule.update(overrides)
    return schedule


def seed_plan(
    store: MedicineStore,
    *,
    box_id: str = BOX,
    schedules: list[dict] | None = None,
    source: str = "cloud_confirmed",
    timezone_name: str = "Asia/Shanghai",
    updated_ts: str = "2027-01-02T00:00:00Z",
    plan_version: int = 1,
):
    payload = {
        "timezone": timezone_name,
        "schedules": schedules if schedules is not None else [default_schedule()],
    }
    return store.upsert_plan(
        box_id,
        plan_version=plan_version,
        payload=payload,
        updated_ts=updated_ts,
        timezone=timezone_name,
        source=source,
        device_id="medbox",
        cloud_mirror=source == "cloud_confirmed",
    )


def make_q25_service(
    tmp_path,
    services,
    stores,
    *,
    wall: FakeWallClock | None = None,
    clock: FakeClock | None = None,
    scanner: FakeScanner | None = None,
    q25_config: Q25Config | None = None,
    store: MedicineStore | None = None,
    controller: remote.RemoteController | None = None,
    attach: bool = True,
    reminder_ttl_sec: float = 60.0,
    config_overrides: dict | None = None,
    box_ids=("box01",),
):
    wall = wall or FakeWallClock()
    clock = clock or FakeClock()
    store = store or make_store(tmp_path, wall, stores)
    controller = controller or remote.RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True
    )
    client = FakeClient()
    config_values = {
        "host": "127.0.0.1",
        "port": 1883,
        "use_tls": False,
        "box_ids": tuple(box_ids),
        "reminder_ttl_sec": float(reminder_ttl_sec),
        "tts_template": medicine.DEFAULT_TTS_TEMPLATE,
        "played_receipt": True,
        "log_redact": True,
        "time_sync_interval_sec": 0.0,
    }
    if config_overrides:
        config_values.update(config_overrides)
    config = medicine.MedicineConfig(**config_values)
    svc = medicine.MedicineMqttService(
        config,
        controller,
        client,
        clock=clock,
        wall_clock=wall,
        worker_interval=60.0,
        store=store,
    )
    runtime = None
    if attach:
        scanner = scanner or FakeScanner()
        runtime = q25.Q25Runtime(
            q25_config or make_config(),
            store,
            scanner=scanner,
            allowed_box_ids=config.box_ids,
            clock=clock,
            wall_clock=wall,
            submit_callback=svc.handle_local_reminder,
            on_change=svc.on_q25_presence_change,
        )
        svc.attach_q25(runtime)
    services.append(svc)
    svc.start()
    client.simulate_connect()
    return svc, controller, client, runtime, scanner, store, wall, clock


def make_sync_engine(store, wall, client=None, **overrides):
    values = {
        "enabled": True,
        "base_url": "https://cloud.example.test",
        "token": "secret-cloud-token-xyz",
        "allow_insecure": False,
        "interval_sec": 300.0,
        "batch_size": 100,
        "timeout_sec": 10.0,
        "backoff_max_sec": 300.0,
    }
    values.update(overrides)
    config = sync_mod.SyncConfig(**values)
    return sync_mod.MedicineSyncEngine(
        store,
        config,
        client or FakeCloudClient(),
        wall_clock=wall,
        rng=random.Random(0),
    )


# ---------------------------------------------------------------------------
# 广播构造辅助
# ---------------------------------------------------------------------------
def make_observation(
    wall: FakeWallClock,
    *,
    box_id: str = BOX,
    rssi: int = -50,
    key: bytes = KEY,
    key_epoch: int = 0,
    counter: int | None = None,
    rotate_sec: int = 5,
    company_id: int = MANUFACTURER_COMPANY_ID,
    mutate=None,
) -> ScanObservation:
    moment = wall()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if counter is None:
        counter = int(moment.timestamp() // rotate_sec)
    frame = build_auth_frame(
        box_id, key, key_epoch=key_epoch, counter=counter
    )
    if mutate is not None:
        frame = mutate(frame)
    return ScanObservation(
        rssi=rssi, manufacturer_id=company_id, data=frame
    )


def queue_obs(
    scanner: FakeScanner, wall: FakeWallClock, count: int = 1, **kwargs
) -> None:
    for _ in range(count):
        scanner.queue.append(make_observation(wall, **kwargs))


def bring_present(
    svc,
    scanner: FakeScanner,
    wall: FakeWallClock,
    *,
    rssi: int = -50,
    samples: int = 3,
) -> None:
    queue_obs(scanner, wall, samples, rssi=rssi)
    svc._poll_q25()
    assert svc.q25.state_for(BOX) == STATE_BOX_PRESENT


def box_trigger_payload(
    reminder_id: str = RID_DEFAULT,
    msg_id: str = "box-rem-1",
    *,
    med_name: str = SECRET_MED,
    dose_text: str = SECRET_DOSE,
    **overrides,
) -> dict:
    payload = {
        "schemaVersion": 1,
        "msgId": msg_id,
        "type": "reminder.triggered",
        "boxId": BOX,
        "ts": "2027-01-02T00:00:02Z",
        "reminderId": reminder_id,
        "scheduleId": "s1",
        "slot": 1,
        "medName": med_name,
        "doseText": dose_text,
        "scheduledTs": "2027-01-02T00:00:00Z",
        "lateSec": 2,
        "source": "local_plan",
        "localAlert": True,
    }
    payload.update(overrides)
    return payload


def deliver_trigger(client: FakeClient, payload: dict) -> None:
    client.deliver("xiaoyao/medicine/box01/reminder/triggered", payload)


def finish_playback(controller, rid: str, ok: bool = True) -> None:
    item = controller.poll_command()
    assert item is not None
    assert item["command"] == remote.COMMAND_PLAY_REMINDER
    assert item["params"]["reminderId"] == rid
    controller.note_announcement_finished(
        rid, ok, token=item.get("_announcementToken")
    )


# ---------------------------------------------------------------------------
# 1. 配置与默认关闭
# ---------------------------------------------------------------------------
def test_q25_default_disabled_and_invalid_enable(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_presence")
    assert load_q25_config({}) is None
    assert caplog.text == ""
    for value in ("0", "true", "yes", " 2 "):
        caplog.clear()
        assert load_q25_config({presence.Q25_ENABLE_ENV: value}) is None
        assert "仅值为 1" in caplog.text


def test_q25_config_parsing_and_invalid_fallbacks(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_presence")
    env = {
        presence.Q25_ENABLE_ENV: "1",
        presence.Q25_PAIRING_KEYS_ENV: f"box01:{KEY_HEX}",
        presence.Q25_RSSI_NEAR_ENV: "-55",
        presence.Q25_RSSI_FAR_ENV: "-70",
        presence.Q25_DEBOUNCE_ENV: "5",
        presence.Q25_ABSENCE_TIMEOUT_ENV: "20",
        presence.Q25_ROTATE_ENV: "10",
        presence.Q25_REPLAY_WINDOW_ENV: "2",
        presence.Q25_CLOCK_SKEW_ENV: "1",
        presence.Q25_DUE_WINDOW_ENV: "90",
    }
    cfg = load_q25_config(env)
    assert cfg is not None and cfg.enabled
    assert cfg.pairing_keys == ((BOX, KEY),)
    assert (cfg.rssi_near_dbm, cfg.rssi_far_dbm) == (-55, -70)
    assert cfg.debounce_samples == 5
    assert cfg.absence_timeout_sec == 20.0
    assert cfg.rotate_sec == 10
    assert cfg.replay_window_slices == 2
    assert cfg.clock_skew_slices == 1
    assert cfg.due_window_sec == 90
    assert KEY_HEX not in repr(cfg)

    # 缺失/非法密钥：告警且不泄露密钥内容
    caplog.clear()
    assert load_q25_config({presence.Q25_ENABLE_ENV: "1"}) is None
    assert "Q-25 未启用" in caplog.text
    caplog.clear()
    assert load_q25_config(
        {
            presence.Q25_ENABLE_ENV: "1",
            presence.Q25_PAIRING_KEYS_ENV: "box01:not-hex,box02:1234",
        }
    ) is None
    assert "not-hex" not in caplog.text

    # 阈值非法（近 <= 远）与越界回落默认
    caplog.clear()
    bad = {
        presence.Q25_ENABLE_ENV: "1",
        presence.Q25_PAIRING_KEYS_ENV: f"box01:{KEY_HEX}",
        presence.Q25_RSSI_NEAR_ENV: "-80",
        presence.Q25_RSSI_FAR_ENV: "-60",
        presence.Q25_DEBOUNCE_ENV: "99",
        presence.Q25_ABSENCE_TIMEOUT_ENV: "abc",
        presence.Q25_ROTATE_ENV: "0",
    }
    cfg2 = load_q25_config(bad)
    assert cfg2 is not None
    assert (cfg2.rssi_near_dbm, cfg2.rssi_far_dbm) == (-60, -75)
    assert cfg2.debounce_samples == 3
    assert cfg2.absence_timeout_sec == 15.0
    assert cfg2.rotate_sec == 5
    assert "组合无效" in caplog.text


# ---------------------------------------------------------------------------
# 2. 认证标识帧（防伪造/重放/追踪）
# ---------------------------------------------------------------------------
def test_auth_frame_codec_and_verification_security():
    moment = PLAN_TS
    counter = int(moment.timestamp() // 5)
    frame = build_auth_frame(BOX, KEY, key_epoch=3, counter=counter)
    assert len(frame) == presence.AUTH_FRAME_LEN == 14
    verified = presence.verify_auth_frame(frame, ((BOX, KEY),))
    assert verified is not None
    assert (verified.box_id, verified.key_epoch, verified.counter) == (
        BOX,
        3,
        counter,
    )
    # 密钥纪元不同 → 派生密钥与标签均不同
    assert presence.derive_epoch_key(KEY, BOX, 3) != presence.derive_epoch_key(
        KEY, BOX, 4
    )
    other_epoch = build_auth_frame(BOX, KEY, key_epoch=4, counter=counter)
    assert other_epoch != frame
    assert presence.verify_auth_frame(other_epoch, ((BOX, KEY),)).key_epoch == 4
    # 错误密钥/篡改标签/版本/长度/保留位/白名单
    assert (
        presence.verify_auth_frame(
            build_auth_frame(BOX, bytes([9]) * 32, key_epoch=3, counter=counter),
            ((BOX, KEY),),
        )
        is None
    )
    tampered = bytearray(frame)
    tampered[-1] ^= 0xFF
    assert presence.verify_auth_frame(bytes(tampered), ((BOX, KEY),)) is None
    bad_version = bytearray(frame)
    bad_version[0] = 0x20
    assert presence.verify_auth_frame(bytes(bad_version), ((BOX, KEY),)) is None
    bad_flags = bytearray(frame)
    bad_flags[0] |= 0x01
    assert presence.verify_auth_frame(bytes(bad_flags), ((BOX, KEY),)) is None
    assert presence.verify_auth_frame(frame[:-1], ((BOX, KEY),)) is None
    assert presence.verify_auth_frame(frame, ((BOX, KEY),), allowed_box_ids=("box02",)) is None
    # boxId 绑定：同密钥不同 boxId 派生不同标签
    assert presence.compute_auth_tag(KEY, BOX, 3, counter) != presence.compute_auth_tag(
        KEY, "box02", 3, counter
    )


def test_bluez_scanner_unavailable_without_tool_or_adapter(tmp_path):
    cfg = make_config()
    scanner = presence.BlueZScanner(cfg, which=lambda name: None)
    with pytest.raises(ScannerUnavailable):
        scanner.start()
    scanner2 = presence.BlueZScanner(
        cfg,
        which=lambda name: "/usr/bin/bluetoothctl",
        adapter_dir=str(tmp_path),  # 空目录：无 hci*
    )
    with pytest.raises(ScannerUnavailable):
        scanner2.start()


def test_bluez_scanner_parses_advertisement_stream():
    cfg = make_config()
    scanner = presence.BlueZScanner(cfg, which=lambda name: "/usr/bin/x")
    scanner._parse_stream(
        iter(
            [
                "Device AA:BB:CC:DD:EE:FF RSSI: -52\n",
                "ManufacturerData Key: 0xffff\n",
                "ManufacturerData Value: ff ff 10\n",
            ]
        )
    )
    obs = scanner._queue.get_nowait()
    assert obs.rssi == -52
    assert obs.manufacturer_id == 0xFFFF
    assert obs.data == b"\x10"


# ---------------------------------------------------------------------------
# 3. 在场状态机：阈值 + 滞回 + 防抖 + 超时 + 重放
# ---------------------------------------------------------------------------
def test_presence_state_machine_threshold_hysteresis_debounce_timeout():
    clock = FakeClock()
    wall = FakeWallClock()
    machine = presence.PresenceStateMachine(
        make_config(debounce_samples=3, absence_timeout_sec=10.0),
        clock=clock,
        wall_clock=wall,
    )
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    # 2 个近样本不足 3 → 仍接管
    for _ in range(2):
        assert machine.ingest_observation(
            make_observation(wall, rssi=-50), clock()
        )
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    # 第 3 个近样本 → BOX_PRESENT
    assert machine.ingest_observation(
        make_observation(wall, rssi=-50), clock()
    )
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    # 滞回带（-65 在 -75 与 -60 之间）：保持 PRESENT 且清零远计数
    for _ in range(5):
        machine.ingest_observation(make_observation(wall, rssi=-65), clock())
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    # 远样本 2 个 → 仍 PRESENT；第 3 个 → 接管
    machine.ingest_observation(make_observation(wall, rssi=-82), clock())
    machine.ingest_observation(make_observation(wall, rssi=-82), clock())
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    machine.ingest_observation(make_observation(wall, rssi=-82), clock())
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    # 重新回场
    for _ in range(3):
        machine.ingest_observation(make_observation(wall, rssi=-50), clock())
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    # 广播丢失超时 T=10s：9.9s 仍在场，10s 自动接管
    machine.expire(clock() + 9.9)
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    machine.expire(clock() + 10.0)
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    assert machine.stats["transitions"] >= 4


def test_presence_state_machine_replay_forgery_and_foreign_ignored():
    clock = FakeClock()
    wall = FakeWallClock()
    cfg = make_config(
        debounce_samples=1,
        replay_window_slices=2,
        clock_skew_slices=1,
        rotate_sec=5,
    )
    machine = presence.PresenceStateMachine(cfg, clock=clock, wall_clock=wall)
    current = int(wall().timestamp() // 5)
    # 伪造（错误密钥）高 RSSI 永不触发静默
    forged = make_observation(wall, rssi=-30, key=bytes([7]) * 32)
    for _ in range(5):
        assert machine.ingest_observation(forged, clock()) is False
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    assert machine.stats["invalid_frames"] >= 5
    # 非本协议厂商数据忽略
    foreign = make_observation(wall, rssi=-30, company_id=0x004C)
    assert machine.ingest_observation(foreign, clock()) is False
    assert machine.stats["ignored_foreign"] == 1
    # 计数器过期（窗口外）拒绝
    stale = make_observation(wall, rssi=-30, counter=current - 10)
    assert machine.ingest_observation(stale, clock()) is False
    assert machine.stats["stale_frames"] == 1
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    # 合法帧进入 PRESENT；同时间片重复广播可接受
    same_slice = make_observation(wall, rssi=-50, counter=current)
    assert machine.ingest_observation(same_slice, clock()) is True
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    assert machine.ingest_observation(same_slice, clock()) is True
    # 计数器回退（窗口内）判为重放并忽略
    replay = make_observation(wall, rssi=-50, counter=current - 1)
    assert machine.ingest_observation(replay, clock()) is False
    assert machine.stats["replay_rejected"] == 1
    # 落后时间片但仍在窗口内的旧 counter 不改状态
    assert machine.state_for(BOX) == STATE_BOX_PRESENT


def test_presence_state_machine_fail_safe_force_takeover():
    clock = FakeClock()
    wall = FakeWallClock()
    machine = presence.PresenceStateMachine(
        make_config(debounce_samples=1), clock=clock, wall_clock=wall
    )
    machine.ingest_observation(make_observation(wall, rssi=-50), clock())
    assert machine.state_for(BOX) == STATE_BOX_PRESENT
    machine.force_takeover()
    assert machine.state_for(BOX) == STATE_COMPANION_TAKEOVER
    assert machine.degraded is True
    assert machine.stats["degraded_events"] == 1
    assert machine.stats["transitions"] >= 2


# ---------------------------------------------------------------------------
# 4. 接管态：初始默认接管 + 本地独立提醒 + 事件落盘/云同步
# ---------------------------------------------------------------------------
def test_q25_initial_takeover_fires_local_reminder_plays_and_syncs(
    tmp_path, services, stores, caplog
):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store, schedules=[default_schedule(medName=SECRET_MED, doseText=SECRET_DOSE)])
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    # 初始态默认按不在场安全处理
    assert runtime.state_for(BOX) == STATE_COMPANION_TAKEOVER
    # 无广播也照常接管：到点触发本地独立提醒
    svc._poll_q25()
    item = controller.poll_command()
    assert item is not None
    assert item["command"] == remote.COMMAND_PLAY_REMINDER
    assert item["params"]["reminderId"] == RID_DEFAULT
    assert item["params"]["text"] == f"该吃药了：{SECRET_MED}，{SECRET_DOSE}"
    # 接管态本地提醒不产生 MQTT reminder/result 回执
    assert client.result_payloads() == []
    assert svc.stats["q25_local_triggers"] == 1

    # 本地 reminders + events(source=local) 已落盘
    row = store.get_reminder(RID_DEFAULT)
    assert row is not None
    assert row["box_id"] == BOX
    assert row["source"] == "local_companion"
    assert row["result"] == "accepted"
    msg_id, event_id = q25.local_event_ids(RID_DEFAULT)
    assert row["msg_id"] == msg_id
    event = store.get_event_by_msg(BOX, msg_id)
    assert event is not None
    assert event["type"] == "reminded"
    assert event["source"] == "local"
    assert event["raw_channel"] == "local"
    assert event["event_id"] == event_id
    assert event["sync_state"] == "pending"
    assert event["reminder_id"] == RID_DEFAULT
    detail = json.loads(event["detail_json"])
    assert detail["reminderId"] == RID_DEFAULT
    assert detail["scheduleId"] == "s1"
    assert detail["scheduledTs"] == "2027-01-02T00:00:00Z"
    assert detail["source"] == "local_companion"
    assert detail["tsSource"] == "synced"

    # 播报完成 → played（本地闭环，无 MQTT 回执）
    controller.note_announcement_finished(
        RID_DEFAULT, True, token=item.get("_announcementToken")
    )
    row = store.get_reminder(RID_DEFAULT)
    assert row["result"] == "played"
    assert row["played_at"] is not None
    assert client.result_payloads() == []
    assert svc.stats["q25_local_played"] == 1

    # 重复轮询不重复播报/不重复入库
    svc._poll_q25()
    assert controller.poll_command() is None
    assert store.get_reminder(RID_DEFAULT) is not None
    assert svc.stats["q25_local_triggers"] == 1

    # 参与云同步：sync_once 推送本地 reminded 事件
    cloud = FakeCloudClient()
    engine = make_sync_engine(store, wall, client=cloud)
    result = engine.sync_once()
    assert result.pushed >= 1
    pushed = [
        event
        for call in cloud.push_calls
        for event in call.get("events", [])
    ]
    local_pushed = [e for e in pushed if e["msgId"] == msg_id]
    assert len(local_pushed) == 1
    assert local_pushed[0]["type"] == "reminded"
    assert local_pushed[0]["ts"] == "2027-01-02T00:00:00Z"
    assert local_pushed[0]["medicine"] == SECRET_MED
    detail_text = local_pushed[0]["detail"]
    assert "local_companion" in detail_text
    assert RID_DEFAULT in detail_text
    assert store.get_event_by_msg(BOX, msg_id)["sync_state"] == "synced"

    # 日志脱敏：不含药名/剂量/密钥
    assert SECRET_MED not in caplog.text
    assert SECRET_DOSE not in caplog.text
    assert KEY_HEX not in caplog.text


# ---------------------------------------------------------------------------
# 5. BOX_PRESENT 完全静默 + skipped(box_present)
# ---------------------------------------------------------------------------
def test_q25_box_present_silent_and_skipped_box_present_receipt(
    tmp_path, services, stores, caplog
):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    bring_present(svc, scanner, wall)
    assert runtime.should_be_silent(BOX) is True

    deliver_trigger(
        client,
        box_trigger_payload(
            RID_DEFAULT, "m-present-1", med_name=SECRET_MED, dose_text=SECRET_DOSE
        ),
    )
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "box_present"
    assert results[0]["message"] == medicine.MSG_BOX_PRESENT
    assert "reminderId" in results[0]
    assert SECRET_MED not in json.dumps(results, ensure_ascii=False)
    # 不播报、不进入 播报队列
    assert controller.poll_command() is None
    assert svc.stats["box_present_skipped"] == 1
    assert svc.stats["q25_local_triggers"] == 0
    # 本地记录闭环：reminder 标记 skipped/box_present，事件仍入库
    row = store.get_reminder(RID_DEFAULT)
    assert row is not None
    assert row["result"] == "skipped"
    assert row["reason"] == "box_present"
    assert store.get_event_by_msg(BOX, "m-present-1") is not None
    assert SECRET_MED not in caplog.text
    assert SECRET_DOSE not in caplog.text


def test_q25_box_present_suppresses_independent_scheduler(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    bring_present(svc, scanner, wall)
    svc._poll_q25()
    assert controller.poll_command() is None
    assert store.get_reminder(RID_DEFAULT) is None
    assert svc.stats["q25_local_triggers"] == 0


def test_q25_absence_timeout_switches_to_takeover_and_fires(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    clock = FakeClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, clock=clock, store=store
    )
    bring_present(svc, scanner, wall)
    # 14s < T=15s：无广播仍在场，不触发本地提醒
    clock.advance(14.0)
    svc._poll_q25()
    assert runtime.state_for(BOX) == STATE_BOX_PRESENT
    assert controller.poll_command() is None
    # 16s >= T：广播丢失超时 → COMPANION_TAKEOVER，且在到点窗口内接管提醒
    clock.advance(2.0)
    svc._poll_q25()
    assert runtime.state_for(BOX) == STATE_COMPANION_TAKEOVER
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == RID_DEFAULT
    assert svc.stats["q25_local_triggers"] == 1


def test_q25_return_to_present_restores_silence_and_cancels_pending_local(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    clock = FakeClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    controller = remote.RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True
    )
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path,
        services,
        stores,
        wall=wall,
        clock=clock,
        store=store,
        controller=controller,
        reminder_ttl_sec=60.0,
    )
    # 接管态到点：设备忙碌（chatting）→ 本地提醒进入有限重试
    controller.begin_activity("chatting")
    svc._poll_q25()
    assert len(svc._pending_retries) == 1
    assert svc._pending_retries[0].local is True
    row = store.get_reminder(RID_DEFAULT)
    assert row is not None and row["result"] is None
    # 药盒回场：恢复静默并取消待播本地重试
    bring_present(svc, scanner, wall)
    assert runtime.state_for(BOX) == STATE_BOX_PRESENT
    assert svc._pending_retries == []
    row = store.get_reminder(RID_DEFAULT)
    assert row["result"] == "skipped"
    assert row["reason"] == "box_present"
    assert client.result_payloads() == []
    # 回场后收到药盒提醒 → skipped(box_present)，不播报
    deliver_trigger(
        client,
        box_trigger_payload("box01-20270102-0900-s2", "m-present-2"),
    )
    results = client.result_payloads()
    assert len(results) == 1
    assert (results[0]["result"], results[0]["reason"]) == (
        "skipped",
        "box_present",
    )
    controller.end_activity("idle")
    clock.advance(1.0)
    svc._process_pending_retries()
    assert controller.poll_command() is None


# ---------------------------------------------------------------------------
# 6. 伪造/无效广播不触发静默 + 仍按接管提醒
# ---------------------------------------------------------------------------
def test_q25_forged_broadcast_never_silences_and_takeover_reminds(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    for _ in range(6):
        scanner.queue.append(
            make_observation(wall, rssi=-30, key=bytes([5]) * 32)
        )
    scanner.queue.append(
        make_observation(wall, rssi=-30, mutate=lambda f: f[:-1] + b"\x00")
    )
    svc._poll_q25()
    assert runtime.state_for(BOX) == STATE_COMPANION_TAKEOVER
    assert runtime.should_be_silent(BOX) is False
    assert svc.stats["q25_invalid_frames"] >= 7
    # 伪造广播未抑制接管：到点本地提醒照常播报
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == RID_DEFAULT
    # 并且药盒提醒不被静默（按接管/非静默正常受理播报）
    deliver_trigger(
        client,
        box_trigger_payload("box01-20270102-0900-s9", "m-forged-1"),
    )
    results = client.result_payloads()
    assert results[-1]["result"] == "accepted"
    item2 = controller.poll_command()
    assert item2 is not None
    assert item2["params"]["reminderId"] == "box01-20270102-0900-s9"


# ---------------------------------------------------------------------------
# 7. BLE 异常/缺失 fail-safe 降级
# ---------------------------------------------------------------------------
def test_q25_ble_unavailable_fail_safe_takeover_and_recovery(
    tmp_path, services, stores, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine_presence")
    wall = FakeWallClock()
    clock = FakeClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    scanner = FakeScanner()
    scanner.fail_start = ScannerUnavailable("bluetoothctl 不可用")
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path,
        services,
        stores,
        wall=wall,
        clock=clock,
        scanner=scanner,
        store=store,
    )
    assert runtime.monitor.unavailable is True
    assert runtime.state_machine.degraded is True
    assert runtime.state_for(BOX) == STATE_COMPANION_TAKEOVER
    # 不影响主程序，接管提醒照常到点触发
    svc._poll_q25()
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == RID_DEFAULT
    assert "fail-safe" in caplog.text
    # BLE 恢复：到重试间隔后重启扫描并重新评估在场
    scanner.fail_start = None
    clock.advance(presence.SCANNER_RETRY_INTERVAL_SEC + 1.0)
    wall.advance(30.0)
    svc._poll_q25()
    assert runtime.monitor.unavailable is False
    bring_present(svc, scanner, wall)
    assert runtime.state_for(BOX) == STATE_BOX_PRESENT


def test_q25_scanner_poll_error_forces_takeover_and_resumes_v1_playback(
    tmp_path, services, stores, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine_presence")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    bring_present(svc, scanner, wall)
    scanner.fail_poll = RuntimeError("hci down")
    svc._poll_q25()
    assert runtime.state_for(BOX) == STATE_COMPANION_TAKEOVER
    assert runtime.state_machine.degraded is True
    assert runtime.monitor.unavailable is True
    # fail-safe 接管：到点本地独立提醒仍照常触发
    local_item = controller.poll_command()
    assert local_item is not None
    assert local_item["params"]["reminderId"] == RID_DEFAULT
    # 不静默：药盒提醒恢复 v1 受理播报
    deliver_trigger(
        client,
        box_trigger_payload("box01-20270102-0815-s3", "m-after-ble-fail"),
    )
    results = client.result_payloads()
    assert results[-1]["result"] == "accepted"
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == "box01-20270102-0815-s3"


# ---------------------------------------------------------------------------
# 8. 计划副本缺失/来源非法降级回退 v1 基线
# ---------------------------------------------------------------------------
def test_q25_missing_plan_degrades_to_v1_baseline(
    tmp_path, services, stores, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine_q25")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    # 即使收到合法在场广播，缺少有效计划副本也不进入静默
    bring_present(svc, scanner, wall)
    assert runtime.state_for(BOX) == STATE_BOX_PRESENT
    assert runtime.should_be_silent(BOX) is False
    deliver_trigger(client, box_trigger_payload(RID_DEFAULT, "m-no-plan"))
    results = client.result_payloads()
    assert results[-1]["result"] == "accepted"
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == RID_DEFAULT
    assert "缺少有效已确认计划副本" in caplog.text
    assert svc.stats["q25_plan_missing"] >= 1 or runtime.stats["plan_missing_warnings"] >= 1


def test_q25_non_cloud_plan_source_not_used_and_pure_local_not_synced(
    tmp_path, services, stores, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine_q25")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store, source="local_companion")
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    assert runtime.plan_for(BOX) is None
    assert runtime.should_be_silent(BOX) is False
    svc._poll_q25()
    assert controller.poll_command() is None
    assert "纯本地修改不同步" in caplog.text
    # 云同步仅推送事件、不推送计划（纯本地计划修改不外传）
    cloud = FakeCloudClient()
    engine = make_sync_engine(store, wall, client=cloud)
    engine.sync_once()
    assert all(
        "plans" not in call for call in cloud.push_calls
    )


# ---------------------------------------------------------------------------
# 9. 确定性 reminderId 与双端去重
# ---------------------------------------------------------------------------
def test_deterministic_reminder_id_format_timezone_and_overflow():
    tz = ZoneInfo("Asia/Shanghai")
    local = datetime(2027, 1, 2, 8, 0, tzinfo=tz)
    assert q25.compute_reminder_id("box01", "s1", local) == "box01-20270102-0800-s1"
    # 跨日：本地 01:00（Asia/Shanghai）对应 UTC 前一日 17:00，
    # reminderId 必须按计划时区本地日期/时刻派生
    early = datetime(2027, 1, 2, 1, 0, tzinfo=tz)
    utc_same = early.astimezone(timezone.utc)
    assert utc_same.strftime("%Y%m%d-%H%M") == "20270101-1700"
    assert q25.compute_reminder_id("box01", "s1", early) == "box01-20270102-0100-s1"
    assert q25.compute_reminder_id("box01", "s1", early) != "box01-20270101-1700-s1"
    # 并发/重复调用稳定
    assert q25.compute_reminder_id("box01", "s1", local) == q25.compute_reminder_id(
        "box01", "s1", local
    )
    # 超 64 字符：前 47 字符 + "-" + SHA-256 前 16 位十六进制
    box_id = "box" + "a" * 28
    schedule_id = "s" + "b" * 31
    canonical = f"{box_id}-20270102-0800-{schedule_id}"
    assert len(canonical) > 64
    expected = (
        canonical[:47]
        + "-"
        + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    )
    got = q25.compute_reminder_id(box_id, schedule_id, local)
    assert got == expected
    assert len(got) == 64
    # 不同输入不碰撞
    other_schedule = "s" + "c" * 31
    assert got != q25.compute_reminder_id(box_id, other_schedule, local)
    # 非法输入拒绝
    with pytest.raises(ValueError):
        q25.compute_reminder_id("box01", "bad id", local)
    with pytest.raises(ValueError):
        q25.compute_reminder_id("box01", "s1", datetime(2027, 1, 2, 8, 0))
    with pytest.raises(ValueError):
        q25.compute_reminder_id("BOXI", "s1", local)
    # 本地事件确定性 ID
    msg_id, event_id = q25.local_event_ids("box01-20270102-0800-s1")
    assert q25.local_event_ids("box01-20270102-0800-s1") == (msg_id, event_id)
    assert len(msg_id) <= 64 and len(event_id) <= 64
    assert medicine.ID_RE.fullmatch(msg_id)
    assert medicine.ID_RE.fullmatch(event_id)


def test_q25_local_and_box_same_reminder_id_dedupe(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    # 模拟药盒此前已触发并入库同一确定性 reminderId
    store.record_reminder(
        BOX,
        reminder_id=RID_DEFAULT,
        msg_id="pre-box-msg",
        schedule_id="s1",
        med_name=SECRET_MED,
        dose_text=SECRET_DOSE,
        scheduled_ts="2027-01-02T00:00:00Z",
        triggered_ts="2027-01-02T00:00:01Z",
        source="local_plan",
        local_alert=True,
        now=wall(),
    )
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    svc._poll_q25()
    assert controller.poll_command() is None
    assert svc.stats["q25_local_triggers"] == 0

    # 反向：本地先触发，随后药盒同 reminderId（不同 msgId）→ duplicate 不重播
    (tmp_path / "b").mkdir()
    store2 = make_store(tmp_path / "b", wall, stores)
    seed_plan(store2)
    svc2, controller2, client2, runtime2, scanner2, store2, wall2, clock2 = (
        make_q25_service(
            tmp_path / "b", services, stores, wall=wall, store=store2
        )
    )
    svc2._poll_q25()
    assert controller2.poll_command() is not None
    deliver_trigger(
        client2,
        box_trigger_payload(
            RID_DEFAULT, "late-box-msg", ts="2027-01-02T00:00:05Z"
        ),
    )
    results = client2.result_payloads()
    assert results[-1]["result"] == "duplicate"
    assert controller2.poll_command() is None


# ---------------------------------------------------------------------------
# 10. 计划副本镜像（云同步）+ start_medicine_service 开关依赖
# ---------------------------------------------------------------------------
def test_q25_plan_mirror_from_cloud_sync_drives_scheduler(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    cloud = FakeCloudClient()
    cloud.plans_outcomes.append(
        {
            "plans": [
                {
                    "id": 7,
                    "status": "confirmed",
                    "name": SECRET_MED,
                    "dose": SECRET_DOSE,
                    "times": ["08:00"],
                    "timezone": "Asia/Shanghai",
                    "planVersion": 1,
                    "updatedAt": "2027-01-02T00:00:00Z",
                }
            ],
            "nextCursor": None,
            "hasMore": False,
        }
    )
    engine = make_sync_engine(store, wall, client=cloud)
    engine.sync_once()
    plan = store.get_plan(BOX)
    assert plan is not None and plan["source"] == "cloud_confirmed"

    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    snapshot = runtime.plan_for(BOX)
    assert snapshot is not None
    assert [s.schedule_id for s in snapshot.schedules] == ["s-7"]
    svc._poll_q25()
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == "box01-20270102-0800-s-7"
    assert item["params"]["text"] == f"该吃药了：{SECRET_MED}，{SECRET_DOSE}"


def test_q25_pending_plan_ignored_for_scheduler(tmp_path, services, stores):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    cloud = FakeCloudClient()
    cloud.plans_outcomes.append(
        {
            "plans": [
                {
                    "id": 8,
                    "status": "pending",
                    "name": SECRET_MED,
                    "dose": SECRET_DOSE,
                    "times": ["08:00"],
                    "updatedAt": "2027-01-02T00:00:00Z",
                }
            ],
            "nextCursor": None,
            "hasMore": False,
        }
    )
    engine = make_sync_engine(store, wall, client=cloud)
    engine.sync_once()
    assert store.get_plan(BOX) is None
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store
    )
    assert runtime.plan_for(BOX) is None
    svc._poll_q25()
    assert controller.poll_command() is None


def _q25_env(overrides: dict | None = None) -> dict:
    env = {
        medicine.ENABLE_ENV: "1",
        medicine.HOST_ENV: "127.0.0.1",
        medicine.TLS_ENV: "0",
        medicine.USERNAME_ENV: "test-user",
        medicine.PASSWORD_ENV: "test-pass-0123456789",
    }
    if overrides:
        env.update(overrides)
    return env


def test_start_service_q25_requires_store_and_sync(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    q25_env = {
        presence.Q25_ENABLE_ENV: "1",
        presence.Q25_PAIRING_KEYS_ENV: f"box01:{KEY_HEX}",
    }
    controller = remote.RemoteController(speaker_ready=lambda: True)
    # 1) 缺 STORE_ENABLE/SYNC_ENABLE → 降级 v1
    svc = medicine.start_medicine_service(
        controller,
        _q25_env(q25_env),
        client_factory=lambda cfg: FakeClient(cfg),
        worker_interval=60.0,
        q25_scanner_factory=lambda cfg: FakeScanner(),
    )
    assert svc is not None
    try:
        assert svc.q25 is None
        assert "已降级回退 v1.0 基线" in caplog.text
    finally:
        svc.stop()

    # 2) 仅 STORE_ENABLE=1（缺 SYNC_ENABLE）→ 降级 v1
    caplog.clear()
    env2 = _q25_env(
        {
            **q25_env,
            ms.STORE_ENABLE_ENV: "1",
            ms.DB_PATH_ENV: str(tmp_path / "a" / "medicine.db"),
            ms.BOX_DEVICE_MAP_ENV: "box01:medbox",
        }
    )
    svc2 = medicine.start_medicine_service(
        remote.RemoteController(speaker_ready=lambda: True),
        env2,
        client_factory=lambda cfg: FakeClient(cfg),
        worker_interval=60.0,
        q25_scanner_factory=lambda cfg: FakeScanner(),
    )
    assert svc2 is not None
    try:
        assert svc2._store is not None
        assert svc2._sync_engine is None
        assert svc2.q25 is None
        assert "已降级回退 v1.0 基线" in caplog.text
    finally:
        svc2.stop()

    # 3) 缺配对密钥 → 配置无效降级
    caplog.clear()
    env3 = _q25_env(
        {
            presence.Q25_ENABLE_ENV: "1",
            ms.STORE_ENABLE_ENV: "1",
            ms.DB_PATH_ENV: str(tmp_path / "b" / "medicine.db"),
            ms.BOX_DEVICE_MAP_ENV: "box01:medbox",
            medicine.SYNC_ENABLE_ENV: "1",
        }
    )
    svc3 = medicine.start_medicine_service(
        remote.RemoteController(speaker_ready=lambda: True),
        env3,
        client_factory=lambda cfg: FakeClient(cfg),
        worker_interval=60.0,
        q25_scanner_factory=lambda cfg: FakeScanner(),
    )
    assert svc3 is not None
    try:
        assert svc3.q25 is None
        assert "已降级回退 v1.0 基线" in caplog.text
        assert KEY_HEX not in caplog.text
    finally:
        svc3.stop()


def test_start_service_q25_enabled_with_store_and_sync_attaches_runtime(
    tmp_path, caplog
):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    scanner = FakeScanner()
    env = _q25_env(
        {
            presence.Q25_ENABLE_ENV: "1",
            presence.Q25_PAIRING_KEYS_ENV: f"box01:{KEY_HEX}",
            ms.STORE_ENABLE_ENV: "1",
            ms.DB_PATH_ENV: str(tmp_path / "store" / "medicine.db"),
            ms.BOX_DEVICE_MAP_ENV: "box01:medbox",
            medicine.SYNC_ENABLE_ENV: "1",
            "XIAOYAO_MEDICINE_CLOUD_BASE_URL": "http://127.0.0.1:1",
            "XIAOYAO_MEDICINE_CLOUD_TOKEN": "secret-cloud-token-xyz",
            "XIAOYAO_MEDICINE_CLOUD_ALLOW_INSECURE": "1",
            "XIAOYAO_MEDICINE_SYNC_INTERVAL_SEC": "300",
            "XIAOYAO_MEDICINE_SYNC_TIMEOUT_SEC": "1",
        }
    )
    svc = medicine.start_medicine_service(
        remote.RemoteController(speaker_ready=lambda: True),
        env,
        client_factory=lambda cfg: FakeClient(cfg),
        worker_interval=60.0,
        q25_scanner_factory=lambda cfg: scanner,
    )
    assert svc is not None
    try:
        assert svc.q25 is not None
        assert scanner.started is True
        assert svc.q25.state_for(BOX) == STATE_COMPANION_TAKEOVER
        assert "Q-25 分身模式已启用" in caplog.text
        assert "secret-cloud-token-xyz" not in caplog.text
        assert KEY_HEX not in caplog.text
    finally:
        svc.stop()
    assert scanner.stop_calls >= 1


def test_start_service_q25_default_off_has_no_q25_side_effects(caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    svc = medicine.start_medicine_service(
        remote.RemoteController(speaker_ready=lambda: True),
        _q25_env(),
        client_factory=lambda cfg: FakeClient(cfg),
        worker_interval=60.0,
    )
    assert svc is not None
    try:
        assert svc.q25 is None
        assert "Q-25" not in caplog.text
    finally:
        svc.stop()


# ---------------------------------------------------------------------------
# 11. 本地提醒复用 v1 规则：忙碌重试 / --mic / 关机中 / busy_timeout
# ---------------------------------------------------------------------------
def test_q25_local_reminder_busy_retry_then_play(tmp_path, services, stores):
    wall = FakeWallClock()
    clock = FakeClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    controller = remote.RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True
    )
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path,
        services,
        stores,
        wall=wall,
        clock=clock,
        store=store,
        controller=controller,
        reminder_ttl_sec=10.0,
    )
    controller.begin_activity("chatting")
    svc._poll_q25()
    assert len(svc._pending_retries) == 1
    assert svc._pending_retries[0].local is True
    assert client.result_payloads() == []
    controller.end_activity("idle")
    clock.advance(1.0)
    svc._process_pending_retries()
    assert svc._pending_retries == []
    item = controller.poll_command()
    assert item is not None
    assert item["params"]["reminderId"] == RID_DEFAULT
    assert client.result_payloads() == []
    controller.note_announcement_finished(
        RID_DEFAULT, True, token=item.get("_announcementToken")
    )
    assert store.get_reminder(RID_DEFAULT)["result"] == "played"


def test_q25_local_reminder_busy_timeout_skips_without_mqtt(
    tmp_path, services, stores
):
    wall = FakeWallClock()
    clock = FakeClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    controller = remote.RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True
    )
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path,
        services,
        stores,
        wall=wall,
        clock=clock,
        store=store,
        controller=controller,
        reminder_ttl_sec=5.0,
    )
    controller.begin_activity("chatting")
    svc._poll_q25()
    assert len(svc._pending_retries) == 1
    clock.advance(6.0)
    svc._process_pending_retries()
    assert svc._pending_retries == []
    row = store.get_reminder(RID_DEFAULT)
    assert row["result"] == "skipped"
    assert row["reason"] == "busy_timeout"
    assert client.result_payloads() == []
    assert svc.stats["q25_local_skipped"] == 1


def test_q25_local_reminder_listening_mode_skipped(tmp_path, services, stores):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    controller = remote.RemoteController(
        initial_mode="listening",
        microphone_ready=lambda: True,
        speaker_ready=lambda: True,
    )
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path,
        services,
        stores,
        wall=wall,
        store=store,
        controller=controller,
    )
    svc._poll_q25()
    row = store.get_reminder(RID_DEFAULT)
    assert row["result"] == "skipped"
    assert row["reason"] == "listening_mode"
    assert client.result_payloads() == []
    assert controller.poll_command() is None
    # 事件仍写入本地存储
    msg_id, _event_id = q25.local_event_ids(RID_DEFAULT)
    assert store.get_event_by_msg(BOX, msg_id)["source"] == "local"


def test_q25_local_reminder_shutting_down_skipped(tmp_path, services, stores):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    seed_plan(store)
    controller = remote.RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path,
        services,
        stores,
        wall=wall,
        store=store,
        controller=controller,
    )
    assert (
        controller.dispatch_command(remote.COMMAND_SHUTDOWN, {})
        == remote.SHUTDOWN_ACCEPTED_MESSAGE
    )
    svc._poll_q25()
    row = store.get_reminder(RID_DEFAULT)
    assert row["result"] == "skipped"
    assert row["reason"] == "shutting_down"
    assert client.result_payloads() == []
    assert svc.stats["q25_local_skipped"] == 1


# ---------------------------------------------------------------------------
# 12. missed 事件（event 枚举 + detail 规范 + 补传）
# ---------------------------------------------------------------------------
def test_missed_event_known_and_detail_validation_realtime_and_catchup(
    tmp_path, services, stores
):
    assert "missed" in medicine.KNOWN_EVENTS
    assert medicine.map_event_to_cloud_type("missed") == "missed"
    wall = FakeWallClock()
    store = make_store(tmp_path, wall, stores)
    svc, controller, client, runtime, scanner, store, wall, clock = make_q25_service(
        tmp_path, services, stores, wall=wall, store=store, attach=False
    )
    detail = {
        "reminderId": RID_DEFAULT,
        "scheduleId": "s1",
        "scheduledTs": "2027-01-02T00:00:00Z",
        "source": "local_plan",
    }
    payload = {
        "schemaVersion": 1,
        "msgId": "m-missed-1",
        "type": "event",
        "boxId": BOX,
        "ts": "2027-01-02T00:30:00Z",
        "eventId": "evt-missed-1",
        "event": "missed",
        "slot": 1,
        "detail": detail,
    }
    client.deliver("xiaoyao/medicine/box01/event", payload)
    row = store.get_event_by_msg(BOX, "m-missed-1")
    assert row is not None
    assert row["type"] == "missed"
    assert row["reminder_id"] == RID_DEFAULT
    assert json.loads(row["detail_json"])["source"] == "local_plan"

    # 非法 detail 字段（实时 → 丢弃；补传 → rejected）
    bad_detail_payload = dict(payload)
    bad_detail_payload["msgId"] = "m-missed-bad"
    bad_detail_payload["eventId"] = "evt-missed-bad"
    bad_detail_payload["detail"] = {
        "reminderId": 123,
        "scheduledTs": "not-a-time",
    }
    client.deliver("xiaoyao/medicine/box01/event", bad_detail_payload)
    assert store.get_event_by_msg(BOX, "m-missed-bad") is None
    assert svc.stats["dropped_invalid"] >= 1

    good_item = {
        "cacheSeq": 1,
        "channel": "event",
        "payload": {
            **payload,
            "msgId": "m-missed-catch",
            "eventId": "evt-missed-catch",
        },
    }
    bad_item = {
        "cacheSeq": 2,
        "channel": "event",
        "payload": {
            **bad_detail_payload,
            "msgId": "m-missed-catch-bad",
            "eventId": "evt-missed-catch-bad",
        },
    }
    batch = {
        "schemaVersion": 1,
        "msgId": "batch-missed-1",
        "type": "sync.batch",
        "boxId": BOX,
        "ts": "2027-01-02T01:00:00Z",
        "batchId": "box01-batch-missed",
        "deviceId": "medbox",
        "fromSeq": 1,
        "toSeq": 2,
        "count": 2,
        "items": [good_item, bad_item],
    }
    client.deliver("xiaoyao/medicine/box01/sync/batch", batch)
    ack = client.payloads("sync/ack")[-1]
    assert ack["acceptedCount"] == 1
    assert ack["rejectedCount"] == 1
    # rejected 为终态，确认水位可推进到末条 cacheSeq
    assert ack["ackedSeq"] == 2
    assert ack["results"][0]["cacheSeq"] == 2
    assert ack["results"][0]["reason"] == "invalid_business_fields"
    assert store.get_event_by_msg(BOX, "m-missed-catch")["type"] == "missed"
    assert store.get_event_by_msg(BOX, "m-missed-catch-bad") is None
