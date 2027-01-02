"""medicine_store.py 本地存储离线单元测试（SQLite 临时目录，无网络/硬件依赖）。

覆盖：DDL/schema_version/WAL/权限、迁移与高版本拒绝/损坏降级、唯一约束、
msgId 幂等、LWW 冲突与 tie-breaker、脱敏冲突日志、双唯一键四类组合与跨行
合并、提醒闭环、计划/草稿、保留期/备份/导出/清除、boxId 映射。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import sqlite3
from pathlib import Path

import pytest

from companion import medicine_store as ms
from companion.medicine_store import (
    EventInput,
    MedicineStore,
    MedicineStoreError,
    StoreConfig,
    StoreVersionError,
    UnknownBoxError,
    DeviceMismatchError,
    compute_event_content_hash,
    decide_lww,
    load_store_config,
    parse_box_device_map,
)


class FakeWallClock:
    def __init__(self, moment: datetime | None = None):
        self.moment = moment or datetime(2027, 1, 2, 9, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment = self.moment + timedelta(seconds=seconds)


def make_store(tmp_path, **kwargs):
    clock = kwargs.pop("clock", None) or FakeWallClock()
    values = {
        "enabled": True,
        "db_path": str(tmp_path / "data" / "medicine.db"),
    }
    values.update(kwargs)
    store = MedicineStore(StoreConfig(**values), wall_clock=clock)
    return store, clock


def event_input(
    msg_id: str = "msg-1",
    *,
    box_id: str = "box01",
    event_id: str | None = "evt-1",
    msg_id_synth: int = 0,
    ts: str = "2027-01-02T08:00:00Z",
    type_: str = "reminded",
    raw_channel: str = "reminder/triggered",
    raw_event: str = "reminder.triggered",
    ts_source: str = "synced",
    compartment: int | None = 1,
    medicine: str | None = "演示药名A",
    detail: dict | None = None,
    reminder_id: str | None = None,
    schedule_id: str | None = "s1",
    seq: int | None = 42,
    source: str = "box_mqtt",
    version: int = 1,
    device_id: str | None = None,
    remote_id: str | None = None,
    remote_received_at: str | None = None,
    synced_at: str | None = None,
) -> EventInput:
    if detail is None:
        detail = {"doseText": "1片"}
    return EventInput(
        box_id=box_id,
        msg_id=msg_id,
        msg_id_synth=msg_id_synth,
        event_id=event_id,
        type=type_,
        raw_channel=raw_channel,
        raw_event=raw_event,
        ts=ts,
        ts_source=ts_source,
        compartment=compartment,
        medicine=medicine,
        detail=detail,
        reminder_id=reminder_id,
        schedule_id=schedule_id,
        seq=seq,
        source=source,
        version=version,
        device_id=device_id,
        remote_id=remote_id,
        remote_received_at=remote_received_at,
        synced_at=synced_at,
    )


# ---------------------------------------------------------------------------
# 1. 配置 / 开关 / DDL / 权限
# ---------------------------------------------------------------------------
def test_store_default_disabled_no_side_effects(tmp_path, monkeypatch):
    default_path = tmp_path / "default" / "medicine.db"
    monkeypatch.setattr(ms, "DEFAULT_DB_PATH", str(default_path))
    cfg = load_store_config({})
    assert cfg.enabled is False
    assert not default_path.exists()
    assert not default_path.parent.exists()
    # 非 1 值告警并保持关闭
    cfg2 = load_store_config({ms.STORE_ENABLE_ENV: "yes"})
    assert cfg2.enabled is False
    assert not default_path.exists()


def test_store_config_env_and_fallbacks(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_store")
    db_path = tmp_path / "med.db"
    env = {
        ms.STORE_ENABLE_ENV: "1",
        ms.DB_PATH_ENV: str(db_path),
        ms.RETENTION_DAYS_ENV: "abc",
        ms.CONFLICT_RETENTION_DAYS_ENV: "99999",
        ms.BOX_DEVICE_MAP_ENV: "box01:medbox, bad, box02:device-2",
    }
    cfg = load_store_config(env)
    assert cfg.enabled is True
    assert cfg.db_path == str(db_path)
    assert cfg.retention_days == 90
    assert cfg.conflict_retention_days == 90
    assert cfg.box_device_map == (("box01", "medbox"), ("box02", "device-2"))
    assert "非整数" in caplog.text
    assert "超出范围" in caplog.text

    # 指向仓库目录内拒绝并回落默认（不创建文件）
    repo_path = Path(ms.__file__).resolve().parent.parent / "data" / "x.db"
    cfg2 = load_store_config(
        {ms.STORE_ENABLE_ENV: "1", ms.DB_PATH_ENV: str(repo_path)}
    )
    assert cfg2.db_path != str(repo_path)
    assert not repo_path.exists()


def test_fresh_schema_tables_version_wal(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        tables = {
            row["name"]
            for row in store._read(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {
            "meta",
            "time_sync",
            "boxes",
            "events",
            "reminders",
            "plans",
            "plan_versions",
            "drafts",
            "drugs",
            "sync_state",
            "conflicts",
        } <= tables
        assert store.schema_version() == 1
        assert store.pragma_user_version() == 1
        assert store.journal_mode() == "wal"
        assert store.foreign_key_check() == []
        assert store.integrity_check() == "ok"
        meta_keys = {
            row["key"] for row in store._read("SELECT key FROM meta")
        }
        assert {"schema_version", "created_at", "app_version", "store_scope"} <= meta_keys
    finally:
        store.close()


def test_permissions_dir_0700_file_0600_backup_export(tmp_path, monkeypatch):
    calls: list[tuple[str, int]] = []
    real_chmod = os.chmod

    def recorder(path, mode, *args, **kwargs):
        calls.append((os.path.abspath(str(path)), int(mode)))
        return real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", recorder)
    store, _ = make_store(tmp_path)
    try:
        db_abs = os.path.abspath(str(tmp_path / "data" / "medicine.db"))
        data_dir = os.path.abspath(str(tmp_path / "data"))
        assert any(path == data_dir and mode == 0o700 for path, mode in calls)
        assert any(path == db_abs and mode == 0o600 for path, mode in calls)
        store.ingest_event(event_input())
        backup_path = str(tmp_path / "backup" / "med.bak")
        store.backup(backup_path)
        assert any(
            path == os.path.abspath(backup_path) and mode == 0o600
            for path, mode in calls
        )
        export_path = str(tmp_path / "export.jsonl")
        store.export_events_jsonl(export_path)
        assert any(
            path == os.path.abspath(export_path) and mode == 0o600
            for path, mode in calls
        )
    finally:
        store.close()


def test_private_files_created_with_0600_mode(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path)
    open_calls: list[tuple[str, int, int]] = []
    real_open = os.open

    def recording_open(path, flags, mode=0o777, *args, **kwargs):
        open_calls.append((os.path.abspath(str(path)), int(flags), int(mode)))
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    try:
        store.ingest_event(event_input())
        backup_path = str(tmp_path / "b" / "med.bak")
        store.backup(backup_path)
        export_path = str(tmp_path / "e" / "events.jsonl")
        store.export_events_jsonl(export_path)
    finally:
        store.close()
    backup_abs = os.path.abspath(backup_path)
    export_abs = os.path.abspath(export_path)
    backup_calls = [c for c in open_calls if c[0] == backup_abs]
    export_calls = [c for c in open_calls if c[0] == export_abs]
    assert backup_calls and all(mode == 0o600 for _, _, mode in backup_calls)
    assert export_calls and all(mode == 0o600 for _, _, mode in export_calls)


def test_schema_version_too_new_refuses_write_keeps_file(tmp_path):
    store, _ = make_store(tmp_path)
    db_path = store.config.db_path
    store.close()
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version=99")
    conn.commit()
    conn.close()
    with pytest.raises(StoreVersionError):
        MedicineStore(StoreConfig(enabled=True, db_path=db_path))
    assert os.path.exists(db_path)
    # 原文件未被删除或改写为新 schema
    conn = sqlite3.connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 99
    conn.close()


def test_meta_version_too_new_refuses(tmp_path):
    store, _ = make_store(tmp_path)
    db_path = store.config.db_path
    with store._write_tx() as conn:
        conn.execute(
            "UPDATE meta SET value='2' WHERE key='schema_version'"
        )
    store.close()
    with pytest.raises(StoreVersionError):
        MedicineStore(StoreConfig(enabled=True, db_path=db_path))


def test_meta_schema_version_invalid_or_missing_refuses(tmp_path):
    # 非整数字符串不得静默回落 0
    store, _ = make_store(tmp_path / "invalid")
    db_path = store.config.db_path
    with store._write_tx() as conn:
        conn.execute(
            "UPDATE meta SET value='abc' WHERE key='schema_version'"
        )
    store.close()
    with pytest.raises(MedicineStoreError):
        MedicineStore(StoreConfig(enabled=True, db_path=db_path))

    # meta 存在但 schema_version 行缺失
    store2, _ = make_store(tmp_path / "missing")
    db_path2 = store2.config.db_path
    with store2._write_tx() as conn:
        conn.execute("DELETE FROM meta WHERE key='schema_version'")
    store2.close()
    with pytest.raises(StoreVersionError):
        MedicineStore(StoreConfig(enabled=True, db_path=db_path2))


def test_meta_version_valid_repairs_user_version(tmp_path):
    store, _ = make_store(tmp_path)
    db_path = store.config.db_path
    store.close()
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version=0")
    conn.commit()
    conn.close()
    reopened = MedicineStore(StoreConfig(enabled=True, db_path=db_path))
    try:
        assert reopened.pragma_user_version() == 1
        assert reopened.schema_version() == 1
    finally:
        reopened.close()


def test_corrupted_db_open_raises_store_error(tmp_path):
    db_path = tmp_path / "broken.db"
    db_path.write_bytes(b"not a sqlite db" * 200)
    with pytest.raises(MedicineStoreError):
        MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    assert db_path.exists()


def test_migration_from_older_version_backs_up_and_updates(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "medicine.db"
    store = MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    try:
        store.ingest_event(event_input())
    finally:
        store.close()

    # 模拟程序升级到 schema v2：对已有 v1 库执行单事务迁移 + 迁移前在线备份
    with monkeypatch.context() as patch:
        patch.setattr(ms, "SCHEMA_VERSION", 2)
        migrated = MedicineStore(
            StoreConfig(enabled=True, db_path=str(db_path))
        )
        try:
            assert migrated.schema_version() == 2
            assert migrated.pragma_user_version() == 2
            assert migrated.count_events() == 1
        finally:
            migrated.close()
    backup = Path(str(db_path) + ".pre-v1.bak")
    assert backup.is_file()
    conn = sqlite3.connect(str(backup))
    try:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    finally:
        conn.close()
    # 回退到只支持 v1 的程序时拒绝打开且保留文件
    with pytest.raises(StoreVersionError):
        MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    assert db_path.exists()


def test_migration_failure_rolls_back_and_preserves_original(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "medicine.db"
    store = MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    try:
        store.ingest_event(event_input())
    finally:
        store.close()

    def boom(self, conn, key, value):
        raise RuntimeError("migration boom")

    with monkeypatch.context() as patch:
        patch.setattr(ms, "SCHEMA_VERSION", 2)
        patch.setattr(MedicineStore, "_set_meta", boom)
        with pytest.raises(MedicineStoreError):
            MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    # 备份存在，原库仍为 v1 且数据完好
    assert Path(str(db_path) + ".pre-v1.bak").is_file()
    reopened = MedicineStore(StoreConfig(enabled=True, db_path=str(db_path)))
    try:
        assert reopened.schema_version() == 1
        assert reopened.pragma_user_version() == 1
        assert reopened.count_events() == 1
    finally:
        reopened.close()


# ---------------------------------------------------------------------------
# 2. 唯一约束 / 幂等
# ---------------------------------------------------------------------------
def test_unique_constraints_and_msg_id_idempotent(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine_store")
    store, _ = make_store(tmp_path, box_device_map=(("box01", "medbox"),))
    try:
        first = store.ingest_event(event_input())
        second = store.ingest_event(event_input())
        assert first.status == "accepted"
        assert second.status == "duplicate"
        assert store.count_events() == 1
        assert store.list_conflicts() == []

        # 数据库层唯一约束（(box_id, msg_id)）
        conn = store._require_conn()
        row = conn.execute("SELECT * FROM events").fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO events(
                  box_id, device_id, type, raw_channel, ts, content_hash,
                  received_at, created_at, updated_at, msg_id
                ) VALUES ('box01','box01','x','event','2027-01-02T08:00:00Z',
                          'h','2027-01-02T08:00:00Z','2027-01-02T08:00:00Z',
                          '2027-01-02T08:00:00Z', ?)
                """,
                (row["msg_id"],),
            )
        # (box_id, event_id) 部分唯一索引
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO events(
                  box_id, device_id, type, raw_channel, ts, content_hash,
                  received_at, created_at, updated_at, msg_id, event_id
                ) VALUES ('box01','box01','x','event','2027-01-02T08:01:00Z',
                          'h','2027-01-02T08:01:00Z','2027-01-02T08:01:00Z',
                          '2027-01-02T08:01:00Z', 'other-msg', ?)
                """,
                (row["event_id"],),
            )
        # boxes.device_id 唯一 / 显式映射不一致拒绝
        with pytest.raises(ms.DeviceMismatchError):
            store.ensure_box("box01", device_id="another-device")
        store2, _ = make_store(tmp_path / "uniq")
        try:
            store2.ensure_box("box01", device_id="devA")
            with pytest.raises(MedicineStoreError):
                store2.ensure_box("box02", device_id="devA")
        finally:
            store2.close()
        # 多行 event_id 为 NULL 不受部分唯一索引限制
        assert store.ingest_event(event_input("m-null-1", event_id=None)).status == "accepted"
        assert store.ingest_event(event_input("m-null-2", event_id=None)).status == "accepted"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3. LWW 冲突与 tie-breaker
# ---------------------------------------------------------------------------
def test_decide_lww_rules():
    base = {
        "ts": "2027-01-02T08:00:00Z",
        "version": 1,
        "seq": 1,
        "source": "local",
        "content_hash": "aaa",
    }
    # ts 大者胜
    assert decide_lww(base, {**base, "ts": "2027-01-02T08:00:01Z"}) == (
        "remote",
        None,
    )
    assert decide_lww({**base, "ts": "2027-01-02T08:00:02Z"}, base) == (
        "local",
        None,
    )
    # ts 相等 -> 来源优先级（Q-08 已拍板）：box_mqtt/box_catchup 平级 > local > cloud_sync
    assert decide_lww(
        {**base, "source": "cloud_sync"}, {**base, "source": "local"}
    ) == ("remote", "source")
    assert decide_lww(
        {**base, "source": "local"}, {**base, "source": "box_mqtt"}
    ) == ("remote", "source")
    assert decide_lww(
        {**base, "source": "box_mqtt"}, {**base, "source": "box_catchup"}
    ) == ("equal", None)
    assert decide_lww(
        {**base, "source": "box_catchup"}, {**base, "source": "box_mqtt"}
    ) == ("equal", None)
    # 来源优先级先于 version/seq：药盒源即使 version/seq 更低也胜出
    assert decide_lww(
        {**base, "source": "cloud_sync", "version": 9, "seq": 99},
        {**base, "source": "box_mqtt", "version": 1, "seq": 1},
    ) == ("remote", "source")
    assert decide_lww(
        {**base, "source": "local", "version": 1, "seq": 1},
        {**base, "source": "cloud_sync", "version": 5, "seq": 50},
    ) == ("local", "source")
    # 来源相同 -> version
    assert decide_lww(base, {**base, "version": 2}) == ("remote", "version")
    assert decide_lww(
        {**base, "source": "box_mqtt", "version": 1},
        {**base, "source": "box_mqtt", "version": 3},
    ) == ("remote", "version")
    # version 相等 -> seq
    assert decide_lww(base, {**base, "seq": 3}) == ("remote", "seq")
    # seq 相等 -> 规范化哈希字典序
    assert decide_lww(
        {**base, "content_hash": "bbb"}, {**base, "content_hash": "aaa"}
    ) == ("local", "hash")
    # 全相同 -> equal
    assert decide_lww(base, base) == ("equal", None)


def test_lww_ts_winner_updates_row_and_logs_conflict(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine_store")
    secret = "秘密药名阿司匹林XYZ"
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input("m1", event_id="e1", ts="2027-01-02T08:00:00Z", medicine=secret)
        )
        outcome = store.ingest_event(
            event_input(
                "m1",
                event_id="e1",
                ts="2027-01-02T08:05:00Z",
                medicine="新药名",
                detail={"doseText": "2片"},
                source="box_catchup",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        assert outcome.conflict_logged is True
        row = store.get_event_by_msg("box01", "m1")
        assert row["medicine"] == "新药名"
        assert row["ts"] == "2027-01-02T08:05:00Z"
        assert row["source"] == "box_catchup"
        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 1
        c = conflicts[0]
        assert c["entity"] == "event"
        assert c["business_key"] == "e1"
        assert c["winner"] == "remote"
        assert c["tie_break"] is None
        # 脱敏：冲突表与日志都不含药名/剂量原文
        dumped = json.dumps(conflicts, ensure_ascii=False)
        assert secret not in dumped
        assert "新药名" not in dumped
        assert "2片" not in dumped
        assert secret not in caplog.text
        assert "新药名" not in caplog.text
    finally:
        store.close()


@pytest.mark.parametrize(
    "local_kwargs, remote_kwargs, expected_winner, expected_tie",
    [
        ({"version": 2}, {"version": 1}, "local", "version"),
        ({"version": 1}, {"version": 3}, "remote", "version"),
        ({"seq": 10}, {"seq": 5}, "local", "seq"),
        ({"seq": 5}, {"seq": 10}, "remote", "seq"),
        (
            {"source": "box_mqtt"},
            {"source": "cloud_sync"},
            "local",
            "source",
        ),
        (
            {"source": "cloud_sync"},
            {"source": "local"},
            "remote",
            "source",
        ),
        # 来源优先级先于 version/seq（Q-08）
        (
            {"source": "cloud_sync", "version": 9, "seq": 99},
            {"source": "box_mqtt", "version": 1, "seq": 1},
            "remote",
            "source",
        ),
        (
            {"source": "local", "version": 1, "seq": 1},
            {"source": "cloud_sync", "version": 7, "seq": 70},
            "local",
            "source",
        ),
    ],
)
def test_lww_tie_breakers_via_store(
    tmp_path, local_kwargs, remote_kwargs, expected_winner, expected_tie
):
    store, _ = make_store(tmp_path)
    try:
        base = {
            "event_id": "e-tie",
            "ts": "2027-01-02T08:00:00Z",
            "detail": {"doseText": "1片"},
        }
        store.ingest_event(event_input("m-tie", **base, **local_kwargs))
        outcome = store.ingest_event(event_input("m-tie", **base, **remote_kwargs))
        # 内容相同（detail/medicine/ts 等一致）时哈希相同，会被判 duplicate；
        # 为制造冲突需让内容不同，这里换药名
        if outcome.status == "duplicate":
            outcome = store.ingest_event(
                event_input(
                    "m-tie",
                    **{**base, "medicine": "另一药名"},
                    **remote_kwargs,
                )
            )
        assert outcome.status == "conflict"
        assert outcome.winner == expected_winner
        assert outcome.tie_break == expected_tie
    finally:
        store.close()


def test_lww_hash_tie_breaker_via_store(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        # 同一来源/版本/seq/ts，内容不同 -> 哈希字典序大者胜
        a = event_input(
            "m-h",
            event_id="e-h",
            ts="2027-01-02T08:00:00Z",
            detail={"doseText": "a"},
            version=1,
            seq=1,
        )
        b = event_input(
            "m-h",
            event_id="e-h",
            ts="2027-01-02T08:00:00Z",
            detail={"doseText": "b"},
            version=1,
            seq=1,
        )
        hash_a = compute_event_content_hash(
            type=a.type,
            ts=a.ts,
            ts_source=a.ts_source,
            compartment=a.compartment,
            medicine=a.medicine,
            detail=a.detail,
            reminder_id=a.reminder_id,
            schedule_id=a.schedule_id,
            seq=a.seq,
        )
        hash_b = compute_event_content_hash(
            type=b.type,
            ts=b.ts,
            ts_source=b.ts_source,
            compartment=b.compartment,
            medicine=b.medicine,
            detail=b.detail,
            reminder_id=b.reminder_id,
            schedule_id=b.schedule_id,
            seq=b.seq,
        )
        assert hash_a != hash_b
        store.ingest_event(a)
        outcome = store.ingest_event(b)
        assert outcome.status == "conflict"
        assert outcome.tie_break == "hash"
        expected = "local" if hash_a > hash_b else "remote"
        assert outcome.winner == expected
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. 同 event_id 不同 msg_id 四类到达组合
# ---------------------------------------------------------------------------
def test_only_event_row_synth_then_real_same_content_identifier_completion(
    tmp_path,
):
    store, _ = make_store(tmp_path)
    try:
        cloud = event_input(
            "cloud:medbox:100",
            event_id="evt-42",
            msg_id_synth=1,
            source="cloud_sync",
            remote_id="100",
            synced_at="2027-01-02T08:00:05Z",
            device_id="medbox",
        )
        assert store.ingest_event(cloud).status == "accepted"
        real = event_input(
            "b01-real-42",
            event_id="evt-42",
            msg_id_synth=0,
            source="box_mqtt",
            device_id="medbox",
        )
        outcome = store.ingest_event(real)
        assert outcome.status == "accepted"
        assert outcome.identifier_completed is True
        row = store.get_event_by_event_id("box01", "evt-42")
        assert row["msg_id"] == "b01-real-42"
        assert row["msg_id_synth"] == 0
        assert row["remote_id"] == "100"
        assert row["synced_at"] is not None
        assert store.count_events() == 1
        assert store.list_conflicts() == []
    finally:
        store.close()


def test_only_event_row_synth_then_real_conflict_replaces_msg_id(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "cloud:medbox:101",
                event_id="evt-43",
                msg_id_synth=1,
                source="cloud_sync",
                ts="2027-01-02T08:00:00Z",
                medicine="旧药",
                remote_id="101",
                synced_at="2027-01-02T08:00:05Z",
            )
        )
        # 新来真实 msgId，较新 ts，内容不同 -> 新来胜出
        outcome = store.ingest_event(
            event_input(
                "real-43",
                event_id="evt-43",
                msg_id_synth=0,
                source="box_mqtt",
                ts="2027-01-02T08:10:00Z",
                medicine="新药",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        assert outcome.msg_id == "real-43"
        assert outcome.msg_id_synth == 0
        row = store.get_event_by_event_id("box01", "evt-43")
        assert row["msg_id"] == "real-43"
        assert row["msg_id_synth"] == 0
        assert row["medicine"] == "新药"
        assert row["sync_state"] == "pending"
        assert row["remote_id"] == "101"
        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 1
        assert conflicts[0]["business_key"] == "evt-43"
        assert conflicts[0]["winner"] == "remote"
    finally:
        store.close()


def test_only_event_row_real_then_synth_same_content_keeps_real_msg(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "b01-real-50",
                event_id="evt-50",
                source="box_mqtt",
                device_id="medbox",
            )
        )
        outcome = store.ingest_event(
            event_input(
                "cloud:medbox:200",
                event_id="evt-50",
                msg_id_synth=1,
                source="cloud_sync",
                remote_id="200",
                synced_at="2027-01-02T08:00:10Z",
                device_id="medbox",
            )
        )
        assert outcome.status == "duplicate"
        row = store.get_event_by_event_id("box01", "evt-50")
        assert row["msg_id"] == "b01-real-50"
        assert row["msg_id_synth"] == 0
        assert row["remote_id"] == "200"
        assert row["sync_state"] == "synced"
        assert store.list_conflicts() == []
    finally:
        store.close()


def test_only_event_row_real_then_synth_conflict_keeps_real_msg(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "b01-real-51",
                event_id="evt-51",
                source="box_mqtt",
                ts="2027-01-02T08:00:00Z",
                medicine="盒端",
            )
        )
        # 合成（云端）记录较新 ts 胜出内容，但必须保留既有真实 msg_id
        outcome = store.ingest_event(
            event_input(
                "cloud:medbox:201",
                event_id="evt-51",
                msg_id_synth=1,
                source="cloud_sync",
                ts="2027-01-02T09:00:00Z",
                medicine="云端新",
                remote_id="201",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        row = store.get_event_by_event_id("box01", "evt-51")
        assert row["msg_id"] == "b01-real-51"
        assert row["msg_id_synth"] == 0
        assert row["medicine"] == "云端新"
        assert row["sync_state"] == "synced"
        assert store.count_events() == 1
    finally:
        store.close()


def test_only_event_row_both_real_different_msg(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "real-a",
                event_id="evt-60",
                source="box_mqtt",
                ts="2027-01-02T08:00:00Z",
                medicine="甲",
            )
        )
        # 同内容 -> duplicate 且保留既有 msg_id
        dup = store.ingest_event(
            event_input(
                "real-b",
                event_id="evt-60",
                source="box_catchup",
                ts="2027-01-02T08:00:00Z",
                medicine="甲",
                remote_id="300",
                remote_received_at="2027-01-02T08:00:30Z",
            )
        )
        assert dup.status == "duplicate"
        row = store.get_event_by_event_id("box01", "evt-60")
        assert row["msg_id"] == "real-a"
        assert row["remote_id"] == "300"
        # 不同内容，新来胜出 -> msg_id 采用胜出记录的值
        outcome = store.ingest_event(
            event_input(
                "real-c",
                event_id="evt-60",
                source="box_mqtt",
                ts="2027-01-02T09:00:00Z",
                medicine="乙",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        row = store.get_event_by_event_id("box01", "evt-60")
        assert row["msg_id"] == "real-c"
        assert row["medicine"] == "乙"
        assert store.count_events() == 1
    finally:
        store.close()


def test_only_event_row_both_synth_keeps_existing_msg(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "cloud:medbox:1",
                event_id="evt-70",
                msg_id_synth=1,
                source="cloud_sync",
                ts="2027-01-02T08:00:00Z",
                medicine="旧",
            )
        )
        outcome = store.ingest_event(
            event_input(
                "cloud:medbox:2",
                event_id="evt-70",
                msg_id_synth=1,
                source="cloud_sync",
                ts="2027-01-02T09:00:00Z",
                medicine="新",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        row = store.get_event_by_event_id("box01", "evt-70")
        assert row["msg_id"] == "cloud:medbox:1"
        assert row["msg_id_synth"] == 1
        assert row["medicine"] == "新"
        assert store.count_events() == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. 跨行合并（M、E 命中不同行）
# ---------------------------------------------------------------------------
def test_cross_row_merge_same_content_prefers_real_and_b_row_msg(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        # 行 B：云端合成 msg_id，持有 event_id=e1
        store.ingest_event(
            event_input(
                "cloud:medbox:9",
                event_id=None,
                msg_id_synth=1,
                source="cloud_sync",
                medicine="同内容",
            )
        )
        row_b = store.get_event_by_msg("box01", "cloud:medbox:9")
        assert row_b is not None
        with store._write_tx() as conn:
            conn.execute(
                "UPDATE events SET event_id='e1' WHERE id=?",
                (row_b["id"],),
            )
        # 行 A：真实 msg_id，event_id 为空
        store.ingest_event(
            event_input(
                "m-box-9",
                event_id=None,
                msg_id_synth=0,
                source="box_mqtt",
                medicine="同内容",
            )
        )
        row_a = store.get_event_by_msg("box01", "m-box-9")
        assert row_a["id"] != row_b["id"]
        # 新来记录同时命中 M(行 A) 与 E(行 B) -> 跨行合并
        outcome = store.ingest_event(
            event_input(
                "m-box-9",
                event_id="e1",
                msg_id_synth=0,
                source="box_mqtt",
                medicine="同内容",
            )
        )
        assert outcome.merged is True
        assert outcome.status == "accepted"
        assert outcome.msg_id == "m-box-9"
        assert outcome.msg_id_synth == 0
        assert store.count_events() == 1
        row = store.get_event_by_event_id("box01", "e1")
        assert row["id"] == row_a["id"]
        assert row["msg_id"] == "m-box-9"
        assert row["event_id"] == "e1"
        assert store.list_conflicts() == []
        assert store.foreign_key_check() == []
    finally:
        store.close()


def test_cross_row_merge_different_content_logs_conflict_and_frees_unique_keys(
    tmp_path,
):
    store, _ = make_store(tmp_path)
    try:
        # B：合成 msg 命中 E，内容较新（ts 更大）-> 应胜出内容
        store.ingest_event(
            event_input(
                "cloud:medbox:11",
                event_id="evt-merge",
                msg_id_synth=1,
                source="cloud_sync",
                ts="2027-01-02T10:00:00Z",
                medicine="云端胜",
                remote_id="11",
                synced_at="2027-01-02T10:00:05Z",
            )
        )
        # A：真实 msg，event_id 为空，内容较旧
        store.ingest_event(
            event_input(
                "m-box-11",
                event_id=None,
                msg_id_synth=0,
                source="box_mqtt",
                ts="2027-01-02T08:00:00Z",
                medicine="盒端旧",
            )
        )
        row_a = store.get_event_by_msg("box01", "m-box-11")
        row_b = store.get_event_by_msg("box01", "cloud:medbox:11")
        assert row_a["id"] != row_b["id"]
        # 新来记录 msg_id=A 的 msg、event_id=B 的 event_id -> 跨行合并
        outcome = store.ingest_event(
            event_input(
                "m-box-11",
                event_id="evt-merge",
                msg_id_synth=0,
                source="box_mqtt",
                ts="2027-01-02T08:00:00Z",
                medicine="盒端旧",
            )
        )
        assert outcome.merged is True
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        assert outcome.msg_id == "m-box-11"
        assert outcome.msg_id_synth == 0
        assert store.count_events() == 1
        row = store.get_event_by_event_id("box01", "evt-merge")
        assert row["id"] == row_a["id"]
        assert row["msg_id"] == "m-box-11"
        assert row["msg_id_synth"] == 0
        assert row["event_id"] == "evt-merge"
        assert row["medicine"] == "云端胜"
        assert row["remote_id"] == "11"
        conflicts = store.list_conflicts("box01")
        assert len(conflicts) == 1
        assert conflicts[0]["business_key"] == "evt-merge"
        assert conflicts[0]["winner"] == "remote"
        assert store.foreign_key_check() == []
        assert store.integrity_check() == "ok"
    finally:
        store.close()


def test_cross_row_merge_both_real_same_content_prefers_b_msg(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        # B：真实 msg 持有 event_id
        store.ingest_event(
            event_input(
                "real-b",
                event_id="evt-b",
                msg_id_synth=0,
                source="box_catchup",
                medicine="相同",
            )
        )
        # A：真实 msg，event_id 空缺；用另一 msg 先建，再以 event_id 为空入库
        store.ingest_event(
            event_input(
                "real-a",
                event_id=None,
                msg_id_synth=0,
                source="box_mqtt",
                medicine="相同",
            )
        )
        outcome = store.ingest_event(
            event_input(
                "real-a",
                event_id="evt-b",
                msg_id_synth=0,
                source="box_mqtt",
                medicine="相同",
            )
        )
        assert outcome.merged is True
        assert outcome.status == "accepted"
        assert outcome.msg_id == "real-b"
        assert outcome.msg_id_synth == 0
        row = store.get_event_by_event_id("box01", "evt-b")
        assert row["msg_id"] == "real-b"
        assert store.count_events() == 1
        assert store.foreign_key_check() == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. 提醒闭环 / 计划 / 草稿
# ---------------------------------------------------------------------------
def test_reminder_lifecycle_and_historical_marker(tmp_path):
    store, clock = make_store(tmp_path)
    try:
        store.ensure_box("box01", device_id="medbox")
        store.record_reminder(
            "box01",
            reminder_id="rem-1",
            msg_id="m-1",
            schedule_id="s1",
            slot=1,
            med_name="药A",
            dose_text="1片",
            scheduled_ts="2027-01-02T08:00:00Z",
            triggered_ts="2027-01-02T08:00:02Z",
            late_sec=2,
            source="local_plan",
            local_alert=True,
            historical=False,
            now=clock(),
        )
        row = store.get_reminder("rem-1")
        assert row["result"] is None
        assert row["local_alert"] == 1
        assert store.update_reminder_result(
            "box01", "rem-1", "accepted", result_msg_id="rm-1", now=clock()
        ) == 1
        clock.advance(1)
        assert store.update_reminder_result(
            "box01", "rem-1", "played", result_msg_id="rm-2", now=clock()
        ) == 1
        row = store.get_reminder("rem-1")
        assert row["result"] == "played"
        assert row["accepted_at"] is not None
        assert row["played_at"] is not None
        assert row["finished_at"] is not None
        assert row["result_msg_id"] == "rm-2"
        assert row["med_name"] == "药A"

        # 历史补传提醒：result 留空并标注历史（不覆盖已闭环结果）
        store.record_reminder(
            "box01",
            reminder_id="rem-hist",
            msg_id="m-hist",
            triggered_ts="2027-01-01T08:00:00Z",
            historical=True,
            now=clock(),
        )
        hist = store.get_reminder("rem-hist")
        assert hist["result"] is None
        assert hist["reason"] == "history_catchup"
        store.record_reminder(
            "box01",
            reminder_id="rem-1",
            msg_id="m-1",
            historical=True,
            now=clock(),
        )
        assert store.get_reminder("rem-1")["reason"] != "history_catchup"
        assert store.get_reminder("rem-1")["result"] == "played"
    finally:
        store.close()


def test_plan_and_draft_upsert_lww(tmp_path):
    store, clock = make_store(tmp_path)
    try:
        payload = {
            "timezone": "Asia/Shanghai",
            "schedules": [
                {
                    "scheduleId": "s-1",
                    "slot": 1,
                    "time": "08:00",
                    "daysOfWeek": [1, 2, 3, 4, 5, 6, 7],
                    "medName": "药A",
                    "doseText": "1片",
                    "enabled": True,
                }
            ],
        }
        out = store.upsert_plan(
            "box01",
            plan_version=1,
            payload=payload,
            updated_ts="2027-01-02T08:00:00Z",
            confirmed_by="family",
            confirmed_at="2027-01-02T08:00:00Z",
            device_id="medbox",
            now=clock(),
        )
        assert out.status == "accepted"
        plan = store.get_plan("box01")
        assert plan["plan_version"] == 1
        assert plan["schedule_count"] == 1
        assert plan["source"] == "cloud_confirmed"
        # 同内容重复幂等
        assert store.upsert_plan(
            "box01",
            plan_version=1,
            payload=payload,
            updated_ts="2027-01-02T08:00:00Z",
            now=clock(),
        ).status == "duplicate"
        # 新版本不同内容 -> 更新并保留历史
        payload2 = {
            "timezone": "Asia/Shanghai",
            "schedules": [
                {
                    "scheduleId": "s-1",
                    "slot": 1,
                    "time": "09:00",
                    "daysOfWeek": [1, 2, 3, 4, 5, 6, 7],
                    "medName": "药B",
                    "doseText": "2片",
                    "enabled": True,
                }
            ],
        }
        out2 = store.upsert_plan(
            "box01",
            plan_version=2,
            payload=payload2,
            updated_ts="2027-01-03T08:00:00Z",
            now=clock(),
        )
        # 正常云端版本升级不记为冲突
        assert out2.status == "accepted"
        assert store.get_plan("box01")["plan_version"] == 2
        assert store.list_conflicts("box01") == []
        versions = store.list_plan_versions("box01")
        assert [v["plan_version"] for v in versions[:2]] == [1, 2]
        # 旧版本内容不得覆盖新计划（版本回退/冲突 local 胜，写脱敏冲突）
        out3 = store.upsert_plan(
            "box01",
            plan_version=1,
            payload={**payload, "schedules": []},
            updated_ts="2027-01-01T08:00:00Z",
            now=clock(),
        )
        assert out3.status == "conflict"
        assert out3.winner == "local"
        assert store.get_plan("box01")["plan_version"] == 2
        plan_conflicts = store.list_conflicts("box01")
        assert len(plan_conflicts) == 1
        assert plan_conflicts[0]["entity"] == "plan"
        # 冲突日志脱敏：plan 冲突不含药名
        dumped = json.dumps(plan_conflicts, ensure_ascii=False)
        assert "药A" not in dumped and "药B" not in dumped

        # drafts：默认 pending，人工确认闸门由调用方/同步层保证
        d1 = store.upsert_draft(
            "box01",
            device_id="medbox",
            cloud_draft_id=7,
            drug_name="药A",
            times=["08:00"],
            status="pending",
            updated_ts="2027-01-02T08:00:00Z",
            now=clock(),
        )
        assert d1.status == "accepted"
        assert store.list_drafts("box01", status="pending")[0]["cloud_draft_id"] == 7
        # 默认不存 OCR 原图字段（raw_ocr 仅显式提供才写入）
        assert store.list_drafts("box01")[0]["raw_ocr"] is None
        d2 = store.upsert_draft(
            "box01",
            device_id="medbox",
            cloud_draft_id=7,
            drug_name="药A",
            times=["08:00"],
            status="confirmed",
            confirmed_by="family",
            updated_ts="2027-01-03T08:00:00Z",
            now=clock(),
        )
        # 正常 pending -> confirmed 流转不记为冲突
        assert d2.status == "accepted"
        assert store.list_drafts("box01", status="confirmed")[0]["confirmed_by"] == "family"
        assert len(store.list_conflicts("box01")) == 1  # 仅 plan 回退冲突
        # 旧内容不覆盖新草稿（版本回退 -> 冲突 local 胜）
        d3 = store.upsert_draft(
            "box01",
            device_id="medbox",
            cloud_draft_id=7,
            drug_name="药A",
            times=["07:00"],
            status="pending",
            updated_ts="2027-01-01T08:00:00Z",
            now=clock(),
        )
        assert d3.status == "conflict"
        assert d3.winner == "local"
        assert len(store.list_drafts("box01")) == 1
        draft_conflicts = [
            c for c in store.list_conflicts("box01") if c["entity"] == "draft"
        ]
        assert len(draft_conflicts) == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 7. 保留期 / 备份 / 导出 / 清除
# ---------------------------------------------------------------------------
def test_retention_cleanup_respects_sync_state(tmp_path):
    clock = FakeWallClock(datetime(2027, 4, 15, 0, 0, 0, tzinfo=timezone.utc))
    store, _ = make_store(tmp_path, clock=clock, retention_days=90, conflict_retention_days=30)
    try:
        old_ts = "2026-12-01T00:00:00Z"
        new_ts = "2027-04-01T00:00:00Z"
        store.ingest_event(event_input("old-pending", event_id="e1", ts=old_ts))
        store.ingest_event(event_input("old-synced", event_id="e2", ts=old_ts))
        store.mark_event_synced("box01", "old-synced", now=clock())
        store.ingest_event(event_input("new-pending", event_id="e3", ts=new_ts))
        store.record_conflict(
            box_id="box01",
            device_id="medbox",
            entity="event",
            business_key="e-old",
            local_ts=old_ts,
            remote_ts=old_ts,
            winner="local",
            now=datetime(2026, 12, 1, tzinfo=timezone.utc),
        )
        # 云同步启用时：未 synced 的行不清理
        counts = store.cleanup_retention(now=clock(), sync_enabled=True)
        assert counts["events"] == 1
        assert counts["conflicts"] == 1
        remaining = {row["msg_id"] for row in store.list_events()}
        assert remaining == {"old-pending", "new-pending"}
        # 云同步关闭时：过期明细可清理
        counts2 = store.cleanup_retention(now=clock(), sync_enabled=False)
        assert counts2["events"] == 1
        assert [row["msg_id"] for row in store.list_events()] == ["new-pending"]
    finally:
        store.close()


def test_backup_export_and_clear(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input("m1", event_id="e1", medicine="药A", ts="2027-01-02T08:00:00Z")
        )
        store.ingest_event(
            event_input("m2", event_id="e2", medicine="药B", ts="2027-01-03T08:00:00Z")
        )
        store.record_conflict(
            box_id="box01",
            device_id="medbox",
            entity="event",
            business_key="e1",
            local_ts="2027-01-02T08:00:00Z",
            remote_ts="2027-01-02T08:01:00Z",
            winner="local",
        )
        backup_path = tmp_path / "backup" / "med.bak"
        store.backup(str(backup_path))
        assert backup_path.is_file()
        conn = sqlite3.connect(str(backup_path))
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
        finally:
            conn.close()

        export_path = tmp_path / "export.jsonl"
        store.export_events_jsonl(
            str(export_path),
            box_id="box01",
            start_ts="2027-01-03T00:00:00Z",
            include_conflicts=True,
        )
        lines = [
            json.loads(line)
            for line in export_path.read_text(encoding="utf-8").splitlines()
        ]
        assert [line["kind"] for line in lines] == ["event", "conflict"]
        assert lines[0]["msg_id"] == "m2"

        cleared = store.clear_box("box01")
        assert cleared["events"] == 2
        assert cleared["conflicts"] == 1
        assert cleared["boxes"] == 1
        assert store.count_events() == 0
        assert store.list_conflicts() == []
        assert store.get_box("box01") is None
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 8. boxId/device_id 映射 / 同步状态 / 时间同步
# ---------------------------------------------------------------------------
def test_box_device_map_explicit_and_fallback(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_store")
    store, _ = make_store(
        tmp_path, box_device_map=(("box01", "medbox"),)
    )
    try:
        assert store.resolve_device_id("box01") == "medbox"
        assert store.resolve_device_id("box01", "medbox") == "medbox"
        with pytest.raises(DeviceMismatchError):
            store.resolve_device_id("box01", "other")
        with pytest.raises(UnknownBoxError):
            store.resolve_device_id("box02")
        store.ensure_box("box01", device_id="medbox")
        assert store.box_id_for_device("medbox") == "box01"
    finally:
        store.close()

    # 未配置映射：boxId==deviceId 兜底并告警
    caplog.clear()
    store2, _ = make_store(tmp_path / "fallback")
    try:
        assert store2.resolve_device_id("box09") == "box09"
        assert "兜底" in caplog.text
        assert parse_box_device_map({ms.BOX_DEVICE_MAP_ENV: "box01:medbox"}) == (
            ("box01", "medbox"),
        )
    finally:
        store2.close()


def test_pending_queue_claim_stale_recovery_and_watermark(tmp_path):
    clock = FakeWallClock()
    store, _ = make_store(tmp_path, clock=clock)
    try:
        for index in range(3):
            store.ingest_event(
                event_input(f"m{index}", event_id=f"e{index}", ts=f"2027-01-02T08:0{index}:00Z")
            )
        pending = store.list_pending_events(now=clock(), limit=10)
        assert [row["msg_id"] for row in pending] == ["m0", "m1", "m2"]
        claimed = store.claim_events_syncing([r["id"] for r in pending[:2]], now=clock())
        assert [row["msg_id"] for row in claimed] == ["m0", "m1"]
        # 退避中的行不被选出
        store.mark_event_retry(
            "box01",
            "m0",
            "timeout",
            next_retry_at=clock() + timedelta(seconds=300),
            now=clock(),
        )
        assert [r["msg_id"] for r in store.list_pending_events(now=clock())] == ["m2"]
        clock.advance(121)
        # 超过租约的 syncing 行回收为 pending
        recovered = store.recover_stale_syncing(now=clock(), lease_sec=120)
        assert recovered == 1
        assert {r["msg_id"] for r in store.list_pending_events(now=clock())} == {
            "m1",
            "m2",
        }
        store.mark_event_synced("box01", "m0", remote_id="r0", now=clock())
        row = store.get_event_by_msg("box01", "m0")
        assert row["sync_state"] == "synced"
        assert row["remote_id"] == "r0"
        assert row["synced_at"] is not None

        # 确认水位允许稀疏且单调不回退
        store.record_box_catchup_watermark("box01", acked_seq=5, now=clock())
        state = store.get_sync_state("box:box01", "box_catchup")
        assert state["last_acked_seq"] == 5
        store.record_box_catchup_watermark("box01", acked_seq=2, now=clock())
        assert (
            store.get_sync_state("box:box01", "box_catchup")["last_acked_seq"]
            == 5
        )
        store.record_box_catchup_watermark("box01", acked_seq=9, now=clock())
        assert (
            store.get_sync_state("box:box01", "box_catchup")["last_acked_seq"]
            == 9
        )
    finally:
        store.close()


def test_fallback_placeholder_can_rebind_to_reported_device(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_store")
    store, clock = make_store(tmp_path, box_device_map=())
    try:
        # 连接时 time/sync 先按 boxId==deviceId 兜底建占位绑定
        store.record_time_sync_sent("box01", "2027-01-02T08:00:00Z", now=clock())
        assert store.get_box("box01")["device_id"] == "box01"
        # 药盒随后上报真实 deviceId（未配置显式映射）-> 纠正占位绑定
        assert store.ensure_box("box01", device_id="medbox") == "medbox"
        assert store.get_box("box01")["device_id"] == "medbox"
        # 绑定后不再接受其他 deviceId
        with pytest.raises(DeviceMismatchError):
            store.ensure_box("box01", device_id="other")
        assert "已按药盒上报 deviceId 绑定" in caplog.text
    finally:
        store.close()


def test_db_path_with_control_char_falls_back_with_warning(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine_store")
    cfg = load_store_config(
        {ms.STORE_ENABLE_ENV: "1", ms.DB_PATH_ENV: "bad\x00path"}
    )
    assert cfg.enabled is True
    assert "\x00" not in cfg.db_path
    assert "非法字符" in caplog.text


def test_time_sync_and_box_status_records(tmp_path):
    store, clock = make_store(tmp_path)
    try:
        store.ensure_box(
            "box01",
            device_id="medbox",
            mode="secondary",
            status="online",
            fw_version="0.1.0",
            protocol_version="1",
            ts_source="synced",
            capabilities={"lidSensor": True},
            last_seen_ts="2027-01-02T08:00:00Z",
        )
        box = store.get_box("box01")
        assert box["mode"] == "secondary"
        assert box["status"] == "online"
        assert box["device_id"] == "medbox"
        assert json.loads(box["capabilities_json"]) == {"lidSensor": True}
        store.record_time_sync_sent("box01", "2027-01-02T08:00:00Z", now=clock())
        store.record_time_sync_ack("box01", "ok", ts_source="synced", now=clock())
        row = store._read_one("SELECT * FROM time_sync WHERE box_id='box01'")
        assert row["last_result"] == "ok"
        assert row["last_sent_at"] is not None
        assert row["last_ack_at"] is not None
        # 不存任何密钥/凭据列
        columns = {
            r["name"]
            for r in store._read("PRAGMA table_info(time_sync)")
        }
        assert "token" not in columns and "password" not in columns
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 9. 审核回归：冲突去重 / 状态时间语义 / 跨行合并纳入新内容 / 线程安全 / 水位
# ---------------------------------------------------------------------------
def test_conflict_dedupe_and_local_win_does_not_copy_synced_at(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "m1",
                event_id="e1",
                ts="2027-01-02T10:00:00Z",
                medicine="本地新",
                source="box_mqtt",
            )
        )
        incoming = event_input(
            "m1",
            event_id="e1",
            ts="2027-01-02T08:00:00Z",
            medicine="云端旧",
            source="cloud_sync",
            remote_id="remote-1",
            synced_at="2027-01-02T08:00:05Z",
        )
        first = store.ingest_event(incoming)
        assert first.status == "conflict"
        assert first.winner == "local"
        assert first.conflict_logged is True
        row = store.get_event_by_msg("box01", "m1")
        assert row["medicine"] == "本地新"
        assert row["sync_state"] == "pending"
        assert row["synced_at"] is None  # 本地胜出未上云，不继承败出远程的 synced_at
        assert row["remote_id"] == "remote-1"
        # 同键同双方哈希重复冲突去重，不重复写 conflicts
        second = store.ingest_event(incoming)
        assert second.status == "conflict"
        assert second.winner == "local"
        assert second.conflict_logged is False
        assert len(store.list_conflicts("box01")) == 1
    finally:
        store.close()


@pytest.mark.parametrize(
    "existing_synth, incoming_synth, existing_msg, incoming_msg",
    [
        (1, 0, "synth-m", "real-m"),
        (0, 1, "real-m", "cloud:medbox:2"),
        (0, 0, "real-a", "real-c"),
        (1, 1, "synth-a", "cloud:medbox:3"),
    ],
)
def test_only_event_local_win_never_copies_cloud_synced_at(
    tmp_path,
    existing_synth,
    incoming_synth,
    existing_msg,
    incoming_msg,
):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                existing_msg,
                event_id="evt-m5",
                msg_id_synth=existing_synth,
                source="box_mqtt",
                ts="2027-01-02T10:00:00Z",
                medicine="本地",
            )
        )
        outcome = store.ingest_event(
            event_input(
                incoming_msg,
                event_id="evt-m5",
                msg_id_synth=incoming_synth,
                source="cloud_sync",
                ts="2027-01-02T08:00:00Z",
                medicine="云端旧",
                remote_id="remote-m5",
                synced_at="2027-01-02T08:00:05Z",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "local"
        row = store.get_event_by_event_id("box01", "evt-m5")
        assert row["medicine"] == "本地"
        assert row["sync_state"] == "pending"
        assert row["synced_at"] is None
        assert row["remote_id"] == "remote-m5"
    finally:
        store.close()


def test_remote_box_content_clears_old_cloud_synced_at(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        # 既有云端合成行（已 synced）
        store.ingest_event(
            event_input(
                "cloud:medbox:1",
                event_id="evt-clear",
                msg_id_synth=1,
                source="cloud_sync",
                ts="2027-01-02T08:00:00Z",
                medicine="云端旧",
                remote_id="1",
                synced_at="2027-01-02T08:00:05Z",
            )
        )
        # 新来真实盒端内容更新胜出：pending 且不继承旧内容 synced_at
        outcome = store.ingest_event(
            event_input(
                "real-clear",
                event_id="evt-clear",
                msg_id_synth=0,
                source="box_mqtt",
                ts="2027-01-02T09:00:00Z",
                medicine="盒端新",
            )
        )
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        row = store.get_event_by_event_id("box01", "evt-clear")
        assert row["msg_id"] == "real-clear"
        assert row["medicine"] == "盒端新"
        assert row["sync_state"] == "pending"
        assert row["synced_at"] is None
    finally:
        store.close()


def test_merge_cross_rows_considers_incoming_third_content(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        # A：盒端旧内容
        store.ingest_event(
            event_input(
                "m-box",
                event_id=None,
                ts="2027-01-02T08:00:00Z",
                medicine="盒端A",
                source="box_mqtt",
            )
        )
        # B：云端合成行持有 event_id
        store.ingest_event(
            event_input(
                "cloud:medbox:9",
                event_id="evt-m4",
                msg_id_synth=1,
                ts="2027-01-02T08:00:00Z",
                medicine="云端B",
                source="cloud_sync",
                remote_id="9",
                synced_at="2027-01-02T08:00:05Z",
            )
        )
        row_a = store.get_event_by_msg("box01", "m-box")
        row_b = store.get_event_by_msg("box01", "cloud:medbox:9")
        assert row_a["id"] != row_b["id"]
        # 触发合并的新来事件携带更晚内容 C：不得被静默丢弃
        outcome = store.ingest_event(
            event_input(
                "m-box",
                event_id="evt-m4",
                ts="2027-01-02T09:00:00Z",
                medicine="新内容C",
                source="box_mqtt",
            )
        )
        assert outcome.merged is True
        assert outcome.status == "conflict"
        assert outcome.winner == "remote"
        row = store.get_event_by_event_id("box01", "evt-m4")
        assert row["medicine"] == "新内容C"
        assert row["ts"] == "2027-01-02T09:00:00Z"
        assert row["msg_id"] == "m-box"
        assert row["msg_id_synth"] == 0
        assert row["sync_state"] == "pending"
        assert row["synced_at"] is None
        assert store.count_events() == 1
        assert len(store.list_conflicts("box01")) >= 1
        assert store.foreign_key_check() == []
    finally:
        store.close()


def test_merge_cross_rows_incoming_older_loses_to_base(tmp_path):
    store, _ = make_store(tmp_path)
    try:
        store.ingest_event(
            event_input(
                "m-box",
                event_id=None,
                ts="2027-01-02T10:00:00Z",
                medicine="盒端新A",
                source="box_mqtt",
            )
        )
        store.ingest_event(
            event_input(
                "cloud:medbox:10",
                event_id="evt-m4b",
                msg_id_synth=1,
                ts="2027-01-02T08:00:00Z",
                medicine="云端旧B",
                source="cloud_sync",
                synced_at="2027-01-02T08:00:05Z",
            )
        )
        outcome = store.ingest_event(
            event_input(
                "m-box",
                event_id="evt-m4b",
                ts="2027-01-02T07:00:00Z",
                medicine="更旧C",
                source="box_mqtt",
            )
        )
        assert outcome.merged is True
        assert outcome.status == "conflict"
        assert outcome.winner == "local"
        row = store.get_event_by_event_id("box01", "evt-m4b")
        assert row["medicine"] == "盒端新A"
        assert row["ts"] == "2027-01-02T10:00:00Z"
        assert row["msg_id"] == "m-box"
        assert row["sync_state"] == "pending"
        assert store.count_events() == 1
    finally:
        store.close()


def test_concurrent_resolve_and_ingest_are_thread_safe(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store, _ = make_store(tmp_path, box_device_map=(("box01", "medbox"),))
    try:
        def worker(index: int) -> int:
            for j in range(10):
                assert store.resolve_device_id("box01") == "medbox"
                store.ensure_box("box01", status="online")
                store.ingest_event(
                    event_input(
                        f"t{index}-{j}",
                        event_id=f"e{index}-{j}",
                        ts=f"2027-01-02T08:{index:02d}:{j:02d}Z",
                    )
                )
            return index

        with ThreadPoolExecutor(max_workers=6) as pool:
            assert sorted(pool.map(worker, range(6))) == list(range(6))
        assert store.count_events() == 60
        assert store.foreign_key_check() == []
        assert store.integrity_check() == "ok"
    finally:
        store.close()


def test_watermark_zero_does_not_write_and_wal_checkpoint(tmp_path):
    store, clock = make_store(tmp_path)
    try:
        store.record_box_catchup_watermark("box01", acked_seq=0, now=clock())
        assert store.get_sync_state("box:box01", "box_catchup") is None
        store.record_box_catchup_watermark("box01", acked_seq=3, now=clock())
        assert (
            store.get_sync_state("box:box01", "box_catchup")["last_acked_seq"]
            == 3
        )
        store.record_box_catchup_watermark("box01", acked_seq=0, now=clock())
        state = store.get_sync_state("box:box01", "box_catchup")
        assert state["last_acked_seq"] == 3
        assert store.wal_checkpoint_truncate() is True
    finally:
        store.close()


def test_plan_cloud_mirror_allows_same_timestamp_snapshot_update(tmp_path):
    store, clock = make_store(tmp_path)
    try:
        payload_a = {
            "timezone": "Asia/Shanghai",
            "schedules": [{"scheduleId": "s-1", "time": "08:00", "medName": "药A"}],
        }
        payload_b = {
            "timezone": "Asia/Shanghai",
            "schedules": [
                {"scheduleId": "s-1", "time": "08:00", "medName": "药A"},
                {"scheduleId": "s-2", "time": "20:00", "medName": "药B"},
            ],
        }
        assert store.upsert_plan(
            "box01",
            plan_version=1,
            payload=payload_a,
            updated_ts="2027-01-02T08:00:00Z",
            now=clock(),
        ).status == "accepted"
        out = store.upsert_plan(
            "box01",
            plan_version=1,
            payload=payload_b,
            updated_ts="2027-01-02T08:00:00Z",
            cloud_mirror=True,
            now=clock(),
        )
        assert out.status == "accepted"
        plan = store.get_plan("box01")
        assert len(json.loads(plan["payload_json"])["schedules"]) == 2
        assert store.list_conflicts("box01") == []
    finally:
        store.close()
