"""medicine_sync.py 云同步桥接离线单元测试（可注入假 CloudClient/假时钟）。

覆盖：默认关闭与配置/降级、token 来源与不泄露、HTTPS 校验与 HTTP 客户端
映射、退避、推送 accepted/duplicate/conflict/rejected/error、稳定 batchId
重试、401/404 degraded 限频、增量拉取与游标续传、拉取冲突、计划只读镜像
（人工确认闸门 + 404 可选）、后台线程启停与 notify、日志脱敏。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import random
import threading
import time
import urllib.error

import pytest

from companion import medicine_sync as sync
from companion import medicine_store as ms
from companion.medicine_store import EventInput, MedicineStore, StoreConfig
from companion.medicine_sync import (
    CloudError,
    HttpCloudClient,
    MedicineSyncEngine,
    SyncConfig,
    compute_backoff_delay,
    load_sync_config,
)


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


class FakeCloudClient:
    def __init__(self):
        self.push_calls: list[dict] = []
        self.push_outcomes: list = []  # dict / callable / Exception
        self.pull_calls: list[tuple] = []
        self.pull_outcomes: list = []
        self.plans_calls: list[tuple] = []
        self.plans_outcomes: list = []
        self.lock = threading.Lock()

    def _next(self, outcomes, fallback):
        if not outcomes:
            return fallback
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item()
        return item

    def push_events(self, request: dict) -> dict:
        with self.lock:
            self.push_calls.append(json.loads(json.dumps(request)))
            outcome = self._next(
                self.push_outcomes,
                {
                    "batchId": request.get("batchId"),
                    "results": [
                        {
                            "msgId": event["msgId"],
                            "status": "accepted",
                            "remoteId": index + 1,
                            "remoteReceivedAt": "2027-01-02T09:00:01Z",
                        }
                        for index, event in enumerate(request.get("events", []))
                    ],
                    "serverTime": "2027-01-02T09:00:01Z",
                },
            )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def pull_events(self, device_id: str, cursor: str | None, limit: int) -> dict:
        with self.lock:
            self.pull_calls.append((device_id, cursor, limit))
            outcome = self._next(
                self.pull_outcomes,
                {"events": [], "nextCursor": cursor, "hasMore": False},
            )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def pull_plans(self, device_id: str, cursor: str | None, limit: int) -> dict:
        with self.lock:
            self.plans_calls.append((device_id, cursor, limit))
            outcome = self._next(
                self.plans_outcomes,
                {"plans": [], "nextCursor": cursor, "hasMore": False},
            )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_config(**overrides) -> SyncConfig:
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
    return SyncConfig(**values)


def make_store(tmp_path, clock=None, **kwargs):
    values = {
        "enabled": True,
        "db_path": str(tmp_path / "medicine.db"),
        "box_device_map": (("box01", "medbox"),),
    }
    values.update(kwargs)
    return MedicineStore(StoreConfig(**values), wall_clock=clock or FakeWallClock())


def make_engine(
    store,
    *,
    config=None,
    client=None,
    wall_clock=None,
    rng=None,
):
    return MedicineSyncEngine(
        store,
        config or make_config(),
        client or FakeCloudClient(),
        wall_clock=wall_clock or FakeWallClock(),
        rng=rng if rng is not None else random.Random(0),
    )


def event_input(
    msg_id: str,
    *,
    event_id: str | None = None,
    ts: str = "2027-01-02T08:00:00Z",
    medicine: str | None = "演示药名A",
    source: str = "box_mqtt",
    detail: dict | None = None,
    device_id: str | None = None,
) -> EventInput:
    return EventInput(
        box_id="box01",
        msg_id=msg_id,
        event_id=event_id,
        type="taken",
        raw_channel="event",
        raw_event="pill_taken",
        ts=ts,
        ts_source="synced",
        compartment=1,
        medicine=medicine,
        detail=detail if detail is not None else {"doseText": "1片"},
        source=source,
        device_id=device_id,
        seq=7,
    )


# ---------------------------------------------------------------------------
# 1. 配置 / token / 开关
# ---------------------------------------------------------------------------
def test_sync_default_disabled_and_missing_config(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")
    assert load_sync_config({}).enabled is False
    assert caplog.text == ""
    assert load_sync_config({sync.SYNC_ENABLE_ENV: "true"}).enabled is False
    assert "仅值为 1" in caplog.text

    caplog.clear()
    assert load_sync_config({sync.SYNC_ENABLE_ENV: "1"}).enabled is False
    assert "CLOUD_BASE_URL" in caplog.text

    # http 默认拒绝
    caplog.clear()
    env = {
        sync.SYNC_ENABLE_ENV: "1",
        sync.CLOUD_BASE_URL_ENV: "http://192.0.2.10:8000",
        sync.CLOUD_TOKEN_ENV: "secret-token-abc",
    }
    assert load_sync_config(env).enabled is False
    assert "https" in caplog.text
    assert "secret-token-abc" not in caplog.text

    # 显式 ALLOW_INSECURE=1 允许 http 并显著告警
    caplog.clear()
    env[sync.CLOUD_ALLOW_INSECURE_ENV] = "1"
    cfg = load_sync_config(env)
    assert cfg.enabled is True
    assert cfg.base_url == "http://192.0.2.10:8000"
    assert "明文" in caplog.text
    assert "secret-token-abc" not in caplog.text

    # 非法 base url：userinfo/query/坏主机名
    for bad in (
        "https://user:pass@cloud.example.test",
        "https://cloud.example.test?token=x",
        "https://cloud.example.test/#frag",
        "ftp://cloud.example.test",
        "https:///nohost",
    ):
        caplog.clear()
        bad_env = {
            sync.SYNC_ENABLE_ENV: "1",
            sync.CLOUD_BASE_URL_ENV: bad,
            sync.CLOUD_TOKEN_ENV: "secret-token-abc",
        }
        assert load_sync_config(bad_env).enabled is False
        assert "secret-token-abc" not in caplog.text
        assert "pass" not in caplog.text


def test_sync_token_file_priority_and_permissions(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")
    token_file = tmp_path / "cloud.token"
    token_file.write_text("file-token-secret\n", encoding="utf-8")
    import os

    if os.name != "nt":
        os.chmod(token_file, 0o600)
    env = {
        sync.SYNC_ENABLE_ENV: "1",
        sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test/",
        sync.CLOUD_TOKEN_ENV: "env-token-secret",
        sync.CLOUD_TOKEN_FILE_ENV: str(token_file),
    }
    cfg = load_sync_config(env)
    assert cfg.enabled is True
    assert cfg.base_url == "https://cloud.example.test"
    assert cfg.token == "file-token-secret"
    assert "优先使用" in caplog.text
    assert "file-token-secret" not in caplog.text
    assert "env-token-secret" not in caplog.text

    # token 文件缺失 -> 关闭
    caplog.clear()
    env2 = {
        sync.SYNC_ENABLE_ENV: "1",
        sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test",
        sync.CLOUD_TOKEN_FILE_ENV: str(tmp_path / "missing.token"),
    }
    assert load_sync_config(env2).enabled is False
    assert "token" in caplog.text.lower()

    # POSIX 下权限过宽拒绝加载
    import os

    if os.name != "nt":
        os.chmod(token_file, 0o644)
        caplog.clear()
        env3 = {
            sync.SYNC_ENABLE_ENV: "1",
            sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test",
            sync.CLOUD_TOKEN_FILE_ENV: str(token_file),
        }
        assert load_sync_config(env3).enabled is False
        assert "权限过宽" in caplog.text
        os.chmod(token_file, 0o600)

    # 环境变量 token 可用
    cfg2 = load_sync_config(
        {
            sync.SYNC_ENABLE_ENV: "1",
            sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test",
            sync.CLOUD_TOKEN_ENV: "only-env-token",
        }
    )
    assert cfg2.enabled is True and cfg2.token == "only-env-token"


def test_sync_invalid_int_env_falls_back(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")
    env = {
        sync.SYNC_ENABLE_ENV: "1",
        sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test",
        sync.CLOUD_TOKEN_ENV: "tok",
        sync.SYNC_INTERVAL_ENV: "1",  # 低于 30
        sync.SYNC_BATCH_SIZE_ENV: "abc",
        sync.SYNC_TIMEOUT_ENV: "999",
        sync.SYNC_BACKOFF_MAX_ENV: "5",
    }
    cfg = load_sync_config(env)
    assert cfg.enabled is True
    assert cfg.interval_sec == 300.0
    assert cfg.batch_size == 100
    assert cfg.timeout_sec == 10.0
    assert cfg.backoff_max_sec == 300.0
    assert "超出范围" in caplog.text
    assert "非整数" in caplog.text


# ---------------------------------------------------------------------------
# 2. HTTP 客户端（urllib 注入 opener）与退避
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(self, status: int, body):
        self.status = status
        if isinstance(body, (dict, list)):
            self._body = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            self._body = body.encode("utf-8")
        else:
            self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getcode(self):
        return self.status

    def read(self, size=-1):
        if size is None or size < 0:
            return self._body
        return self._body[:size]


def test_http_client_headers_url_and_query():
    recorded = []

    def opener(req, timeout, context):
        recorded.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "headers": {k.lower(): v for k, v in req.header_items()},
                "body": req.data,
                "timeout": timeout,
            }
        )
        return FakeResponse(200, {"ok": True})

    client = HttpCloudClient(
        "https://cloud.example.test/base",
        "secret-token-xyz",
        timeout_sec=7,
        opener=opener,
    )
    resp = client.push_events(
        {"batchId": "cmp-batch-1", "events": []}
    )
    assert resp == {"ok": True}
    first = recorded[0]
    assert first["url"] == "https://cloud.example.test/base/api/sync/v1/events"
    assert first["method"] == "POST"
    assert first["timeout"] == 7
    assert first["headers"]["authorization"] == "Bearer secret-token-xyz"
    assert first["headers"]["idempotency-key"] == "cmp-batch-1"
    assert json.loads(first["body"].decode("utf-8"))["batchId"] == "cmp-batch-1"

    client.pull_events("medbox", None, 10)
    second = recorded[1]
    assert second["method"] == "GET"
    assert "device_id=medbox" in second["url"]
    assert "limit=10" in second["url"]
    assert "cursor" not in second["url"]
    assert "secret-token-xyz" not in second["url"]
    client.pull_events("medbox", "cursor-2", 5)
    assert "cursor=cursor-2" in recorded[2]["url"]


def test_http_client_error_mapping_and_no_token_leak(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")

    def make_client(status=None, exc=None, body=b"{}"):
        def opener(req, timeout, context):
            if exc is not None:
                raise exc
            if status is not None and status >= 400:
                raise urllib.error.HTTPError(
                    req.full_url, status, "err", None, None
                )
            return FakeResponse(status or 200, body)

        return HttpCloudClient("https://cloud.example.test", "secret-token", opener=opener)

    with pytest.raises(CloudError) as e:
        make_client(status=401).pull_events("medbox", None, 10)
    assert e.value.auth is True and e.value.retryable is True
    with pytest.raises(CloudError) as e:
        make_client(status=404).pull_events("medbox", None, 10)
    assert e.value.unsupported is True
    with pytest.raises(CloudError) as e:
        make_client(status=500).pull_events("medbox", None, 10)
    assert e.value.retryable is True
    with pytest.raises(CloudError) as e:
        make_client(status=429).pull_events("medbox", None, 10)
    assert e.value.retryable is True
    with pytest.raises(CloudError) as e:
        make_client(status=400).pull_events("medbox", None, 10)
    assert e.value.retryable is False
    with pytest.raises(CloudError) as e:
        make_client(
            exc=urllib.error.URLError("boom")
        ).pull_events("medbox", None, 10)
    assert e.value.code == "network_error" and e.value.retryable is True
    with pytest.raises(CloudError) as e:
        make_client(body=b"not json").pull_events("medbox", None, 10)
    assert e.value.code == "invalid_response"
    assert "secret-token" not in caplog.text


def test_compute_backoff_exponential_cap_and_jitter():
    assert compute_backoff_delay(1, 300) == 1.0
    assert compute_backoff_delay(2, 300) == 2.0
    assert compute_backoff_delay(5, 300) == 16.0
    assert compute_backoff_delay(10, 300) == 300.0
    assert compute_backoff_delay(20, 60) == 60.0
    rng = random.Random(42)
    for attempt in range(1, 15):
        value = compute_backoff_delay(attempt, 30, rng=rng)
        assert 0 <= value <= 30
        assert value <= min(30, 2 ** (attempt - 1)) * 1.2 + 1e-9


# ---------------------------------------------------------------------------
# 3. 推送：结果处理 / 冲突复核 / 稳定 batchId / 退避
# ---------------------------------------------------------------------------
def test_push_result_statuses_and_conflicts(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine_store")
    secret = "秘密药名阿司匹林"
    store = make_store(tmp_path)
    try:
        for msg_id in ("m1", "m2", "m3", "m4", "m5", "m6", "m7"):
            store.ingest_event(
                event_input(
                    msg_id,
                    event_id=f"e-{msg_id}",
                    ts="2027-01-02T10:00:00Z",
                    medicine=secret,
                )
            )
        client = FakeCloudClient()
        client.push_outcomes.append(
            {
                "batchId": "ignored",
                "results": [
                    {
                        "msgId": "m1",
                        "status": "accepted",
                        "remoteId": 101,
                        "remoteReceivedAt": "2027-01-02T10:00:05Z",
                    },
                    {
                        "msgId": "m2",
                        "status": "duplicate",
                        "remoteId": 102,
                        "remoteReceivedAt": "2027-01-02T10:00:05Z",
                    },
                    {
                        "msgId": "m3",
                        "status": "conflict",
                        "winner": "client",
                        "serverTs": "2027-01-02T09:00:00Z",
                        "serverVersion": 1,
                        "serverSeq": 7,
                        "serverHash": "0" * 64,
                        "remoteId": 103,
                    },
                    {
                        "msgId": "m7",
                        "status": "conflict",
                        "winner": "server",
                        "serverTs": "2027-01-02T12:00:00Z",
                        "serverVersion": 2,
                        "serverSeq": 8,
                        "serverHash": "1" * 64,
                        "remoteId": 107,
                        "remoteReceivedAt": "2027-01-02T12:00:05Z",
                    },
                    {
                        "msgId": "m4",
                        "status": "rejected",
                        "reason": "invalid_business_fields",
                    },
                    {"msgId": "m5", "status": "error"},
                    # m6 缺失结果
                ],
                "serverTime": "2027-01-02T10:00:05Z",
            }
        )
        engine = make_engine(store, client=client)
        result = engine.sync_once()
        assert result.status == "idle"
        assert result.pushed == 7
        assert result.accepted == 1
        assert result.duplicate == 1
        assert result.conflict == 2
        assert result.rejected == 1
        assert result.error_items == 2  # m5 + m6（缺结果）
        request = client.push_calls[0]
        assert request["deviceId"] == "medbox"
        assert request["boxId"] == "box01"
        assert request["batchId"].startswith("cmp-batch-")
        assert len(request["events"]) == 7
        assert request["events"][0]["contentHash"]

        assert store.get_event_by_msg("box01", "m1")["sync_state"] == "synced"
        assert store.get_event_by_msg("box01", "m1")["remote_id"] == "101"
        assert store.get_event_by_msg("box01", "m2")["sync_state"] == "synced"
        m3 = store.get_event_by_msg("box01", "m3")
        # 本地 ts 更新 -> 本地胜，退避待重推（递增 attempts、不无限立即重试）
        assert m3["sync_state"] == "pending"
        assert m3["sync_attempts"] == 1
        assert m3["last_error"] == "conflict_local_wins"
        assert m3["next_retry_at"] is not None
        m7 = store.get_event_by_msg("box01", "m7")
        # 远端胜但响应仅元数据：不静默标 synced，标记待对账
        assert m7["sync_state"] == "conflict"
        assert m7["last_error"] == "remote_wins_needs_reconcile"
        assert m7["remote_id"] == "107"
        assert store.get_event_by_msg("box01", "m4")["sync_state"] == "error"
        assert (
            store.get_event_by_msg("box01", "m4")["last_error"]
            == "invalid_business_fields"
        )
        m5 = store.get_event_by_msg("box01", "m5")
        assert m5["sync_state"] == "pending"
        assert m5["sync_attempts"] == 1
        assert m5["next_retry_at"] is not None
        assert store.get_event_by_msg("box01", "m6")["sync_state"] == "pending"
        assert store.get_event_by_msg("box01", "m6")["last_error"] == "missing_result"

        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 2
        by_key = {c["business_key"]: c for c in conflicts}
        assert by_key["e-m3"]["winner"] == "local"
        assert by_key["e-m3"]["tie_break"] is None
        assert by_key["e-m7"]["winner"] == "remote"
        assert secret not in json.dumps(conflicts, ensure_ascii=False)
        assert secret not in caplog.text
        assert "secret-cloud-token-xyz" not in caplog.text
    finally:
        store.close()


def test_push_stable_batch_id_and_backoff_retry(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        store.ingest_event(event_input("m1", event_id="e1"))
        client = FakeCloudClient()
        client.push_outcomes.append(
            CloudError("network_error", retryable=True)
        )
        engine = make_engine(
            store,
            config=make_config(backoff_max_sec=10.0),
            client=client,
            wall_clock=wall,
            rng=random.Random(1),
        )
        result = engine.sync_once()
        assert result.status == "backoff"
        assert result.error == "network_error"
        assert engine.status == "backoff"
        row = store.get_event_by_msg("box01", "m1")
        assert row["sync_state"] == "pending"
        assert row["sync_attempts"] == 1
        assert row["last_error"] == "network_error"
        assert row["next_retry_at"] is not None
        state = store.get_sync_state("cloud", "events_push")
        assert state["fail_count"] == 1
        assert state["last_error"] == "network_error"
        first_batch_id = client.push_calls[0]["batchId"]

        # 退避期内不再重发
        result_still = engine.sync_once()
        assert result_still.pushed == 0
        assert len(client.push_calls) == 1

        # 退避到期后重试成功，且 batchId 保持不变（请求级幂等）
        wall.advance(15)
        client.push_outcomes.append(
            {
                "batchId": first_batch_id,
                "results": [
                    {
                        "msgId": "m1",
                        "status": "accepted",
                        "remoteId": 1,
                        "remoteReceivedAt": "2027-01-02T09:10:00Z",
                    }
                ],
            }
        )
        result2 = engine.sync_once()
        assert result2.status == "idle"
        assert result2.accepted == 1
        assert len(client.push_calls) == 2
        assert client.push_calls[1]["batchId"] == first_batch_id
        assert store.get_event_by_msg("box01", "m1")["sync_state"] == "synced"
        state2 = store.get_sync_state("cloud", "events_push")
        assert state2["fail_count"] == 0
        assert state2["last_error"] is None
        assert "secret-cloud-token-xyz" not in caplog.text
    finally:
        store.close()


def test_push_auth_degraded_throttled_and_404_unsupported(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")
    wall = FakeWallClock()
    clock = FakeClock()
    store = make_store(tmp_path, clock=wall)
    try:
        store.ingest_event(event_input("m1", event_id="e1"))
        client = FakeCloudClient()
        client.push_outcomes.extend(
            [
                CloudError("auth_failed", status=401, retryable=True, auth=True),
                CloudError("auth_failed", status=401, retryable=True, auth=True),
            ]
        )
        engine = make_engine(
            store,
            config=make_config(backoff_max_sec=10.0),
            client=client,
            wall_clock=wall,
        )
        # 注入假 monotonic clock 以便限频判定
        engine._clock = clock
        result = engine.sync_once()
        assert result.status == "degraded"
        assert result.error == "auth_failed"
        assert "鉴权失败" in caplog.text
        first_warns = caplog.text.count("鉴权失败")
        assert first_warns == 1
        # 事件保留 pending 不丢
        assert store.get_event_by_msg("box01", "m1")["sync_state"] == "pending"
        # 退避到期后再次失败：限频窗口内不重复刷屏
        wall.advance(15)
        clock.advance(15)
        result2 = engine.sync_once()
        assert result2.status == "degraded"
        assert caplog.text.count("鉴权失败") == first_warns
        assert "secret-cloud-token-xyz" not in caplog.text
        assert "401" in caplog.text or "auth_failed" in caplog.text

        # 404 / 未部署 -> degraded
        caplog.clear()
        client2 = FakeCloudClient()
        client2.push_outcomes.append(
            CloudError("unsupported", status=404, retryable=True, unsupported=True)
        )
        engine2 = make_engine(
            store,
            config=make_config(backoff_max_sec=10.0),
            client=client2,
            wall_clock=wall,
        )
        engine2._clock = clock
        wall.advance(20)
        result3 = engine2.sync_once()
        assert result3.status == "degraded"
        assert "未部署" in caplog.text
    finally:
        store.close()


def test_push_non_retryable_4xx_marks_rows_error(tmp_path):
    store = make_store(tmp_path)
    try:
        store.ingest_event(event_input("m1", event_id="e1"))
        client = FakeCloudClient()
        client.push_outcomes.append(
            CloudError("http_400", status=400, retryable=False)
        )
        engine = make_engine(store, client=client)
        result = engine.sync_once()
        assert result.status == "backoff"
        row = store.get_event_by_msg("box01", "m1")
        assert row["sync_state"] == "error"
        assert row["last_error"] == "http_400"
        assert row["next_retry_at"] is None
        # 不再被选出重试
        assert store.list_pending_events(now=engine._now_dt()) == []
        assert store.reset_error_events(box_id="box01") == 1
        assert store.get_event_by_msg("box01", "m1")["sync_state"] == "pending"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. 拉取：游标 / 幂等 / 冲突 / 断点续传 / 污染保护
# ---------------------------------------------------------------------------
def test_pull_ingest_cursor_commit_and_resume(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine_store")
    secret = "云端秘密药名"
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        client = FakeCloudClient()
        client.pull_outcomes.extend(
            [
                {
                    "deviceId": "medbox",
                    "events": [
                        {
                            "remoteId": 1,
                            "msgId": "b01-real-1",
                            "eventId": "evt-1",
                            "type": "taken",
                            "ts": "2027-01-02T08:00:00Z",
                            "tsSource": "synced",
                            "compartment": 1,
                            "medicine": secret,
                            "detail": json.dumps({"doseText": "1片"}),
                            "version": 1,
                            "receivedAt": "2027-01-02T08:00:05Z",
                            "updatedAt": "2027-01-02T08:00:05Z",
                        },
                        {
                            "remoteId": 2,
                            "eventId": "evt-2",
                            "type": "reminded",
                            "ts": "2027-01-02T08:10:00Z",
                            "medicine": secret,
                        },
                    ],
                    "nextCursor": "cursor-1",
                    "hasMore": True,
                },
                {
                    "deviceId": "medbox",
                    "events": [
                        {
                            "remoteId": 1,
                            "msgId": "b01-real-1",
                            "eventId": "evt-1",
                            "type": "taken",
                            "ts": "2027-01-02T08:00:00Z",
                            "tsSource": "synced",
                            "compartment": 1,
                            "medicine": secret,
                            "detail": json.dumps({"doseText": "1片"}),
                            "version": 1,
                        },
                        {
                            "remoteId": 3,
                            "msgId": "b01-real-1",
                            "eventId": "evt-1",
                            "type": "taken",
                            "ts": "2027-01-02T09:00:00Z",
                            "tsSource": "synced",
                            "compartment": 1,
                            "medicine": "云端新药名",
                            "detail": json.dumps({"doseText": "2片"}),
                            "version": 2,
                        },
                    ],
                    "nextCursor": "cursor-2",
                    "hasMore": False,
                },
            ]
        )
        engine = make_engine(store, client=client, wall_clock=wall)
        result = engine.sync_once()
        assert result.status == "idle"
        assert result.pull_pages == 2
        assert result.pull_events == 4
        assert result.pull_ingested == 2
        assert result.pull_duplicates == 1
        assert result.pull_conflicts == 1
        assert store.count_events() == 2
        row1 = store.get_event_by_msg("box01", "b01-real-1")
        assert row1["source"] == "cloud_sync"
        assert row1["remote_id"] == "3"
        assert row1["sync_state"] == "synced"
        assert row1["device_id"] == "medbox"
        # 合成 msg_id：cloud:{device_id}:{remote_id}
        row2 = store.get_event_by_msg("box01", "cloud:medbox:2")
        assert row2 is not None
        assert row2["msg_id_synth"] == 1
        # 冲突按最新 ts 取胜：云端 09:00 胜出
        assert row1["medicine"] == "云端新药名"
        assert row1["ts"] == "2027-01-02T09:00:00Z"
        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 1
        assert conflicts[0]["winner"] == "remote"
        assert conflicts[0]["business_key"] == "evt-1"
        assert secret not in json.dumps(conflicts, ensure_ascii=False)
        assert secret not in caplog.text
        state = store.get_sync_state("cloud", "events_pull:medbox")
        assert state["cursor"] == "cursor-2"
        assert client.pull_calls[0] == ("medbox", None, 100)
        assert client.pull_calls[1] == ("medbox", "cursor-1", 100)

        # 重启/下一轮从已提交游标续传
        client2 = FakeCloudClient()
        engine2 = make_engine(store, client=client2, wall_clock=wall)
        result2 = engine2.sync_once()
        assert result2.status == "idle"
        assert client2.pull_calls[0][1] == "cursor-2"
    finally:
        store.close()


def test_pull_invalid_event_does_not_advance_cursor(tmp_path):
    store = make_store(tmp_path)
    try:
        client = FakeCloudClient()
        client.pull_outcomes.append(
            {
                "events": [
                    {
                        "remoteId": 1,
                        "msgId": "ok-1",
                        "type": "taken",
                        "ts": "2027-01-02T08:00:00Z",
                    },
                    {"remoteId": 2, "msgId": "bad-ts", "ts": "not-a-time"},
                ],
                "nextCursor": "cursor-bad",
                "hasMore": False,
            }
        )
        engine = make_engine(store, client=client)
        result = engine.sync_once()
        assert result.status == "backoff"
        assert result.error == "invalid_response"
        state = store.get_sync_state("cloud", "events_pull")
        assert state is None or state["cursor"] is None
    finally:
        store.close()


def test_pull_store_error_degrades_without_cursor_advance(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_sync")
    store = make_store(tmp_path)
    try:
        client = FakeCloudClient()
        client.pull_outcomes.append(
            {
                "events": [
                    {
                        "remoteId": 1,
                        "msgId": "ok-1",
                        "type": "taken",
                        "ts": "2027-01-02T08:00:00Z",
                    }
                ],
                "nextCursor": "cursor-1",
                "hasMore": False,
            }
        )

        def boom(_event):
            raise ms.MedicineStoreError("store_write_failed")

        store.ingest_event = boom

        engine = make_engine(store, client=client)
        result = engine.sync_once()
        assert result.status == "degraded"
        assert result.error == "store_error"
        state = store.get_sync_state("cloud", "events_pull")
        assert state is None or state["cursor"] is None
        assert "本地存储不可用" in caplog.text
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. 计划只读镜像
# ---------------------------------------------------------------------------
def test_pull_plans_confirmed_gate_and_optional_404(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine_sync")
    store = make_store(tmp_path)
    try:
        client = FakeCloudClient()
        client.plans_outcomes.append(
            {
                "plans": [
                    {
                        "draft_id": 1,
                        "status": "pending",
                        "name": "草稿不应生效",
                        "times": ["08:00"],
                        "updatedAt": "2027-01-02T08:00:00Z",
                    },
                    {
                        "draft_id": 2,
                        "status": "confirmed",
                        "name": "药A",
                        "dosage": "1片",
                        "method": "饭后",
                        "times": ["08:00", "20:00"],
                        "planVersion": 3,
                        "updatedAt": "2027-01-02T09:00:00Z",
                        "confirmed_by": "family",
                        "confirmed_at": "2027-01-02T09:00:00Z",
                    },
                    {
                        "draft_id": 3,
                        "status": "confirmed",
                        "planVersion": 4,
                        "updatedAt": "2027-01-02T10:00:00Z",
                        "schedules": [
                            {
                                "scheduleId": "s-3",
                                "slot": 2,
                                "time": "12:00",
                                "daysOfWeek": [1, 2, 3],
                                "medName": "药B",
                                "doseText": "2片",
                                "enabled": True,
                            }
                        ],
                    },
                ],
                "nextCursor": "plans-cursor-1",
                "hasMore": False,
            }
        )
        engine = make_engine(store, client=client)
        result = engine.sync_once()
        assert result.status == "idle"
        assert result.pull_plans == 2
        plan = store.get_plan("box01")
        assert plan["plan_version"] == 4
        payload = json.loads(plan["payload_json"])
        schedules = payload["schedules"]
        # 多条单药计划合并为整盒快照，不互相覆盖
        med_names = [entry["medName"] for entry in schedules]
        assert med_names.count("药A") == 2
        assert med_names.count("药B") == 1
        drug_b = next(entry for entry in schedules if entry["medName"] == "药B")
        assert drug_b["slot"] == 2
        versions = store.list_plan_versions("box01")
        assert [v["plan_version"] for v in versions] == [3, 4]
        assert (
            store.get_sync_state("cloud", "plans_pull:medbox")["cursor"]
            == "plans-cursor-1"
        )
        # 草稿表镜像：pending/confirmed 均落 drafts，但 pending 不进入 plans
        drafts = {d["cloud_draft_id"]: d for d in store.list_drafts("box01")}
        assert drafts[1]["status"] == "pending"
        assert drafts[2]["status"] == "confirmed"
        assert drafts[3]["status"] == "confirmed"
        assert "草稿不应生效" not in json.dumps(schedules, ensure_ascii=False)
        assert store.list_conflicts("box01") == []

        # 云端未提供 plans 接口（404）不影响事件同步
        client2 = FakeCloudClient()
        client2.plans_outcomes.append(
            CloudError("unsupported", status=404, retryable=True, unsupported=True)
        )
        engine2 = make_engine(store, client=client2)
        result2 = engine2.sync_once()
        assert result2.status == "idle"
        assert "跳过计划镜像" in caplog.text
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. 后台线程 / 启停 / 日志脱敏 / 默认关闭
# ---------------------------------------------------------------------------
def test_sync_engine_disabled_no_start(tmp_path):
    store = make_store(tmp_path)
    try:
        engine = MedicineSyncEngine(store, SyncConfig(enabled=False))
        assert engine.status == "disabled"
        assert engine.start() is False
        result = engine.sync_once()
        assert result.status == "disabled"
        engine.notify()
        engine.stop()
    finally:
        store.close()


def test_sync_worker_start_notify_stop_and_redaction(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine_store")
    secret = "超秘密药名XYZ"
    store = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input("m1", event_id="e1", medicine=secret)
        )
        client = FakeCloudClient()
        # 默认 push 响应 accepted；pull 空
        engine = make_engine(
            store,
            config=make_config(interval_sec=0.05),
            client=client,
        )
        assert engine.start() is True
        assert engine.start() is True  # 幂等
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not client.push_calls:
            time.sleep(0.01)
        assert client.push_calls, "云同步后台线程未执行推送"
        started = time.monotonic()
        engine.notify()
        assert time.monotonic() - started < 0.5
        engine.stop()
        engine.stop()
        assert engine.status == "stopped"
        assert engine.start() is False
        assert store.get_event_by_msg("box01", "m1")["sync_state"] == "synced"
        assert secret not in caplog.text
        assert "secret-cloud-token-xyz" not in caplog.text
    finally:
        store.close()


def test_sync_round_exception_does_not_leak_and_worker_keeps_alive(
    tmp_path, caplog
):
    caplog.set_level(logging.ERROR, logger="companion.medicine_sync")
    store = make_store(tmp_path)
    try:
        def boom(_req):
            raise RuntimeError("unexpected worker failure")

        client = FakeCloudClient()
        client.push_events = boom
        store.ingest_event(event_input("m1", event_id="e1"))
        engine = make_engine(store, client=client)
        with pytest.raises(RuntimeError):
            engine.sync_once()
        # 后台线程捕获异常并退避，不退出
        engine.config = make_config(interval_sec=0.05, backoff_max_sec=10.0)
        engine.start()
        time.sleep(0.15)
        assert engine.started is True
        engine.stop()
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 7. 审核回归：多盒游标隔离 / 推拉往返哈希一致 / 冲突退避与远端内容 / HTTP 加固
# ---------------------------------------------------------------------------
def test_multi_box_pull_cursors_isolated_per_device(tmp_path):
    wall = FakeWallClock()
    store = MedicineStore(
        StoreConfig(
            enabled=True,
            db_path=str(tmp_path / "medicine.db"),
            box_device_map=(("box01", "dev1"), ("box02", "dev2")),
        ),
        wall_clock=wall,
    )
    try:
        client = FakeCloudClient()

        def remote_event(remote_id, msg_id, ts):
            return {
                "remoteId": remote_id,
                "msgId": msg_id,
                "eventId": f"evt-{msg_id}",
                "type": "taken",
                "ts": ts,
                "tsSource": "synced",
                "medicine": "药A",
                "detail": "{}",
                "version": 1,
            }

        client.pull_outcomes.extend(
            [
                {
                    "events": [remote_event(1, "m-dev1", "2027-01-02T08:00:00Z")],
                    "nextCursor": "dev1-c1",
                    "hasMore": False,
                },
                {
                    "events": [remote_event(2, "m-dev2", "2027-01-02T08:01:00Z")],
                    "nextCursor": "dev2-c1",
                    "hasMore": False,
                },
            ]
        )
        client.plans_outcomes.extend(
            [
                {"plans": [], "nextCursor": "plan-dev1", "hasMore": False},
                {"plans": [], "nextCursor": "plan-dev2", "hasMore": False},
            ]
        )
        engine = make_engine(store, client=client, wall_clock=wall)
        result = engine.sync_once()
        assert result.status == "idle"
        assert client.pull_calls == [
            ("dev1", None, 100),
            ("dev2", None, 100),
        ]
        assert (
            store.get_sync_state("cloud", "events_pull:dev1")["cursor"]
            == "dev1-c1"
        )
        assert (
            store.get_sync_state("cloud", "events_pull:dev2")["cursor"]
            == "dev2-c1"
        )
        assert (
            store.get_sync_state("cloud", "plans_pull:dev1")["cursor"]
            == "plan-dev1"
        )
        assert (
            store.get_sync_state("cloud", "plans_pull:dev2")["cursor"]
            == "plan-dev2"
        )
        assert store.get_event_by_msg("box01", "m-dev1")["device_id"] == "dev1"
        assert store.get_event_by_msg("box02", "m-dev2")["device_id"] == "dev2"
        assert store.get_event_by_msg("box01", "m-dev1") is not None
        assert store.get_event_by_msg("box01", "m-dev2") is None
        # 现有 events_pull 全局键不再被写入
        assert store.get_sync_state("cloud", "events_pull") is None

        # 下一轮各盒从各自游标续传，互不覆盖
        client2 = FakeCloudClient()
        engine2 = make_engine(store, client=client2, wall_clock=wall)
        engine2.sync_once()
        assert client2.pull_calls[:2] == [
            ("dev1", "dev1-c1", 100),
            ("dev2", "dev2-c1", 100),
        ]
    finally:
        store.close()


@pytest.mark.parametrize("channel", ["reminder/triggered", "event"])
def test_push_then_pull_roundtrip_no_false_conflict(tmp_path, channel):
    from companion import medicine

    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        if channel == "reminder/triggered":
            payload = {
                "schemaVersion": 1,
                "msgId": "b01-rem-rt",
                "type": "reminder.triggered",
                "boxId": "box01",
                "ts": "2027-01-02T08:00:02Z",
                "reminderId": "box01-rt-1",
                "scheduleId": "s-rt",
                "slot": 1,
                "medName": "药A",
                "doseText": "1片",
                "scheduledTs": "2027-01-02T08:00:00Z",
                "lateSec": 2,
                "source": "local_plan",
                "localAlert": True,
            }
            expected_reminder = "box01-rt-1"
            expected_schedule = "s-rt"
        else:
            payload = {
                "schemaVersion": 1,
                "msgId": "b01-evt-rt",
                "type": "event",
                "boxId": "box01",
                "ts": "2027-01-02T08:03:15Z",
                "eventId": "evt-rt-1",
                "event": "pill_taken",
                "slot": 1,
                "detail": {"source": "sensor", "reminderId": "r-in-detail"},
                "seq": 42,
            }
            expected_reminder = "r-in-detail"
            expected_schedule = None
        message = medicine.validate_message(
            payload, topic_box_id="box01", channel=channel
        )
        event_input = medicine.build_event_input_from_message(message)
        store.ingest_event(event_input)
        row = store.get_event_by_msg("box01", payload["msgId"])
        assert row["reminder_id"] == expected_reminder
        assert row["schedule_id"] == expected_schedule

        # 模拟云端按 13.11.5 返回：reminderId/scheduleId/rawEvent 仅在 detail JSON 内
        pushed = MedicineSyncEngine._event_to_push(row)
        echo = {
            "remoteId": 501,
            "msgId": pushed["msgId"],
            "eventId": pushed.get("eventId"),
            "type": pushed["type"],
            "ts": pushed["ts"],
            "tsSource": pushed["tsSource"],
            "compartment": pushed.get("compartment"),
            "medicine": pushed.get("medicine"),
            "detail": pushed["detail"],
            "version": pushed["version"],
            "receivedAt": "2027-01-02T08:04:00Z",
        }
        if "seq" in pushed:
            echo["seq"] = pushed["seq"]
        client = FakeCloudClient()
        client.pull_outcomes.append(
            {
                "events": [echo],
                "nextCursor": "c-rt",
                "hasMore": False,
            }
        )
        engine = make_engine(store, client=client, wall_clock=wall)
        result = engine.sync_once()
        assert result.status == "idle"
        assert result.accepted == 1
        assert result.pull_events == 1
        assert result.pull_duplicates == 1
        assert result.pull_conflicts == 0
        assert store.list_conflicts("box01") == []
        assert store.count_events() == 1
        row_after = store.get_event_by_msg("box01", payload["msgId"])
        assert row_after["sync_state"] == "synced"
        assert row_after["reminder_id"] == expected_reminder
    finally:
        store.close()


def test_push_conflict_local_wins_backoff_new_batch_id_and_cap(tmp_path):
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        store.ingest_event(
            event_input(
                "m1",
                event_id="e1",
                ts="2027-01-02T10:00:00Z",
                medicine="本地",
            )
        )
        client = FakeCloudClient()
        conflict_response = {
            "results": [
                {
                    "msgId": "m1",
                    "status": "conflict",
                    "winner": "client",
                    "serverTs": "2027-01-02T08:00:00Z",
                    "serverVersion": 1,
                    "serverSeq": 7,
                    "serverHash": "0" * 64,
                    "remoteId": 900,
                }
            ]
        }
        client.push_outcomes.extend(
            [json.loads(json.dumps(conflict_response)) for _ in range(5)]
        )
        engine = make_engine(
            store,
            config=make_config(backoff_max_sec=10.0),
            client=client,
            wall_clock=wall,
            rng=random.Random(2),
        )
        for round_index in range(5):
            result = engine.sync_once()
            assert result.status == "idle"
            assert result.conflict == 1
            row = store.get_event_by_msg("box01", "m1")
            if round_index < 4:
                assert row["sync_state"] == "pending"
                assert row["sync_attempts"] == round_index + 1
                assert row["last_error"] == "conflict_local_wins"
                assert row["next_retry_at"] is not None
                wall.advance(15)
            else:
                # 达最大冲突重试上限 -> error 待人工处理，不再无限刷库
                assert row["sync_state"] == "error"
                assert row["last_error"] == "conflict_unresolved"
                assert row["next_retry_at"] is None
        assert len(client.push_calls) == 5
        batch_ids = [call["batchId"] for call in client.push_calls]
        assert len(set(batch_ids)) == 5  # 每次本地胜出冲突重试生成新 batchId
        # 同键同双方哈希冲突去重：conflicts 仅一行
        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 1
        assert conflicts[0]["winner"] == "local"
        # 不再被待推送队列选出
        assert store.list_pending_events(now=wall()) == []
    finally:
        store.close()


def test_push_conflict_remote_win_applies_server_content(tmp_path):
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        store.ingest_event(
            event_input(
                "m1",
                event_id="e1",
                ts="2027-01-02T08:00:00Z",
                medicine="本地旧",
                detail={"doseText": "1片"},
            )
        )
        client = FakeCloudClient()
        client.push_outcomes.append(
            {
                "results": [
                    {
                        "msgId": "m1",
                        "status": "conflict",
                        "winner": "server",
                        "serverTs": "2027-01-02T09:00:00Z",
                        "serverVersion": 2,
                        "serverSeq": 9,
                        "serverHash": "server-hash",
                        "remoteId": 501,
                        "remoteReceivedAt": "2027-01-02T09:00:05Z",
                        "serverEvent": {
                            "msgId": "m1",
                            "eventId": "e1",
                            "type": "reminded",
                            "ts": "2027-01-02T09:00:00Z",
                            "tsSource": "synced",
                            "compartment": 2,
                            "medicine": "云端新药",
                            "detail": {
                                "doseText": "2片",
                                "reminderId": "r-srv",
                                "scheduleId": "s-srv",
                                "rawEvent": "reminder.triggered",
                            },
                            "version": 2,
                            "seq": 9,
                            "rawEvent": "reminder.triggered",
                        },
                    }
                ]
            }
        )
        engine = make_engine(store, client=client, wall_clock=wall)
        result = engine.sync_once()
        assert result.status == "idle"
        assert result.conflict == 1
        row = store.get_event_by_msg("box01", "m1")
        assert row["medicine"] == "云端新药"
        assert row["ts"] == "2027-01-02T09:00:00Z"
        assert row["compartment"] == 2
        assert row["reminder_id"] == "r-srv"
        assert row["schedule_id"] == "s-srv"
        assert row["version"] == 2
        assert row["seq"] == 9
        assert row["source"] == "cloud_sync"
        assert row["sync_state"] == "synced"
        assert row["synced_at"] is not None
        assert row["remote_id"] == "501"
        assert json.loads(row["detail_json"])["doseText"] == "2片"
        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 1
        assert conflicts[0]["winner"] == "remote"
    finally:
        store.close()


def test_push_malformed_response_releases_claimed_rows(tmp_path):
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        store.ingest_event(event_input("m1", event_id="e1"))
        client = FakeCloudClient()
        client.push_outcomes.append("not-a-dict")
        engine = make_engine(
            store,
            config=make_config(backoff_max_sec=10.0),
            client=client,
            wall_clock=wall,
        )
        result = engine.sync_once()
        assert result.status == "backoff"
        assert result.error == "invalid_response"
        row = store.get_event_by_msg("box01", "m1")
        # 不滞留在 syncing（无需等待 120s 租约）
        assert row["sync_state"] == "pending"
        assert row["sync_attempts"] == 1
        assert row["last_error"] == "invalid_response"
        assert row["next_retry_at"] is not None
    finally:
        store.close()


def test_push_drains_multiple_batches_per_round(tmp_path, monkeypatch):
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        for index in range(5):
            store.ingest_event(
                event_input(
                    f"m{index}",
                    event_id=f"e{index}",
                    ts=f"2027-01-02T08:0{index}:00Z",
                )
            )
        client = FakeCloudClient()
        engine = make_engine(
            store,
            config=make_config(batch_size=2),
            client=client,
            wall_clock=wall,
        )
        result = engine.sync_once()
        assert result.status == "idle"
        assert result.accepted == 5
        assert result.pushed == 5
        assert len(client.push_calls) == 3
        assert [len(call["events"]) for call in client.push_calls] == [2, 2, 1]
        assert store.count_pending_events() == 0
        for index in range(5):
            assert (
                store.get_event_by_msg("box01", f"m{index}")["sync_state"]
                == "synced"
            )

        # 有界：每轮最多 MAX_PUSH_BATCHES_PER_ROUND 批
        for index in range(5, 7):
            store.ingest_event(
                event_input(
                    f"m{index}",
                    event_id=f"e{index}",
                    ts=f"2027-01-02T09:0{index}:00Z",
                )
            )
        monkeypatch.setattr(sync, "MAX_PUSH_BATCHES_PER_ROUND", 1)
        client2 = FakeCloudClient()
        engine2 = make_engine(
            store,
            config=make_config(batch_size=1),
            client=client2,
            wall_clock=wall,
        )
        result2 = engine2.sync_once()
        assert result2.accepted == 1
        assert len(client2.push_calls) == 1
        assert store.count_pending_events() == 1
    finally:
        store.close()


def test_base_url_invalid_port_hosts_and_ipv6_long_domain(caplog):
    caplog.set_level(logging.ERROR, logger="companion.medicine_sync")
    base_env = {
        sync.SYNC_ENABLE_ENV: "1",
        sync.CLOUD_TOKEN_ENV: "secret-token",
    }
    for bad in (
        "https://example.com:abc",
        "https://example.com:99999",
        "https://a..b.example",
        "https://_bad.example.com",
        "https://999.999.999.999",
        "https://bad host.example",
    ):
        caplog.clear()
        cfg = load_sync_config(
            {**base_env, sync.CLOUD_BASE_URL_ENV: bad}
        )
        assert cfg.enabled is False, bad
        assert "secret-token" not in caplog.text
    # 超过 64 字符的合法长域名可用
    long_host = "a" * 60 + ".example.com"
    cfg_long = load_sync_config(
        {
            **base_env,
            sync.CLOUD_BASE_URL_ENV: f"https://{long_host}:8443/api",
        }
    )
    assert cfg_long.enabled is True
    assert cfg_long.base_url == f"https://{long_host}:8443/api"
    # IPv6 字面量与 localhost 可用
    cfg_v6 = load_sync_config(
        {**base_env, sync.CLOUD_BASE_URL_ENV: "https://[::1]:8443"}
    )
    assert cfg_v6.enabled is True
    assert cfg_v6.base_url == "https://[::1]:8443"
    cfg_local = load_sync_config(
        {**base_env, sync.CLOUD_BASE_URL_ENV: "https://localhost:8443"}
    )
    assert cfg_local.enabled is True


def test_http_client_blocks_redirects_and_limits_response_size(monkeypatch):
    def opener(req, timeout, context):
        raise urllib.error.HTTPError(req.full_url, 302, "Found", None, None)

    client = HttpCloudClient(
        "https://cloud.example.test", "secret-token", opener=opener
    )
    # 默认 opener 安装禁用重定向 handler
    assert any(
        isinstance(handler, sync._NoRedirectHandler)
        for handler in client._url_opener.handlers
    )
    assert sync._NoRedirectHandler().redirect_request(
        None, None, 302, "Found", {}, "http://evil.example"
    ) is None
    with pytest.raises(CloudError) as excinfo:
        client.push_events({"batchId": "b1", "events": []})
    assert excinfo.value.code == "redirect_blocked"
    assert excinfo.value.retryable is False

    # 响应体超上限报错
    monkeypatch.setattr(sync, "MAX_SYNC_RESPONSE_BYTES", 64)
    client2 = HttpCloudClient(
        "https://cloud.example.test",
        "secret-token",
        opener=lambda req, timeout, context: FakeResponse(200, "x" * 100),
    )
    with pytest.raises(CloudError) as excinfo2:
        client2.pull_events("medbox", None, 10)
    assert excinfo2.value.code == "response_too_large"
    assert "secret-token" not in str(excinfo2.value)

    # 默认 opener 可用（不因 context 参数报 TypeError），连接失败映射为 network_error
    default_client = HttpCloudClient(
        "https://127.0.0.1:1", "secret-token", timeout_sec=0.5
    )
    with pytest.raises(CloudError) as excinfo3:
        default_client.pull_events("medbox", None, 10)
    assert excinfo3.value.code == "network_error"


def test_token_file_owner_exec_bits_fstat_checks(tmp_path, caplog):
    import os
    from pathlib import Path

    caplog.set_level(logging.ERROR, logger="companion.medicine_sync")
    token_file = tmp_path / "cloud.token"
    token_file.write_text("tok-value\n", encoding="utf-8")
    base_env = {
        sync.SYNC_ENABLE_ENV: "1",
        sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test",
        sync.CLOUD_TOKEN_FILE_ENV: str(token_file),
    }
    if os.name != "nt":
        os.chmod(token_file, 0o600)
        os.chmod(token_file, 0o700)  # 含执行位 -> 拒绝
        caplog.clear()
        assert load_sync_config(dict(base_env)).enabled is False
        assert "权限过宽" in caplog.text
        os.chmod(token_file, 0o400)  # 0400 允许
        assert load_sync_config(dict(base_env)).enabled is True
        # 属主非当前用户 -> 拒绝（monkeypatch geteuid 模拟）
        os.chmod(token_file, 0o600)
        monkeypatch_euid = None
        try:
            monkeypatch_euid = os.geteuid
            os.geteuid = lambda: monkeypatch_euid() + 1  # type: ignore[assignment]
            caplog.clear()
            assert load_sync_config(dict(base_env)).enabled is False
            assert "属主" in caplog.text
        finally:
            if monkeypatch_euid is not None:
                os.geteuid = monkeypatch_euid  # type: ignore[assignment]

    # 目录路径不是普通文件
    dir_path = tmp_path / "token_dir"
    dir_path.mkdir()
    caplog.clear()
    cfg = load_sync_config(
        {
            sync.SYNC_ENABLE_ENV: "1",
            sync.CLOUD_BASE_URL_ENV: "https://cloud.example.test",
            sync.CLOUD_TOKEN_FILE_ENV: str(dir_path),
        }
    )
    assert cfg.enabled is False
    assert "普通文件" in caplog.text or "读取失败" in caplog.text


def test_pull_plans_incremental_update_preserves_other_drugs(tmp_path):
    wall = FakeWallClock()
    store = make_store(tmp_path, clock=wall)
    try:
        first = FakeCloudClient()
        first.plans_outcomes.append(
            {
                "plans": [
                    {
                        "draft_id": 2,
                        "status": "confirmed",
                        "name": "药A",
                        "dosage": "1片",
                        "times": ["08:00"],
                        "planVersion": 1,
                        "updatedAt": "2027-01-02T08:00:00Z",
                    },
                    {
                        "draft_id": 3,
                        "status": "confirmed",
                        "name": "药B",
                        "dosage": "2片",
                        "times": ["12:00"],
                        "planVersion": 1,
                        "updatedAt": "2027-01-02T08:00:00Z",
                    },
                ],
                "nextCursor": "p1",
                "hasMore": False,
            }
        )
        engine = make_engine(store, client=first, wall_clock=wall)
        assert engine.sync_once().status == "idle"
        schedules = json.loads(store.get_plan("box01")["payload_json"])[
            "schedules"
        ]
        assert {s["medName"] for s in schedules} == {"药A", "药B"}
        assert len(schedules) == 2
        assert store.list_conflicts("box01") == []

        # 增量更新药A（只返回药A变更）：药B 计划仍保留，不互相覆盖
        wall.advance(60)
        second = FakeCloudClient()
        second.plans_outcomes.append(
            {
                "plans": [
                    {
                        "draft_id": 2,
                        "status": "confirmed",
                        "name": "药A",
                        "dosage": "1片",
                        "times": ["07:00"],
                        "planVersion": 2,
                        "updatedAt": "2027-01-02T09:00:00Z",
                    }
                ],
                "nextCursor": "p2",
                "hasMore": False,
            }
        )
        engine2 = make_engine(store, client=second, wall_clock=wall)
        assert engine2.sync_once().status == "idle"
        payload = json.loads(store.get_plan("box01")["payload_json"])
        schedules2 = payload["schedules"]
        assert len(schedules2) == 2
        drug_a = [s for s in schedules2 if s["medName"] == "药A"]
        drug_b = [s for s in schedules2 if s["medName"] == "药B"]
        assert [s["time"] for s in drug_a] == ["07:00"]
        assert [s["time"] for s in drug_b] == ["12:00"]
        assert store.get_plan("box01")["plan_version"] == 2
        assert store.list_conflicts("box01") == []
        assert (
            store.get_sync_state("cloud", "plans_pull:medbox")["cursor"]
            == "p2"
        )
    finally:
        store.close()
