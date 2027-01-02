"""离线补传接收侧（13.12）与 companion/medicine.py 集成离线测试。

覆盖：默认关闭与降级、订阅扩展、sync/hello、sync/batch 稀疏 cacheSeq、
msgId 幂等、先落盘后 ack、ack 紧凑与 4096B 上限、ackedSeq 不越过 error、
历史提醒不重播、重启恢复水位、sync/request、实时链路回归与日志脱敏。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import threading
import time
from types import SimpleNamespace

import pytest

from companion import main, medicine, medicine_store as ms, remote
from companion.medicine import (
    CATCHUP_MAX_ITEMS_ENV,
    ENABLE_ENV,
    HOST_ENV,
    ID_RE,
    MAX_PAYLOAD_BYTES,
    PASSWORD_ENV,
    TLS_ENV,
    USERNAME_ENV,
    MedicineConfig,
    MedicineMqttService,
    build_sync_ack_payload,
    build_sync_request_payload,
    start_medicine_service,
)
from companion.medicine_store import MedicineStore, StoreConfig
from companion.remote import RemoteController


class FakeWallClock:
    def __init__(self, moment: datetime | None = None):
        self.moment = moment or datetime(2027, 1, 2, 9, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment = self.moment + timedelta(seconds=seconds)


class FakeClock:
    def __init__(self, now: float = 1000.0):
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeMessage:
    def __init__(self, topic, payload, retain=False, qos=1):
        self.topic = topic
        if isinstance(payload, (bytes, bytearray)):
            self.payload = bytes(payload)
        elif isinstance(payload, str):
            self.payload = payload.encode("utf-8")
        else:
            self.payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.retain = retain
        self.qos = qos
        self.mid = 1


class FakeClient:
    def __init__(self, config=None):
        self.config = config
        self.on_connect = None
        self.on_disconnect = None
        self.on_message = None
        self.subscribed: list = []
        self.published: list[dict] = []
        self.disconnect_calls = 0
        self._stop_loop = threading.Event()
        self._lock = threading.Lock()
        self.on_publish_hook = None

    def connect_async(self, host, port=1883, keepalive=60, **kwargs):
        return None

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
        if self.on_publish_hook is not None:
            self.on_publish_hook(topic, payload)
        return SimpleNamespace(rc=0)

    def simulate_connect(self, reason_code=0):
        self.on_connect(self, None, SimpleNamespace(), reason_code, None)

    def deliver(self, topic, payload, retain=False, qos=1):
        self.on_message(
            self, None, FakeMessage(topic, payload, retain=retain, qos=qos)
        )

    def published_messages(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self.published]

    def payloads(self, channel: str) -> list[dict]:
        out = []
        for item in self.published_messages():
            if not item["topic"].endswith("/" + channel):
                continue
            out.append(json.loads(item["payload"].decode("utf-8")))
        return out

    def topics(self) -> list[str]:
        return [item["topic"] for item in self.published_messages()]


class RecordingSyncEngine:
    def __init__(self):
        self.notify_calls = 0
        self.events: list[str] = []

    def notify(self):
        self.notify_calls += 1
        self.events.append("notify")

    def start(self):
        self.events.append("start")
        return True

    def stop(self):
        self.events.append("stop")


def make_config(**overrides) -> MedicineConfig:
    values = {
        "host": "127.0.0.1",
        "port": 1883,
        "use_tls": False,
        "box_ids": ("box01",),
        "reminder_ttl_sec": 60.0,
        "tts_template": "该吃药了：{name}，{dose}",
        "played_receipt": True,
        "log_redact": True,
        "time_sync_interval_sec": 21600.0,
        "catchup_max_items": 5,
    }
    values.update(overrides)
    return MedicineConfig(**values)


def make_store(tmp_path, *, wall_clock=None, map_box=True, name="medicine.db"):
    values = {
        "enabled": True,
        "db_path": str(tmp_path / name),
    }
    if map_box:
        values["box_device_map"] = (("box01", "medbox"),)
    return MedicineStore(StoreConfig(**values), wall_clock=wall_clock or FakeWallClock())


@pytest.fixture
def services():
    created: list[MedicineMqttService] = []
    yield created
    for svc in created:
        try:
            svc.stop()
        except Exception:
            pass


def make_service(
    services,
    store,
    *,
    client=None,
    config=None,
    controller=None,
    wall=None,
    sync_engine=None,
    start=True,
    connect=True,
):
    if controller is None:
        controller = RemoteController(
            microphone_ready=lambda: True, speaker_ready=lambda: True
        )
    if config is None:
        config = make_config()
    if client is None:
        client = FakeClient(config)
    wall = wall or FakeWallClock()
    service = MedicineMqttService(
        config,
        controller,
        client,
        clock=FakeClock(),
        wall_clock=wall,
        worker_interval=60.0,
        store=store,
        sync_engine=sync_engine,
    )
    services.append(service)
    if start:
        service.start()
        if connect:
            client.simulate_connect()
    return service, controller, client, wall


def hello_payload(
    *,
    box_id: str = "box01",
    msg_id: str = "b01-synchello-0001",
    device_id: str = "medbox",
    from_seq: int = 1,
    to_seq: int = 5,
    pending_count: int = 3,
    ts: str = "2027-01-02T09:00:00Z",
    **extra,
) -> dict:
    payload = {
        "schemaVersion": 1,
        "msgId": msg_id,
        "type": "sync.hello",
        "boxId": box_id,
        "ts": ts,
        "deviceId": device_id,
        "fwVersion": "0.1.0",
        "protocolVersion": "1",
        "tsSource": "synced",
        "cache": {
            "fromSeq": from_seq,
            "toSeq": to_seq,
            "pendingCount": pending_count,
            "oldestTs": "2027-01-01T08:00:00Z",
            "newestTs": "2027-01-02T08:00:00Z",
        },
        "maxBatchItems": 5,
        "maxPayloadBytes": 4096,
        "channels": ["event", "reminder/triggered"],
    }
    payload.update(extra)
    return payload


def reminder_item(cache_seq: int, *, reminder_id: str | None = None, **overrides) -> dict:
    payload = {
        "schemaVersion": 1,
        "msgId": f"b01-rem-{cache_seq}",
        "type": "reminder.triggered",
        "boxId": "box01",
        "ts": f"2027-01-02T08:0{cache_seq}:02Z",
        "reminderId": reminder_id or f"box01-rem-{cache_seq}",
        "scheduleId": "s1",
        "slot": 1,
        "medName": "演示药名A",
        "doseText": "1片",
        "scheduledTs": f"2027-01-02T08:0{cache_seq}:00Z",
        "lateSec": 2,
        "source": "local_plan",
        "localAlert": True,
    }
    payload.update(overrides)
    return {
        "cacheSeq": cache_seq,
        "channel": "reminder/triggered",
        "payload": payload,
    }


def event_item(
    cache_seq: int,
    *,
    event: str = "pill_taken",
    event_id: str | None = None,
    **overrides,
) -> dict:
    payload = {
        "schemaVersion": 1,
        "msgId": f"b01-evt-{cache_seq}",
        "type": "event",
        "boxId": "box01",
        "ts": f"2027-01-02T08:1{cache_seq}:00Z",
        "eventId": event_id or f"evt-{cache_seq}",
        "event": event,
        "slot": 1,
        "detail": {"source": "sensor", "reminderId": "box01-rem-1"},
        "seq": cache_seq * 10,
    }
    payload.update(overrides)
    return {"cacheSeq": cache_seq, "channel": "event", "payload": payload}


def batch_payload(items: list[dict], *, batch_id: str = "box01-batch-0001", msg_id: str = "b01-syncbatch-0001", **overrides) -> dict:
    payload = {
        "schemaVersion": 1,
        "msgId": msg_id,
        "type": "sync.batch",
        "boxId": "box01",
        "ts": "2027-01-02T09:00:01Z",
        "batchId": batch_id,
        "deviceId": "medbox",
        "fromSeq": items[0]["cacheSeq"] if items else 0,
        "toSeq": items[-1]["cacheSeq"] if items else 0,
        "count": len(items),
        "items": items,
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. 开关矩阵 / 订阅 / 降级
# ---------------------------------------------------------------------------
def test_store_disabled_no_sync_subscribe_and_ignore_sync_topics(
    services, caplog
):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, _ = make_service(services, store=None)
    topics = [t for batch in client.subscribed for t, _ in batch]
    assert "xiaoyao/medicine/+/sync/hello" not in topics
    assert "xiaoyao/medicine/+/sync/batch" not in topics
    client.deliver(
        "xiaoyao/medicine/box01/sync/hello", hello_payload()
    )
    client.deliver(
        "xiaoyao/medicine/box01/sync/batch",
        batch_payload([event_item(1)]),
    )
    assert client.payloads("sync/ack") == []
    assert client.payloads("sync/request") == []
    assert service.stats["unknown_topic"] == 2
    assert "本地存储未启用" in caplog.text
    assert controller.poll_command() is None


def test_start_service_mqtt_disabled_ignores_store_flags_without_creating_db(
    tmp_path, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    db_path = tmp_path / "should-not-exist.db"
    env = {
        ms.STORE_ENABLE_ENV: "1",
        ms.DB_PATH_ENV: str(db_path),
        medicine.SYNC_ENABLE_ENV: "1",
    }
    controller = RemoteController(speaker_ready=lambda: True)
    assert start_medicine_service(controller, env) is None
    assert not db_path.exists()
    assert "已忽略" in caplog.text
    assert "should-not-exist" not in caplog.text


def test_start_service_sync_without_store_warns_and_stays_v1(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    env = _enabled_env(
        {
            medicine.SYNC_ENABLE_ENV: "1",
            ms.STORE_ENABLE_ENV: "",
        }
    )
    controller = RemoteController(speaker_ready=lambda: True)
    svc = start_medicine_service(
        controller, env, client_factory=lambda cfg: FakeClient(cfg), worker_interval=60.0
    )
    assert svc is not None
    try:
        assert svc._store is None
        assert svc._sync_engine is None
        assert "已保持关闭" in caplog.text
        client = svc._client
        client.simulate_connect()
        topics = [t for batch in client.subscribed for t, _ in batch]
        assert "xiaoyao/medicine/+/sync/batch" not in topics
    finally:
        svc.stop()


def test_start_service_store_enabled_subscribes_sync_and_sync_missing_config(
    tmp_path, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    db_path = tmp_path / "store" / "medicine.db"
    env = _enabled_env(
        {
            ms.STORE_ENABLE_ENV: "1",
            ms.DB_PATH_ENV: str(db_path),
            ms.BOX_DEVICE_MAP_ENV: "box01:medbox",
            medicine.SYNC_ENABLE_ENV: "1",  # 但云端 base url/token 缺失
            CATCHUP_MAX_ITEMS_ENV: "8",
        }
    )
    controller = RemoteController(speaker_ready=lambda: True)
    svc = start_medicine_service(
        controller, env, client_factory=lambda cfg: FakeClient(cfg), worker_interval=60.0
    )
    assert svc is not None
    try:
        assert db_path.exists()
        assert svc._store is not None
        assert svc._sync_engine is None
        assert svc.config.catchup_max_items == 8
        assert "云同步配置不完整" in caplog.text
        client = svc._client
        client.simulate_connect()
        topics = [t for batch in client.subscribed for t, _ in batch]
        assert "xiaoyao/medicine/+/sync/hello" in topics
        assert "xiaoyao/medicine/+/sync/batch" in topics
        hello = hello_payload(from_seq=1, to_seq=8, msg_id="hello-1")
        client.deliver("xiaoyao/medicine/box01/sync/hello", hello)
        assert svc._store.get_box("box01")["device_id"] == "medbox"
    finally:
        svc.stop()
    # 停止后 store 已 checkpoint 关闭，文件可重新打开
    reopened = MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    try:
        assert reopened.get_box("box01")["mode"] == "secondary"
    finally:
        reopened.close()


def test_start_service_store_open_failure_degrades_to_v1(tmp_path, caplog):
    caplog.set_level(logging.ERROR, logger="companion.medicine")
    bad_path = tmp_path / "as_directory"
    bad_path.mkdir()
    env = _enabled_env(
        {
            ms.STORE_ENABLE_ENV: "1",
            ms.DB_PATH_ENV: str(bad_path),
            medicine.SYNC_ENABLE_ENV: "1",
            "XIAOYAO_MEDICINE_CLOUD_BASE_URL": "https://cloud.example.test",
            "XIAOYAO_MEDICINE_CLOUD_TOKEN": "secret-token-xyz",
        }
    )
    controller = RemoteController(speaker_ready=lambda: True)
    svc = start_medicine_service(
        controller, env, client_factory=lambda cfg: FakeClient(cfg), worker_interval=60.0
    )
    assert svc is not None
    try:
        assert svc._store is None
        assert svc._sync_engine is None
        assert "本地存储打开/迁移失败" in caplog.text
        assert "secret-token-xyz" not in caplog.text
        client = svc._client
        client.simulate_connect()
        topics = [t for batch in client.subscribed for t, _ in batch]
        assert "xiaoyao/medicine/+/sync/batch" not in topics
    finally:
        svc.stop()


# ---------------------------------------------------------------------------
# 2. sync/hello
# ---------------------------------------------------------------------------
def test_sync_hello_records_box_and_gap_request(tmp_path, services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    store = make_store(tmp_path)
    try:
        service, controller, client, wall = make_service(services, store)
        client.deliver(
            "xiaoyao/medicine/box01/sync/hello",
            hello_payload(from_seq=1, to_seq=5, pending_count=3),
        )
        box = store.get_box("box01")
        assert box["device_id"] == "medbox"
        assert box["mode"] == "secondary"
        assert box["status"] == "online"
        assert box["fw_version"] == "0.1.0"
        assert box["protocol_version"] == "1"
        state = store.get_sync_state("box:box01", "box_catchup")
        cache_info = json.loads(state["cursor"])
        assert cache_info["fromSeq"] == 1
        assert cache_info["toSeq"] == 5
        assert cache_info["pendingCount"] == 3
        assert service.stats["sync_hello"] == 1
        assert "收到补传握手" in caplog.text
        assert "演示药名" not in caplog.text

        # 本地已确认水位 2，hello 声称 fromSeq=5 -> 缺口 3..4，发 sync/request
        store.record_box_catchup_watermark("box01", acked_seq=2, now=wall())
        client.deliver(
            "xiaoyao/medicine/box01/sync/hello",
            hello_payload(msg_id="hello-2", from_seq=5, to_seq=9),
        )
        requests = client.payloads("sync/request")
        assert len(requests) == 1
        req = requests[0]
        assert req["type"] == "sync.request"
        assert req["boxId"] == "box01"
        assert req["fromSeq"] == 3
        assert req["toSeq"] == 4
        assert req["reason"] == "gap_detected"
        assert ID_RE.fullmatch(req["msgId"])
        assert ID_RE.fullmatch(req["cmdId"])
        assert req["validUntil"] == "2027-01-02T09:05:00Z"
        published = [
            item
            for item in client.published_messages()
            if item["topic"].endswith("/sync/request")
        ]
        assert published[0]["qos"] == 1 and published[0]["retain"] is False

        # 衔接正常（last_acked_seq=2, fromSeq=3）不发 request
        client.deliver(
            "xiaoyao/medicine/box01/sync/hello",
            hello_payload(msg_id="hello-3", from_seq=3, to_seq=9),
        )
        assert len(client.payloads("sync/request")) == 1
    finally:
        store.close()


def test_sync_hello_validation_and_mapping_reject(tmp_path, services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)
        # deviceId 与映射不一致
        client.deliver(
            "xiaoyao/medicine/box01/sync/hello",
            hello_payload(device_id="other-device"),
        )
        box = store.get_box("box01")
        # 连接时 time/sync 已按映射建箱记录，但 hello 映射不一致被拒绝：
        # mode/status 未被更新，device_id 仍为显式映射值
        assert box["mode"] == "unknown"
        assert box["status"] == "unknown"
        assert box["device_id"] == "medbox"
        assert "映射/存储校验失败" in caplog.text
        # cache 非法
        bad = hello_payload(msg_id="h-bad")
        bad["cache"]["pendingCount"] = "x"
        client.deliver("xiaoyao/medicine/box01/sync/hello", bad)
        assert service.stats["dropped_invalid"] >= 2
        # 外层非法（type 不匹配 / boxId 不一致）直接丢弃
        mismatch = hello_payload(msg_id="h-type")
        mismatch["type"] = "sync.batch"
        client.deliver("xiaoyao/medicine/box01/sync/hello", mismatch)
        wrong_box = hello_payload(msg_id="h-box")
        wrong_box["boxId"] = "box02"
        client.deliver("xiaoyao/medicine/box01/sync/hello", wrong_box)
        assert store.get_box("box01")["mode"] == "unknown"
        assert client.payloads("sync/request") == []
        assert "演示药名" not in caplog.text
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3. sync/batch：稀疏 cacheSeq、幂等、历史提醒不重播、ack 紧凑
# ---------------------------------------------------------------------------
def test_sync_batch_sparse_seq_idempotent_history_not_replayed_real(
    tmp_path, services, caplog
):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    sync_engine = RecordingSyncEngine()
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall, sync_engine=sync_engine
        )
        items = [
            reminder_item(1),
            event_item(3),
            reminder_item(5),
        ]
        batch = batch_payload(items)
        client.deliver("xiaoyao/medicine/box01/sync/batch", batch)

        # 历史提醒不重播、不回 reminder/result
        assert controller.poll_command() is None
        assert client.payloads("reminder/result") == []
        assert client.payloads("sync/ack")
        acks = client.payloads("sync/ack")
        assert len(acks) == 1
        ack = acks[0]
        assert ack["type"] == "sync.ack"
        assert ack["batchId"] == "box01-batch-0001"
        assert ack["ackedSeq"] == 5
        assert ack["nextSeq"] == 6
        assert ack["acceptedCount"] == 3
        assert ack["duplicateCount"] == 0
        assert ack["conflictCount"] == 0
        assert ack["rejectedCount"] == 0
        assert ack["errorCount"] == 0
        assert "results" not in ack  # 全部 accepted 时省略 results[]
        assert ID_RE.fullmatch(ack["msgId"])

        # 事件已落盘（含稀疏 cacheSeq）
        assert store.count_events() == 3
        reminded = store.get_event_by_msg("box01", "b01-rem-1")
        assert reminded["type"] == "reminded"
        assert reminded["source"] == "box_catchup"
        assert reminded["raw_channel"] == "sync.batch"
        assert reminded["raw_event"] == "reminder.triggered"
        detail = json.loads(reminded["detail_json"])
        assert detail["cacheSeq"] == 1
        assert detail["catchup"] is True
        taken = store.get_event_by_msg("box01", "b01-evt-3")
        assert taken["type"] == "taken"
        assert taken["raw_event"] == "pill_taken"
        assert json.loads(taken["detail_json"])["cacheSeq"] == 3

        # 历史提醒 reminders 行：result 留空并标注历史
        rem = store.get_reminder("box01-rem-1")
        assert rem is not None
        assert rem["result"] is None
        assert rem["reason"] == "history_catchup"
        assert rem["med_name"] == "演示药名A"

        # 水位与同步通知
        state = store.get_sync_state("box:box01", "box_catchup")
        assert state["last_acked_seq"] == 5
        assert sync_engine.notify_calls >= 3

        # 重复批次（外层 msgId 不同，batchId 相同）-> 幂等 duplicate，ack results 仅列非 accepted
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(items, msg_id="b01-syncbatch-0002"),
        )
        acks = client.payloads("sync/ack")
        assert len(acks) == 2
        ack2 = acks[1]
        assert ack2["ackedSeq"] == 5
        assert ack2["acceptedCount"] == 0
        assert ack2["duplicateCount"] == 3
        assert len(ack2["results"]) == 3
        assert all(r["status"] == "duplicate" for r in ack2["results"])
        assert [r["cacheSeq"] for r in ack2["results"]] == [1, 3, 5]
        assert store.count_events() == 3
        assert controller.poll_command() is None
        assert client.payloads("reminder/result") == []

        # 日志脱敏：不含药名/剂量原文
        assert "演示药名A" not in caplog.text
        assert "1片" not in caplog.text
        assert "演示药名A" not in json.dumps(acks, ensure_ascii=False)
    finally:
        store.close()


def test_realtime_then_catchup_same_msg_is_duplicate_not_conflict(
    tmp_path, services
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    sync_engine = RecordingSyncEngine()
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall, sync_engine=sync_engine
        )
        # 实时 event 先到
        realtime = {
            "schemaVersion": 1,
            "msgId": "b01-evt-42",
            "type": "event",
            "boxId": "box01",
            "ts": "2027-01-02T08:03:15Z",
            "eventId": "evt-20270102-0042",
            "event": "pill_taken",
            "slot": 1,
            "detail": {"source": "sensor", "reminderId": "box01-2027-01-02-0800-s1"},
            "seq": 42,
        }
        client.deliver("xiaoyao/medicine/box01/event", realtime)
        assert store.count_events() == 1
        row = store.get_event_by_msg("box01", "b01-evt-42")
        assert row["source"] == "box_mqtt"
        assert row["sync_state"] == "pending"

        # 同一事件经补传再次到达（cacheSeq 写入 detail 但内容哈希稳定）
        catchup_item = {
            "cacheSeq": 7,
            "channel": "event",
            "payload": realtime,
        }
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([catchup_item], batch_id="box01-batch-42"),
        )
        ack = client.payloads("sync/ack")[0]
        assert ack["ackedSeq"] == 7
        assert ack["duplicateCount"] == 1
        assert ack["conflictCount"] == 0
        assert ack["results"][0]["status"] == "duplicate"
        assert store.count_events() == 1
        assert store.list_conflicts() == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. 结构 / 外键 / 逐项校验
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda p: p.__setitem__("count", 3), "count_mismatch"),
        (lambda p: p.__setitem__("fromSeq", 2), "range_mismatch"),
        (lambda p: p.__setitem__("toSeq", 99), "range_mismatch"),
        (
            lambda p: p["items"][1].__setitem__("cacheSeq", 1),
            "cache_seq_not_increasing",
        ),
        (
            lambda p: p["items"].extend(
                [event_item(4), event_item(5), event_item(6), event_item(7)]
            ),
            "too_many_items",
        ),
    ],
)
def test_sync_batch_structure_invalid_whole_batch_rejected(
    tmp_path, services, mutate, reason
):
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)
        items = [event_item(1), event_item(3)]
        batch = batch_payload(items)
        mutate(batch)
        if reason == "too_many_items":
            batch["count"] = len(batch["items"])
            batch["fromSeq"] = batch["items"][0]["cacheSeq"]
            batch["toSeq"] = batch["items"][-1]["cacheSeq"]
        client.deliver("xiaoyao/medicine/box01/sync/batch", batch)
        acks = client.payloads("sync/ack")
        assert len(acks) == 1
        ack = acks[0]
        assert ack["ackedSeq"] == 0
        assert ack["rejectedCount"] == len(batch["items"])
        assert len(ack["results"]) == len(batch["items"])
        assert all(
            r["status"] == "rejected" and r["reason"] == reason
            for r in ack["results"]
        )
        assert ack["acceptedCount"] == 0
        assert store.count_events() == 0
        state = store.get_sync_state("box:box01", "box_catchup")
        assert state is None or state["last_acked_seq"] in (None, 0)
    finally:
        store.close()


def test_sync_batch_outer_invalid_device_and_batch_id_dropped_no_ack(
    tmp_path, services
):
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)
        good = batch_payload([event_item(1)])
        # 外层类型/结构不合法
        cases = []
        for mutate in (
            lambda p: p.__setitem__("type", "sync.hello"),
            lambda p: p.__setitem__("boxId", "box02"),
            lambda p: p.__setitem__("schemaVersion", 2),
            lambda p: p.__setitem__("deviceId", "other-device"),
            lambda p: p.pop("batchId"),
            lambda p: p.__setitem__("batchId", "bad batch id"),
            lambda p: p.__setitem__("items", []),
        ):
            payload = json.loads(json.dumps(good))
            mutate(payload)
            cases.append(payload)
        for payload in cases:
            client.deliver("xiaoyao/medicine/box01/sync/batch", payload)
        assert client.payloads("sync/ack") == []
        assert store.count_events() == 0
        assert store.get_sync_state("box:box01", "box_catchup") is None
    finally:
        store.close()


def test_sync_batch_item_level_rejections_and_sparse_watermark(
    tmp_path, services
):
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)
        unknown = event_item(1)
        unknown["channel"] = "unknown/channel"
        good = event_item(3)
        bad_envelope = event_item(5)
        bad_envelope["payload"]["boxId"] = "box02"
        bad_business = event_item(6)
        bad_business["payload"]["slot"] = 100
        unknown_event = event_item(7, event="future_event_xyz")
        items = [unknown, good, bad_envelope, bad_business, unknown_event]
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(items, batch_id="box01-batch-reject"),
        )
        ack = client.payloads("sync/ack")[0]
        assert ack["ackedSeq"] == 7  # rejected 为终态，允许稀疏
        assert ack["acceptedCount"] == 1
        assert ack["rejectedCount"] == 4
        assert ack["errorCount"] == 0
        by_seq = {r["cacheSeq"]: r for r in ack["results"]}
        assert by_seq[1]["reason"] == "unknown_channel"
        assert by_seq[5]["reason"] == "invalid_envelope"
        assert by_seq[6]["reason"] == "invalid_business_fields"
        assert by_seq[7]["reason"] == "unknown_event"
        assert all(r["status"] == "rejected" for r in by_seq.values())
        assert "3" not in [str(k) for k in by_seq]
        assert store.count_events() == 1
        assert store.get_event_by_msg("box01", "b01-evt-3") is not None
        assert store.get_event_by_msg("box01", "b01-evt-1") is None
        assert store.get_event_by_msg("box01", "b01-evt-7") is None
        assert "演示药名A" not in json.dumps(ack, ensure_ascii=False)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. 先落盘后 ack / error 水位 / store 失败
# ---------------------------------------------------------------------------
def test_persist_before_ack_observes_committed_rows(tmp_path, services):
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)
        observed = {}

        def hook(topic, payload):
            if topic.endswith("/sync/ack"):
                observed["count"] = store.count_events()
                observed["ack"] = json.loads(payload.decode("utf-8"))
                observed["watermark"] = store.get_sync_state(
                    "box:box01", "box_catchup"
                )["last_acked_seq"]

        client.on_publish_hook = hook
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([event_item(1), event_item(2)]),
        )
        # hook 在 publish 调用时触发：此时事件与水位均已提交
        assert observed["count"] == 2
        assert observed["watermark"] == 2
        assert observed["ack"]["ackedSeq"] == 2
    finally:
        store.close()


def test_store_error_item_blocks_watermark_but_later_items_still_reported(
    tmp_path, services, caplog
):
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)
        original = store.ingest_event
        call_count = {"n": 0}

        def flaky(event):
            call_count["n"] += 1
            if event.msg_id == "b01-evt-2":
                raise ms.MedicineStoreError("store_write_failed")
            return original(event)

        store.ingest_event = flaky
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([event_item(1), event_item(2), event_item(3)]),
        )
        acks = client.payloads("sync/ack")
        assert len(acks) == 1
        ack = acks[0]
        assert ack["ackedSeq"] == 1  # 不越过 error 项
        assert ack["nextSeq"] == 2
        assert ack["acceptedCount"] == 2  # seq 3 仍落盘并计数
        assert ack["errorCount"] == 1
        assert ack["retryAfterMs"] == medicine.CATCHUP_ACK_RETRY_AFTER_MS
        assert ack["results"] == [
            {
                "cacheSeq": 2,
                "channel": "event",
                "msgId": "b01-evt-2",
                "status": "error",
                "reason": "store_error",
            }
        ]
        assert store.count_events() == 2
        assert store.get_event_by_msg("box01", "b01-evt-2") is None
        assert store.get_sync_state("box:box01", "box_catchup")["last_acked_seq"] == 1
        # 药盒从缺口 2 重传：幂等补齐
        store.ingest_event = original
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(
                [event_item(2), event_item(3)],
                batch_id="box01-batch-retry",
                fromSeq=2,
                toSeq=3,
            ),
        )
        ack2 = client.payloads("sync/ack")[-1]
        assert ack2["ackedSeq"] == 3
        assert ack2["acceptedCount"] == 1
        assert ack2["duplicateCount"] == 1
        assert store.count_events() == 3
        assert store.get_sync_state("box:box01", "box_catchup")["last_acked_seq"] == 3
    finally:
        store.close()


def test_watermark_update_failure_skips_ack(tmp_path, services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)

        def boom(*args, **kwargs):
            raise ms.MedicineStoreError("store_write_failed")

        store.record_box_catchup_watermark = boom
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([event_item(1)]),
        )
        assert client.payloads("sync/ack") == []
        assert "本次不发送 sync/ack" in caplog.text
        # 事件本身已提交，药盒重试时按 duplicate 幂等
        assert store.count_events() == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. ack 紧凑与 4096 字节上限
# ---------------------------------------------------------------------------
def test_ack_compact_omits_results_and_worst_case_under_4096(tmp_path, services):
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(
            services, store, config=make_config(catchup_max_items=10)
        )
        # 全部 accepted：无 results[]
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([event_item(i) for i in range(1, 6)]),
        )
        ack = client.payloads("sync/ack")[0]
        assert "results" not in ack
        raw = client.published_messages()
        raw_ack = [
            item for item in raw if item["topic"].endswith("/sync/ack")
        ][0]
        assert len(raw_ack["payload"]) <= MAX_PAYLOAD_BYTES

        # 最坏情况：10 项全部 rejected，msgId 64 字符、channel 32 字符
        worst_items = []
        long_msg_id = "m" * 64
        long_channel = "c" * 32
        for seq in range(1, 11):
            worst_items.append(
                {
                    "cacheSeq": seq,
                    "channel": long_channel,
                    "payload": {"msgId": long_msg_id},
                }
            )
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(worst_items, batch_id="box01-batch-worst"),
        )
        raw_ack = [
            item
            for item in client.published_messages()
            if item["topic"].endswith("/sync/ack")
        ][-1]
        assert len(raw_ack["payload"]) <= MAX_PAYLOAD_BYTES
        ack = json.loads(raw_ack["payload"].decode("utf-8"))
        assert ack["rejectedCount"] == 10
        assert len(ack["results"]) == 10
        assert all(r["reason"] == "unknown_channel" for r in ack["results"])
        assert len(raw_ack["payload"]) < 4096
    finally:
        store.close()


def test_ack_builder_defaults_and_request_builder():
    ack = build_sync_ack_payload(
        "box01",
        "batch-1",
        3,
        accepted=2,
        duplicate=1,
        results=[],
        next_seq=4,
        now=datetime(2027, 1, 2, 9, 0, 0, tzinfo=timezone.utc),
        msg_id="cmp-syncack-fixed",
    )
    assert "results" not in ack
    assert ack["ackedSeq"] == 3
    assert ack["nextSeq"] == 4
    assert ack["msgId"] == "cmp-syncack-fixed"
    assert ack["ts"] == "2027-01-02T09:00:00Z"
    assert "retryAfterMs" not in ack
    ack_err = build_sync_ack_payload(
        "box01",
        "batch-1",
        0,
        error=1,
        results=[{"cacheSeq": 1, "channel": "event", "msgId": "m", "status": "error", "reason": "store_error"}],
        retry_after_ms=1000,
    )
    assert ack_err["retryAfterMs"] == 1000
    req = build_sync_request_payload(
        "box01",
        from_seq=4,
        to_seq=5,
        now=datetime(2027, 1, 2, 9, 0, 0, tzinfo=timezone.utc),
    )
    assert req["type"] == "sync.request"
    assert req["reason"] == "gap_detected"
    assert req["fromSeq"] == 4 and req["toSeq"] == 5


# ---------------------------------------------------------------------------
# 7. 重启恢复 / 游标持久化
# ---------------------------------------------------------------------------
def test_restart_recovers_watermark_and_idempotency(tmp_path, services):
    db_path = tmp_path / "medicine.db"
    wall = FakeWallClock()
    store1 = MedicineStore(
        StoreConfig(
            enabled=True,
            db_path=str(db_path),
            box_device_map=(("box01", "medbox"),),
        ),
        wall_clock=wall,
    )
    service1, controller1, client1, _ = make_service(services, store1, wall=wall)
    client1.deliver(
        "xiaoyao/medicine/box01/sync/batch",
        batch_payload([event_item(1), event_item(2)], batch_id="b-1"),
    )
    assert client1.payloads("sync/ack")[0]["ackedSeq"] == 2
    service1.stop()
    assert store1.closed is True

    # 重启：新 store/服务，读取上次水位
    store2 = MedicineStore(
        StoreConfig(
            enabled=True,
            db_path=str(db_path),
            box_device_map=(("box01", "medbox"),),
        ),
        wall_clock=wall,
    )
    try:
        service2, controller2, client2, _ = make_service(
            services, store2, wall=wall
        )
        state = store2.get_sync_state("box:box01", "box_catchup")
        assert state["last_acked_seq"] == 2
        # 重发旧批次：idempotent duplicate
        client2.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([event_item(1), event_item(2)], batch_id="b-1"),
        )
        ack_old = client2.payloads("sync/ack")[0]
        assert ack_old["duplicateCount"] == 2
        assert ack_old["ackedSeq"] == 2
        # 增量续传 seq 3
        client2.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(
                [event_item(3)],
                batch_id="b-2",
                fromSeq=3,
                toSeq=3,
            ),
        )
        ack_new = client2.payloads("sync/ack")[1]
        assert ack_new["acceptedCount"] == 1
        assert ack_new["ackedSeq"] == 3
        assert store2.get_sync_state("box:box01", "box_catchup")["last_acked_seq"] == 3
        # hello 报 fromSeq=6 -> 缺口 4..5
        client2.deliver(
            "xiaoyao/medicine/box01/sync/hello",
            hello_payload(msg_id="hello-restart", from_seq=6, to_seq=9),
        )
        req = client2.payloads("sync/request")
        assert len(req) == 1
        assert req[0]["fromSeq"] == 4
        assert req[0]["toSeq"] == 5
        service2.stop()
    finally:
        if not store2.closed:
            store2.close()


# ---------------------------------------------------------------------------
# 8. 实时链路回归（store 启用时 v1 播报/回执/状态/时间同步不变）
# ---------------------------------------------------------------------------
class RecordingSpeaker:
    def __init__(self, available=True, result=True):
        self._available = available
        self._result = result
        self.spoken: list[str] = []

    def available(self):
        return self._available

    def speak(self, text, stop_event=None):
        self.spoken.append(text)
        return self._result


def test_realtime_flow_with_store_keeps_playback_and_records_ledger(
    tmp_path, services, caplog
):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    sync_engine = RecordingSyncEngine()
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall, sync_engine=sync_engine
        )
        # status / heartbeat
        status = {
            "schemaVersion": 1,
            "msgId": "st-1",
            "type": "status",
            "boxId": "box01",
            "ts": "2027-01-02T09:00:00Z",
            "state": "online",
            "fwVersion": "0.1.0",
            "protocolVersion": "1",
            "tsSource": "synced",
            "capabilities": {"lidSensor": True},
        }
        client.deliver("xiaoyao/medicine/box01/status", status, retain=True)
        box = store.get_box("box01")
        assert box["mode"] == "secondary"
        assert box["status"] == "online"
        heartbeat = {
            "schemaVersion": 1,
            "msgId": "hb-1",
            "type": "heartbeat",
            "boxId": "box01",
            "ts": "2027-01-02T09:00:10Z",
            "uptimeSec": 100,
        }
        client.deliver("xiaoyao/medicine/box01/heartbeat", heartbeat)
        assert store.get_box("box01")["last_seen_ts"] == "2027-01-02T09:00:00Z"

        # 实时提醒：播报链路保持 v1，且写入 events/reminders 并通知云同步
        trigger = {
            "schemaVersion": 1,
            "msgId": "b01-rem-live",
            "type": "reminder.triggered",
            "boxId": "box01",
            "ts": "2027-01-02T08:00:02Z",
            "reminderId": "box01-live-1",
            "scheduleId": "s1",
            "slot": 1,
            "medName": "阿司匹林",
            "doseText": "1片",
            "scheduledTs": "2027-01-02T08:00:00Z",
            "lateSec": 2,
        }
        client.deliver("xiaoyao/medicine/box01/reminder/triggered", trigger)
        results = client.payloads("reminder/result")
        assert [r["result"] for r in results] == ["accepted"]
        item = controller.poll_command()
        assert item["command"] == remote.COMMAND_PLAY_REMINDER
        assert "阿司匹林" not in caplog.text
        rem = store.get_reminder("box01-live-1")
        assert rem is not None
        assert rem["result"] == "accepted"
        assert rem["reason"] != "history_catchup"
        event = store.get_event_by_msg("box01", "b01-rem-live")
        assert event["type"] == "reminded"
        assert event["source"] == "box_mqtt"
        assert event["sync_state"] == "pending"
        notified_before = sync_engine.notify_calls
        assert notified_before >= 1

        # 播报完成 -> played 回执并更新 reminders
        speaker = RecordingSpeaker()
        main._play_remote_announcement(item, speaker, controller)
        assert speaker.spoken == ["该吃药了：阿司匹林，1片"]
        results = client.payloads("reminder/result")
        assert [r["result"] for r in results] == ["accepted", "played"]
        rem = store.get_reminder("box01-live-1")
        assert rem["result"] == "played"
        assert rem["played_at"] is not None
        assert rem["result_msg_id"] == results[1]["msgId"]
        assert "阿司匹林" not in json.dumps(results, ensure_ascii=False)

        # event 实时写入
        event_payload = {
            "schemaVersion": 1,
            "msgId": "b01-evt-live",
            "type": "event",
            "boxId": "box01",
            "ts": "2027-01-02T08:03:15Z",
            "eventId": "evt-live-1",
            "event": "pill_taken",
            "slot": 1,
            "detail": {"source": "sensor"},
            "seq": 42,
        }
        client.deliver("xiaoyao/medicine/box01/event", event_payload)
        row = store.get_event_by_msg("box01", "b01-evt-live")
        assert row["type"] == "taken"
        assert row["event_id"] == "evt-live-1"
        assert row["source"] == "box_mqtt"
        assert row["sync_state"] == "pending"
        # 重复实时 msgId 不重复入库
        client.deliver("xiaoyao/medicine/box01/event", event_payload)
        assert store.count_events() == 2

        # time/sync ack 记录
        syncs = client.payloads("time/sync")
        assert syncs
        ack_payload = {
            "schemaVersion": 1,
            "msgId": "ack-time-1",
            "type": "ack",
            "boxId": "box01",
            "ts": "2027-01-02T09:00:20Z",
            "cmdId": syncs[-1]["cmdId"],
            "cmd": "time.sync",
            "result": "ok",
            "tsSource": "synced",
        }
        client.deliver("xiaoyao/medicine/box01/ack", ack_payload)
        time_row = store._read_one(
            "SELECT * FROM time_sync WHERE box_id='box01'"
        )
        assert time_row["last_result"] == "ok"
        assert time_row["last_sent_at"] is not None
    finally:
        store.close()


def test_shutdown_stops_sync_then_closes_store(tmp_path, services):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    events = []

    class OrderSyncEngine(RecordingSyncEngine):
        def stop(self):
            events.append(("sync_stop", store.closed))
            super().stop()

    class OrderClient(FakeClient):
        def disconnect(self):
            events.append(("disconnect", store.closed))
            return super().disconnect()

    client = OrderClient()
    sync_engine = OrderSyncEngine()
    service, controller, client, _ = make_service(
        services, store, client=client, wall=wall, sync_engine=sync_engine
    )
    service.stop()
    service.stop()
    assert events[0] == ("sync_stop", False)  # 先停同步线程，此时 store 未关
    assert events[1] == ("disconnect", False)  # 再断 MQTT
    assert store.closed is True
    assert "stop" in sync_engine.events


def test_realtime_store_failure_degrades_without_blocking_playback(
    tmp_path, services, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    store = make_store(tmp_path)
    try:
        service, controller, client, _ = make_service(services, store)

        def boom(*args, **kwargs):
            raise ms.MedicineStoreError("store_write_failed")

        store.ingest_event = boom
        trigger = {
            "schemaVersion": 1,
            "msgId": "b01-rem-failstore",
            "type": "reminder.triggered",
            "boxId": "box01",
            "ts": "2027-01-02T08:00:02Z",
            "reminderId": "box01-failstore",
            "medName": "阿司匹林",
            "doseText": "1片",
        }
        client.deliver("xiaoyao/medicine/box01/reminder/triggered", trigger)
        # 播报/回执仍按 v1 正常
        results = client.payloads("reminder/result")
        assert [r["result"] for r in results] == ["accepted"]
        assert controller.poll_command() is not None
        assert "本地存储读写失败" in caplog.text
        assert "阿司匹林" not in caplog.text
        assert service.stats["store_errors"] >= 1
    finally:
        store.close()


def test_catchup_max_items_env_invalid_fallback(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    env = _enabled_env({CATCHUP_MAX_ITEMS_ENV: "99"})
    cfg = medicine.load_medicine_config(env)
    assert cfg is not None
    assert cfg.catchup_max_items == medicine.DEFAULT_CATCHUP_MAX_ITEMS == 5
    assert "超出范围" in caplog.text
    cfg2 = medicine.load_medicine_config(
        _enabled_env({CATCHUP_MAX_ITEMS_ENV: "10"})
    )
    assert cfg2.catchup_max_items == 10
    # 未配置/非法值回落默认 5；非 1 的直接构造
    assert make_config().catchup_max_items == 5


# ---------------------------------------------------------------------------
# 9. 审核回归：跨路径/重启去重、refill/missed、ack 4096、L1/L3/L4/L5
# ---------------------------------------------------------------------------
def test_catchup_then_realtime_same_reminder_no_replay(tmp_path, services):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall
        )
        item = reminder_item(1, reminder_id="box01-rt-1")
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload([item], batch_id="box01-batch-h3"),
        )
        assert controller.poll_command() is None
        ack = client.payloads("sync/ack")[0]
        assert ack["acceptedCount"] == 1
        assert ack["ackedSeq"] == 1

        # 同一 msgId 实时重投：不得再次播报
        client.deliver(
            "xiaoyao/medicine/box01/reminder/triggered",
            item["payload"],
        )
        assert controller.poll_command() is None
        results = client.payloads("reminder/result")
        assert [r["result"] for r in results] == ["duplicate"]

        # 同一 reminderId、不同 msgId 实时到达：仍按 reminderId 幂等不播报
        second = json.loads(json.dumps(item["payload"]))
        second["msgId"] = "b01-rem-rt-2"
        client.deliver(
            "xiaoyao/medicine/box01/reminder/triggered", second
        )
        assert controller.poll_command() is None
        results = client.payloads("reminder/result")
        assert [r["result"] for r in results] == ["duplicate", "duplicate"]
        assert store.count_events() == 1
        rem = store.get_reminder("box01-rt-1")
        assert rem["result"] is None
        assert rem["reason"] == "history_catchup"
    finally:
        store.close()


def test_restart_redelivery_no_replay_for_played_and_history_reminder(
    tmp_path, services
):
    db_path = tmp_path / "medicine.db"
    wall = FakeWallClock()
    store_cfg = StoreConfig(
        enabled=True,
        db_path=str(db_path),
        box_device_map=(("box01", "medbox"),),
    )
    live_payload = {
        "schemaVersion": 1,
        "msgId": "b01-live-restart",
        "type": "reminder.triggered",
        "boxId": "box01",
        "ts": "2027-01-02T08:00:02Z",
        "reminderId": "box01-live-restart",
        "scheduleId": "s1",
        "slot": 1,
        "medName": "阿司匹林",
        "doseText": "1片",
        "scheduledTs": "2027-01-02T08:00:00Z",
        "lateSec": 2,
    }
    store1 = MedicineStore(store_cfg, wall_clock=wall)
    service1, controller1, client1, _ = make_service(
        services, store1, wall=wall
    )
    client1.deliver(
        "xiaoyao/medicine/box01/reminder/triggered", live_payload
    )
    item = controller1.poll_command()
    assert item is not None
    speaker = RecordingSpeaker()
    main._play_remote_announcement(item, speaker, controller1)
    assert store1.get_reminder("box01-live-restart")["result"] == "played"

    hist_item = reminder_item(2, reminder_id="box01-hist-restart")
    client1.deliver(
        "xiaoyao/medicine/box01/sync/batch",
        batch_payload([hist_item], batch_id="box01-batch-hist"),
    )
    assert controller1.poll_command() is None
    service1.stop()
    assert store1.closed is True

    # 重启：内存去重清空，依赖本地存储幂等避免重播
    store2 = MedicineStore(store_cfg, wall_clock=wall)
    try:
        service2, controller2, client2, _ = make_service(
            services, store2, wall=wall
        )
        # 重投已播报的实时提醒
        client2.deliver(
            "xiaoyao/medicine/box01/reminder/triggered", live_payload
        )
        assert controller2.poll_command() is None
        results = client2.payloads("reminder/result")
        assert [r["result"] for r in results] == ["duplicate"]
        assert store2.get_reminder("box01-live-restart")["result"] == "played"

        # 重投补传的历史提醒（以实时主题到达）
        client2.deliver(
            "xiaoyao/medicine/box01/reminder/triggered",
            hist_item["payload"],
        )
        assert controller2.poll_command() is None
        results = client2.payloads("reminder/result")
        assert [r["result"] for r in results] == ["duplicate", "duplicate"]
        assert store2.count_events() == 2
        service2.stop()
    finally:
        if not store2.closed:
            store2.close()


def test_refill_and_missed_events_accepted_realtime_and_catchup(
    tmp_path, services
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall
        )
        for event_name, msg_id, event_id in (
            ("refill", "rt-refill", "evt-rt-refill"),
            ("missed", "rt-missed", "evt-rt-missed"),
        ):
            payload = {
                "schemaVersion": 1,
                "msgId": msg_id,
                "type": "event",
                "boxId": "box01",
                "ts": "2027-01-02T08:00:00Z",
                "eventId": event_id,
                "event": event_name,
                "slot": 1,
                "detail": {"source": "sensor"},
            }
            client.deliver("xiaoyao/medicine/box01/event", payload)
            row = store.get_event_by_msg("box01", msg_id)
            assert row is not None
            assert row["type"] == event_name
        assert service.stats["unknown_events"] == 0

        items = [
            event_item(1, event="refill", event_id="evt-catch-refill"),
            event_item(2, event="missed", event_id="evt-catch-missed"),
        ]
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(items, batch_id="box01-batch-m1"),
        )
        ack = client.payloads("sync/ack")[-1]
        assert ack["acceptedCount"] == 2
        assert ack["rejectedCount"] == 0
        assert ack["ackedSeq"] == 2
        assert store.count_events() == 4
        assert store.get_event_by_msg("box01", "b01-evt-1")["type"] == "refill"
        assert store.get_event_by_msg("box01", "b01-evt-2")["type"] == "missed"
    finally:
        store.close()


def test_too_many_items_ack_truncated_under_4096_and_published(
    tmp_path, services
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall
        )
        items = [
            {"cacheSeq": seq, "channel": "", "payload": {}}
            for seq in range(1, 71)
        ]
        batch = batch_payload(items, batch_id="box01-batch-many")
        raw_batch = json.dumps(
            batch, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        assert len(raw_batch) <= MAX_PAYLOAD_BYTES
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch", raw_batch
        )
        raw_acks = [
            item
            for item in client.published_messages()
            if item["topic"].endswith("/sync/ack")
        ]
        assert len(raw_acks) == 1
        assert len(raw_acks[0]["payload"]) <= MAX_PAYLOAD_BYTES
        ack = json.loads(raw_acks[0]["payload"].decode("utf-8"))
        assert ack["ackedSeq"] == 0
        assert ack["rejectedCount"] == 70
        assert 0 < len(ack["results"]) < 70
        assert all(
            r["status"] == "rejected" and r["reason"] == "too_many_items"
            for r in ack["results"]
        )
        assert store.count_events() == 0
    finally:
        store.close()


def test_batch_cache_seq_zero_rejected_and_all_error_no_zero_watermark(
    tmp_path, services, monkeypatch
):
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall
        )
        # cacheSeq=0 非法（L1：正整数）
        bad_item = event_item(1)
        bad_item["cacheSeq"] = 0
        bad_batch = batch_payload([bad_item], batch_id="box01-batch-zero")
        bad_batch["fromSeq"] = 1
        bad_batch["toSeq"] = 1
        client.deliver("xiaoyao/medicine/box01/sync/batch", bad_batch)
        ack = client.payloads("sync/ack")[-1]
        assert ack["ackedSeq"] == 0
        assert ack["rejectedCount"] == 1
        assert ack["results"][0]["reason"] == "invalid_cache_seq"
        assert store.count_events() == 0

        # 全项 error：ackedSeq=0 且不写入 last_acked_seq=0
        original = store.ingest_event

        def boom(_event):
            raise ms.MedicineStoreError("store_write_failed")

        store.ingest_event = boom
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(
                [event_item(5)],
                batch_id="box01-batch-error",
                fromSeq=5,
                toSeq=5,
            ),
        )
        ack_err = client.payloads("sync/ack")[-1]
        assert ack_err["ackedSeq"] == 0
        assert ack_err["errorCount"] == 1
        assert ack_err["nextSeq"] == 5
        assert store.get_sync_state("box:box01", "box_catchup") is None

        # 恢复存储后从缺口 5 重传成功 -> 水位才推进到 5
        store.ingest_event = original
        client.deliver(
            "xiaoyao/medicine/box01/sync/batch",
            batch_payload(
                [event_item(5)],
                batch_id="box01-batch-error",
                fromSeq=5,
                toSeq=5,
            ),
        )
        ack_ok = client.payloads("sync/ack")[-1]
        assert ack_ok["ackedSeq"] == 5
        assert ack_ok["acceptedCount"] == 1
        assert (
            store.get_sync_state("box:box01", "box_catchup")["last_acked_seq"]
            == 5
        )
    finally:
        store.close()


def test_periodic_store_maintenance_cleanup_checkpoint_backlog(
    tmp_path, services, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    wall = FakeWallClock(datetime(2027, 4, 15, 0, 0, 0, tzinfo=timezone.utc))
    clock = FakeClock()
    store = make_store(tmp_path, wall_clock=wall)
    try:
        store.ingest_event(
            ms.EventInput(
                box_id="box01",
                msg_id="old-synced",
                event_id="e-old",
                type="taken",
                raw_channel="cloud",
                raw_event="taken",
                ts="2026-12-01T00:00:00Z",
                ts_source="synced",
                detail={},
                source="cloud_sync",
                device_id="medbox",
            )
        )
        for index in range(2):
            store.ingest_event(
                ms.EventInput(
                    box_id="box01",
                    msg_id=f"new-{index}",
                    event_id=f"e-new-{index}",
                    type="taken",
                    raw_channel="event",
                    raw_event="pill_taken",
                    ts="2027-04-14T00:00:00Z",
                    ts_source="synced",
                    detail={},
                    source="box_mqtt",
                    device_id="medbox",
                )
            )
        cleanup_calls = []
        original_cleanup = store.cleanup_retention

        def recording_cleanup(*args, **kwargs):
            cleanup_calls.append(kwargs.get("sync_enabled"))
            return original_cleanup(*args, **kwargs)

        store.cleanup_retention = recording_cleanup
        checkpoint_calls = []
        original_checkpoint = store.wal_checkpoint_truncate

        def recording_checkpoint():
            checkpoint_calls.append(1)
            return original_checkpoint()

        store.wal_checkpoint_truncate = recording_checkpoint
        monkeypatch.setattr(medicine, "PENDING_BACKLOG_WARN_THRESHOLD", 2)
        sync_engine = RecordingSyncEngine()
        service, controller, client, wall = make_service(
            services,
            store,
            wall=wall,
            sync_engine=sync_engine,
            config=make_config(time_sync_interval_sec=0),
        )
        # 构造服务时 clock=1000；维护周期 24h 后触发一次 tick
        clock.advance(medicine.STORE_MAINTENANCE_INTERVAL_SEC + 1)
        service._clock = clock
        service._tick()
        assert cleanup_calls == [True]  # 配置了同步引擎 -> 同步启用语义
        assert checkpoint_calls == [1]
        remaining = {row["msg_id"] for row in store.list_events()}
        assert remaining == {"new-0", "new-1"}
        assert "积压" in caplog.text
        # 未到下一个维护周期不重复执行
        service._tick()
        assert cleanup_calls == [True]
    finally:
        store.close()


def test_shutdown_total_budget_bounds_sync_and_threads(
    tmp_path, services, monkeypatch
):
    monkeypatch.setattr(medicine, "SHUTDOWN_TOTAL_BUDGET_SEC", 0.4)
    monkeypatch.setattr(medicine, "SYNC_STOP_BUDGET_SEC", 0.25)
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    sync_timeouts = []

    class SlowSyncEngine:
        def notify(self):
            pass

        def start(self):
            return True

        def stop(self, timeout=5.0):
            sync_timeouts.append(timeout)
            time.sleep(0.15)

    class HangClient(FakeClient):
        def loop_forever(self, timeout=1.0, retry_first_connection=False):
            self._stop_loop.wait(5.0)

    client = HangClient()
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True
    )
    service = MedicineMqttService(
        make_config(),
        controller,
        client,
        clock=FakeClock(),
        wall_clock=wall,
        worker_interval=60.0,
        store=store,
        sync_engine=SlowSyncEngine(),
    )
    services.append(service)
    service.start()
    client.simulate_connect()
    started = time.monotonic()
    service.stop()
    elapsed = time.monotonic() - started
    assert sync_timeouts and 0 < sync_timeouts[0] <= 0.25 + 1e-6
    assert elapsed < 1.2
    client._stop_loop.set()
    if service._loop_thread is not None:
        service._loop_thread.join(timeout=1.0)


def test_start_service_invalid_sync_flag_warns_with_store_enabled(
    tmp_path, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    env = _enabled_env(
        {
            ms.STORE_ENABLE_ENV: "1",
            ms.DB_PATH_ENV: str(tmp_path / "medicine.db"),
            ms.BOX_DEVICE_MAP_ENV: "box01:medbox",
            medicine.SYNC_ENABLE_ENV: "true",
        }
    )
    controller = RemoteController(speaker_ready=lambda: True)
    svc = start_medicine_service(
        controller,
        env,
        client_factory=lambda cfg: FakeClient(cfg),
        worker_interval=60.0,
    )
    assert svc is not None
    try:
        assert svc._store is not None
        assert svc._sync_engine is None
        assert "配置值无效" in caplog.text
        assert "云同步保持关闭" in caplog.text
    finally:
        svc.stop()


def test_build_event_input_preserves_payload_version():
    payload = {
        "schemaVersion": 1,
        "msgId": "m-ver",
        "type": "event",
        "boxId": "box01",
        "ts": "2027-01-02T08:00:00Z",
        "eventId": "evt-ver",
        "event": "pill_taken",
        "slot": 1,
        "version": 3,
    }
    msg = medicine.validate_message(
        payload, topic_box_id="box01", channel="event"
    )
    assert medicine.build_event_input_from_message(msg).version == 3
    for bad_version in (0, -1, True, "3", 1.5, None):
        payload_bad = dict(payload, version=bad_version)
        msg_bad = medicine.validate_message(
            payload_bad, topic_box_id="box01", channel="event"
        )
        assert medicine.build_event_input_from_message(msg_bad).version == 1


def test_invalid_sync_messages_log_single_warning(tmp_path, services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    wall = FakeWallClock()
    store = make_store(tmp_path, wall_clock=wall)
    try:
        service, controller, client, wall = make_service(
            services, store, wall=wall
        )
        mismatch = hello_payload(msg_id="h-type")
        mismatch["type"] = "sync.batch"
        client.deliver("xiaoyao/medicine/box01/sync/hello", mismatch)
        assert caplog.text.count("丢弃无效药盒消息") == 1
        assert "丢弃无效补传消息" not in caplog.text

        caplog.clear()
        bad_batch = batch_payload([event_item(1)])
        bad_batch.pop("deviceId")
        client.deliver("xiaoyao/medicine/box01/sync/batch", bad_batch)
        assert caplog.text.count("丢弃无效药盒消息") == 1
        assert "丢弃无效补传批次" not in caplog.text

        caplog.clear()
        empty_batch = batch_payload([event_item(1)])
        empty_batch["items"] = []
        empty_batch["count"] = 0
        client.deliver("xiaoyao/medicine/box01/sync/batch", empty_batch)
        assert caplog.text.count("丢弃无效药盒消息") == 1
    finally:
        store.close()


def _enabled_env(overrides: dict | None = None) -> dict:
    env = {
        ENABLE_ENV: "1",
        HOST_ENV: "127.0.0.1",
        TLS_ENV: "0",
        USERNAME_ENV: "test-user",
        PASSWORD_ENV: "test-pass-0123456789",
        "XIAOYAO_MEDICINE_BOX_IDS": "box01",
    }
    if overrides:
        env.update(overrides)
    return env
