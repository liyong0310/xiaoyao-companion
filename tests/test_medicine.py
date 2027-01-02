"""medicine.py 药盒 MQTT 联动离线单元测试（无真实 broker/网络/硬件/paho 依赖）。

覆盖：默认关闭零副作用、配置解析与非法值回落、延迟导入与缺依赖、
主题/载荷校验、幂等去重 LRU、提醒→播报链路（accepted/played/重试/超时/
listening/no_speaker/shutting_down）、模板渲染、time/sync、TLS 参数、
日志脱敏、生命周期与 main 集成、现有 HTTP 语义回归。
"""
from __future__ import annotations

import json
import logging
import os
import ssl
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from companion import main, medicine, remote
from companion.medicine import (
    ACK_RESULTS,
    BOX_ID_RE,
    CA_CERT_ENV,
    CLIENT_CERT_ENV,
    CLIENT_KEY_ENV,
    CLIENT_ID_ENV,
    DEFAULT_CLIENT_ID,
    DEFAULT_TIME_SYNC_INTERVAL_SEC,
    DEFAULT_TLS_PORT,
    DEFAULT_TTS_TEMPLATE,
    ENABLE_ENV,
    GENERIC_REMINDER_TEXT,
    HOST_ENV,
    ID_RE,
    KEEPALIVE_SEC,
    LOG_REDACT_ENV,
    MAX_PAYLOAD_BYTES,
    PASSWORD_ENV,
    PLAYED_RECEIPT_ENV,
    PORT_ENV,
    REMINDER_TTL_ENV,
    TLS_ENV,
    TTS_TEMPLATE_ENV,
    TIME_SYNC_INTERVAL_ENV,
    USERNAME_ENV,
    BOX_IDS_ENV,
    DedupeCache,
    MedicineConfig,
    MedicineMqttService,
    MedicineValidationError,
    UnknownMessageTypeError,
    build_result_payload,
    build_time_sync_payload,
    create_mqtt_client,
    format_utc,
    load_medicine_config,
    parse_topic,
    parse_utc_timestamp,
    render_reminder_text,
    start_medicine_service,
    topic_for,
    validate_message,
)
from companion.remote import (
    COMMAND_PLAY_REMINDER,
    COMMAND_SHUTDOWN,
    COMMAND_TEST_ANNOUNCEMENT,
    RemoteApiError,
    RemoteController,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 测试替身：假 MQTT 客户端 / 假 paho / 假时钟 / 假喇叭
# ---------------------------------------------------------------------------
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
    """最小 paho 客户端替身：不打开任何套接字，仅记录调用并可注入回调。"""

    def __init__(self, config=None):
        self.config = config
        self.on_connect = None
        self.on_disconnect = None
        self.on_message = None
        self.subscribed: list = []
        self.published: list[dict] = []
        self.connect_async_calls: list[tuple] = []
        self.disconnect_calls = 0
        self.loop_forever_calls = 0
        self.loop_kwargs: list[dict] = []
        self.connect_async_error: Exception | None = None
        self.publish_error: Exception | None = None
        self.publish_rc = 0
        self.subscribe_error: Exception | None = None
        self._stop_loop = threading.Event()
        self._lock = threading.Lock()

    def connect_async(self, host, port=1883, keepalive=60, **kwargs):
        self.connect_async_calls.append((host, port, keepalive))
        if self.connect_async_error is not None:
            raise self.connect_async_error

    def loop_forever(self, timeout=1.0, retry_first_connection=False):
        self.loop_forever_calls += 1
        self.loop_kwargs.append({
            "timeout": timeout,
            "retry_first_connection": retry_first_connection,
        })
        self._stop_loop.wait(5.0)
        return 0

    def disconnect(self):
        self.disconnect_calls += 1
        self._stop_loop.set()
        return 0

    def subscribe(self, topics, qos=0, **kwargs):
        if self.subscribe_error is not None:
            raise self.subscribe_error
        with self._lock:
            self.subscribed.append(topics)
        return (0, 1)

    def publish(self, topic, payload=None, qos=0, retain=False, **kwargs):
        if self.publish_error is not None:
            raise self.publish_error
        with self._lock:
            self.published.append({
                "topic": topic,
                "payload": bytes(payload or b""),
                "qos": qos,
                "retain": retain,
            })
        return SimpleNamespace(rc=self.publish_rc)

    # ---- 测试驱动辅助 ----
    def simulate_connect(self, reason_code=0):
        assert self.on_connect is not None
        self.on_connect(self, None, SimpleNamespace(), reason_code, None)

    def simulate_disconnect(self, reason_code=1):
        assert self.on_disconnect is not None
        self.on_disconnect(self, None, SimpleNamespace(), reason_code, None)

    def deliver(self, topic, payload, retain=False, qos=1):
        assert self.on_message is not None
        self.on_message(
            self, None, FakeMessage(topic, payload, retain=retain, qos=qos)
        )

    def published_messages(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self.published]

    def payloads(self, channel: str | None = None) -> list[dict]:
        out = []
        for item in self.published_messages():
            if channel is not None and not item["topic"].endswith("/" + channel):
                continue
            out.append(json.loads(item["payload"].decode("utf-8")))
        return out

    def result_payloads(self) -> list[dict]:
        return self.payloads("reminder/result")

    def time_sync_payloads(self) -> list[dict]:
        return self.payloads("time/sync")


class FakePahoClient(FakeClient):
    """记录 init/TLS/凭据参数的假 paho 客户端。"""

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.init_args = args
        self.init_kwargs = kwargs
        self.reconnect_args = None
        self.username_args = None
        self.tls_kwargs = None
        self.tls_insecure = None

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        self.reconnect_args = (min_delay, max_delay)

    def username_pw_set(self, username, password=None):
        self.username_args = (username, password)

    def tls_set(self, **kwargs):
        self.tls_kwargs = kwargs

    def tls_insecure_set(self, value):
        self.tls_insecure = value


def make_fake_paho():
    return SimpleNamespace(
        CallbackAPIVersion=SimpleNamespace(VERSION2="VERSION2"),
        MQTTv311="MQTTv311",
        Client=FakePahoClient,
    )


class FakeClock:
    def __init__(self, now: float = 1000.0):
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeWallClock:
    def __init__(self, moment: datetime | None = None):
        self.moment = moment or datetime(
            2027, 1, 2, 8, 0, 0, tzinfo=timezone.utc
        )

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment = self.moment + timedelta(seconds=seconds)


class RecordingSpeaker:
    def __init__(self, *, available: bool = True, result: bool = True):
        self._available = available
        self._result = result
        self.spoken: list[str] = []
        self.stop_events: list = []

    def available(self) -> bool:
        return self._available

    def speak(self, text: str, stop_event=None) -> bool:
        self.spoken.append(text)
        self.stop_events.append(stop_event)
        return self._result


@pytest.fixture
def services():
    created: list[MedicineMqttService] = []
    yield created
    for svc in created:
        try:
            svc.stop()
        except Exception:
            pass


def make_config(**overrides) -> MedicineConfig:
    values = {
        "host": "127.0.0.1",
        "port": 1883,
        "use_tls": False,
        "box_ids": (),
        "reminder_ttl_sec": 60.0,
        "tts_template": DEFAULT_TTS_TEMPLATE,
        "played_receipt": True,
        "log_redact": True,
        "time_sync_interval_sec": float(DEFAULT_TIME_SYNC_INTERVAL_SEC),
    }
    values.update(overrides)
    return MedicineConfig(**values)


def make_service(
    services: list,
    *,
    controller: RemoteController | None = None,
    config: MedicineConfig | None = None,
    client: FakeClient | None = None,
    start: bool = True,
    connect: bool = True,
    worker_interval: float = 60.0,
    clock: FakeClock | None = None,
    wall_clock: FakeWallClock | None = None,
    **config_overrides,
):
    if controller is None:
        controller = RemoteController(
            microphone_ready=lambda: True, speaker_ready=lambda: True
        )
    if config is None:
        config = make_config(**config_overrides)
    if client is None:
        client = FakeClient(config)
    clock = clock or FakeClock()
    wall_clock = wall_clock or FakeWallClock()
    service = MedicineMqttService(
        config,
        controller,
        client,
        clock=clock,
        wall_clock=wall_clock,
        worker_interval=worker_interval,
    )
    services.append(service)
    if start:
        service.start()
        if connect:
            client.simulate_connect()
    return service, controller, client, clock, wall_clock


# ---------------------------------------------------------------------------
# 消息构造辅助
# ---------------------------------------------------------------------------
CHANNEL_TYPES = {
    "status": "status",
    "heartbeat": "heartbeat",
    "event": "event",
    "reminder/triggered": "reminder.triggered",
    "ack": "ack",
    "plan/state": "plan.state",
}


def make_payload(
    channel: str,
    *,
    box_id: str = "box01",
    msg_id: str = "msg-1",
    ts: str = "2027-01-02T08:00:00Z",
    **fields,
) -> dict:
    payload = {
        "schemaVersion": 1,
        "msgId": msg_id,
        "type": CHANNEL_TYPES[channel],
        "boxId": box_id,
        "ts": ts,
    }
    payload.update(fields)
    return payload


def channel_topic(channel: str, box_id: str = "box01") -> str:
    return f"xiaoyao/medicine/{box_id}/{channel}"


def _enabled_env(overrides: dict | None = None) -> dict:
    env = {
        ENABLE_ENV: "1",
        HOST_ENV: "127.0.0.1",
        TLS_ENV: "0",
        USERNAME_ENV: "test-user",
        PASSWORD_ENV: "test-pass-0123456789",
    }
    if overrides:
        env.update(overrides)
    return env


def deliver_trigger(
    client: FakeClient,
    reminder_id: str = "rem-1",
    *,
    box_id: str = "box01",
    msg_id: str | None = None,
    med_name="阿司匹林",
    dose_text="1片",
    extra: dict | None = None,
) -> dict:
    payload = make_payload(
        "reminder/triggered",
        box_id=box_id,
        msg_id=msg_id or f"m-{uuid.uuid4().hex[:10]}",
        reminderId=reminder_id,
    )
    if med_name is not None:
        payload["medName"] = med_name
    if dose_text is not None:
        payload["doseText"] = dose_text
    if extra:
        payload.update(extra)
    client.deliver(channel_topic("reminder/triggered", box_id), payload)
    return payload


def valid_payload_for(channel: str, **overrides) -> dict:
    if channel == "status":
        fields = {
            "state": "online",
            "fwVersion": "0.1.0",
            "protocolVersion": "1",
            "tsSource": "synced",
            "planVersion": 3,
            "batteryPercent": 86,
            "capabilities": {"lidSensor": True},
        }
    elif channel == "heartbeat":
        fields = {
            "uptimeSec": 123456,
            "batteryPercent": 85,
            "rssiDbm": -58,
            "state": "idle",
        }
    elif channel == "event":
        fields = {
            "eventId": "evt-1",
            "event": "slot_opened",
            "slot": 1,
            "detail": {"source": "sensor"},
            "seq": 42,
        }
    elif channel == "reminder/triggered":
        fields = {
            "reminderId": "box01-20270102-0800-s1",
            "scheduleId": "s1",
            "slot": 1,
            "medName": "演示药名A",
            "doseText": "1片",
            "scheduledTs": "2027-01-02T08:00:00Z",
            "lateSec": 2,
            "source": "local_plan",
            "localAlert": True,
        }
    elif channel == "ack":
        fields = {
            "cmdId": "cmd-time-0001",
            "cmd": "time.sync",
            "result": "ok",
            "detail": {},
        }
    elif channel == "plan/state":
        fields = {
            "planVersion": 4,
            "appliedTs": "2027-01-02T07:00:01Z",
            "scheduleCount": 1,
            "timezone": "Asia/Shanghai",
            "sha256": "abc123",
        }
    else:  # pragma: no cover
        raise AssertionError(channel)
    fields.update(overrides)
    return make_payload(channel, **fields)


def validate(channel: str, payload: dict, **kwargs):
    return validate_message(
        payload,
        topic_box_id=kwargs.pop("topic_box_id", payload.get("boxId", "box01")),
        channel=channel,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 1. 配置与开关
# ---------------------------------------------------------------------------
def test_default_disabled_zero_side_effects(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    import_calls: list[int] = []
    monkeypatch.setattr(
        medicine, "_import_paho_client", lambda: import_calls.append(1)
    )
    controller = RemoteController()
    assert load_medicine_config({}) is None
    assert start_medicine_service(controller, {}) is None
    # 未启用时不导入 paho、不注册监听器、不打日志
    assert import_calls == []
    assert controller._announcement_listeners == []
    assert controller._shutdown_listeners == []
    assert caplog.text == ""


@pytest.mark.parametrize("value", ["0", "yes", "true", "2", " 0 "])
def test_enable_non_one_value_warns_and_stays_off(value, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    assert load_medicine_config({ENABLE_ENV: value}) is None
    assert "仅值为 1" in caplog.text


def test_enabled_missing_host_logs_and_does_not_import_paho(caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    calls: list[int] = []
    controller = RemoteController()
    result = start_medicine_service(
        controller,
        {ENABLE_ENV: "1"},
        paho_loader=lambda: calls.append(1),
    )
    assert result is None
    assert HOST_ENV in caplog.text
    assert "未启动" in caplog.text
    assert calls == []


def test_tls_missing_or_unreadable_ca_fails_clearly(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    env = {ENABLE_ENV: "1", HOST_ENV: "127.0.0.1"}  # TLS 默认启用
    assert load_medicine_config(env) is None
    assert CA_CERT_ENV in caplog.text

    caplog.clear()
    env[CA_CERT_ENV] = str(tmp_path / "missing-ca.pem")
    assert load_medicine_config(env) is None
    assert "不可读" in caplog.text

    caplog.clear()
    env[CA_CERT_ENV] = str(tmp_path)  # 目录不是可读证书文件
    assert load_medicine_config(env) is None
    assert "不可读" in caplog.text


def test_valid_tls_config_reads_ca(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    ca = tmp_path / "ca.pem"
    ca.write_text("dummy-ca", encoding="utf-8")
    cfg = load_medicine_config({
        ENABLE_ENV: "1",
        HOST_ENV: " 127.0.0.1 ",
        CA_CERT_ENV: str(ca),
        USERNAME_ENV: "box-user",
        PASSWORD_ENV: "box-pass",
    })
    assert cfg is not None
    assert cfg.host == "127.0.0.1"
    assert cfg.use_tls is True
    assert cfg.port == DEFAULT_TLS_PORT == 8883
    assert cfg.ca_cert == str(ca)
    assert cfg.client_id == DEFAULT_CLIENT_ID == "xiaoyao-companion"
    assert cfg.played_receipt is True and cfg.log_redact is True
    assert cfg.reminder_ttl_sec == 60.0
    assert cfg.time_sync_interval_sec == 21600.0
    # 凭据不出现在 repr 中
    assert "box-pass" not in repr(cfg)


def test_enable_but_paho_missing_logs_clearly_and_main_keeps_running(caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    env = _enabled_env()

    def failing_loader():
        raise ImportError("No module named 'paho'")

    controller = RemoteController()
    assert start_medicine_service(
        controller, env, paho_loader=failing_loader
    ) is None
    assert "paho-mqtt" in caplog.text
    assert "未安装" in caplog.text
    assert "主程序继续运行" in caplog.text
    assert controller._announcement_listeners == []


def test_client_init_failure_returns_none_and_logs(caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    env = _enabled_env()

    def boom(config):
        raise RuntimeError("client init boom")

    assert start_medicine_service(
        RemoteController(), env, client_factory=boom
    ) is None
    assert "初始化失败" in caplog.text
    assert "主程序继续运行" in caplog.text


def test_start_failure_returns_none_and_cleans_listeners(caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    env = _enabled_env()
    client = FakeClient()
    client.connect_async_error = OSError("connect async boom")
    controller = RemoteController()
    assert start_medicine_service(
        controller, env, client_factory=lambda c: client
    ) is None
    assert "启动失败" in caplog.text
    assert "主程序继续运行" in caplog.text
    assert client.disconnect_calls == 1
    assert controller._announcement_listeners == []
    assert controller._shutdown_listeners == []


def test_tls0_default_port_1883_and_prominent_startup_warning(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    env = _enabled_env()
    cfg = load_medicine_config(env)
    assert cfg is not None
    assert cfg.use_tls is False
    assert cfg.port == 1883
    assert cfg.ca_cert is None

    client = FakeClient()
    controller = RemoteController()
    svc = start_medicine_service(
        controller,
        env,
        client_factory=lambda c: client,
        worker_interval=60.0,
    )
    assert svc is not None
    try:
        assert "禁用 TLS" in caplog.text
        assert "明文" in caplog.text
        assert "仅限可信局域网" in caplog.text
    finally:
        svc.stop()

    # TLS=0 显式端口保留；TLS=1 默认 8883
    env2 = _enabled_env()
    env2[PORT_ENV] = "1884"
    cfg2 = load_medicine_config(env2)
    assert cfg2.port == 1884
    ca = tmp_path / "ca.pem"
    ca.write_text("ca", encoding="utf-8")
    cfg_tls = load_medicine_config({
        ENABLE_ENV: "1",
        HOST_ENV: "127.0.0.1",
        USERNAME_ENV: "u",
        PASSWORD_ENV: "p",
        CA_CERT_ENV: str(ca),
    })
    assert cfg_tls is not None and cfg_tls.use_tls is True
    assert cfg_tls.port == 8883


def test_invalid_env_values_warn_and_fallback(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    ca = tmp_path / "ca.pem"
    ca.write_text("ca", encoding="utf-8")
    cert = tmp_path / "client.pem"
    cert.write_text("cert", encoding="utf-8")
    cfg = load_medicine_config({
        ENABLE_ENV: "1",
        HOST_ENV: "127.0.0.1",
        USERNAME_ENV: "user",
        PASSWORD_ENV: "pass",
        PORT_ENV: "99999",
        TLS_ENV: "weird",
        CA_CERT_ENV: str(ca),
        CLIENT_ID_ENV: "x" * 65,
        BOX_IDS_ENV: "box01, Bad!, box02, box01",
        REMINDER_TTL_ENV: "abc",
        TIME_SYNC_INTERVAL_ENV: "-5",
        PLAYED_RECEIPT_ENV: "maybe",
        LOG_REDACT_ENV: "maybe",
        CLIENT_CERT_ENV: str(cert),  # 仅配其一 → 告警忽略
    })
    assert cfg is not None
    assert cfg.use_tls is True
    assert cfg.port == 8883  # TLS 默认端口
    assert cfg.client_id == DEFAULT_CLIENT_ID
    assert cfg.box_ids == ("box01", "box02")
    assert cfg.reminder_ttl_sec == 60.0
    assert cfg.time_sync_interval_sec == 21600.0
    assert cfg.played_receipt is True
    assert cfg.log_redact is True
    assert cfg.client_cert is None and cfg.client_key is None
    assert "配置值无效" in caplog.text
    assert "超出范围" in caplog.text
    assert "同时配置" in caplog.text


def test_env_overrides_and_mtls_pair(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    ca = tmp_path / "ca.pem"
    ca.write_text("ca", encoding="utf-8")
    cert = tmp_path / "client.pem"
    cert.write_text("cert", encoding="utf-8")
    key = tmp_path / "client.key"
    key.write_text("key", encoding="utf-8")
    cfg = load_medicine_config({
        ENABLE_ENV: "1",
        HOST_ENV: "10.0.0.5",
        PORT_ENV: "8884",
        TLS_ENV: "1",
        CA_CERT_ENV: str(ca),
        CLIENT_CERT_ENV: str(cert),
        CLIENT_KEY_ENV: str(key),
        USERNAME_ENV: "secret-user-xyz",
        PASSWORD_ENV: "secret-pass-xyz",
        CLIENT_ID_ENV: "custom-client",
        BOX_IDS_ENV: "box01",
        REMINDER_TTL_ENV: "0",
        TIME_SYNC_INTERVAL_ENV: "0",
        PLAYED_RECEIPT_ENV: "0",
        LOG_REDACT_ENV: "0",
        TTS_TEMPLATE_ENV: "请服用{name}（{dose}）",
    })
    assert cfg is not None
    assert cfg.host == "10.0.0.5"
    assert cfg.port == 8884
    assert cfg.use_tls is True
    assert cfg.ca_cert == str(ca)
    assert cfg.client_cert == str(cert) and cfg.client_key == str(key)
    assert cfg.username == "secret-user-xyz"
    assert cfg.password == "secret-pass-xyz"
    assert cfg.client_id == "custom-client"
    assert cfg.box_ids == ("box01",)
    assert cfg.reminder_ttl_sec == 0.0
    assert cfg.time_sync_interval_sec == 0.0
    assert cfg.played_receipt is False
    assert cfg.log_redact is False
    assert cfg.tts_template == "请服用{name}（{dose}）"
    assert "secret-pass-xyz" not in repr(cfg)


def test_mtls_pair_unreadable_fails(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    ca = tmp_path / "ca.pem"
    ca.write_text("ca", encoding="utf-8")
    env = {
        ENABLE_ENV: "1",
        HOST_ENV: "127.0.0.1",
        CA_CERT_ENV: str(ca),
        CLIENT_CERT_ENV: str(tmp_path / "missing-cert.pem"),
        CLIENT_KEY_ENV: str(tmp_path / "missing-key.pem"),
    }
    assert load_medicine_config(env) is None
    assert "不可读" in caplog.text


def test_mtls_ignored_when_tls_disabled(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    cert = tmp_path / "client.pem"
    cert.write_text("cert", encoding="utf-8")
    key = tmp_path / "client.key"
    key.write_text("key", encoding="utf-8")
    cfg = load_medicine_config(_enabled_env({
        CLIENT_CERT_ENV: str(cert),
        CLIENT_KEY_ENV: str(key),
    }))
    assert cfg is not None
    assert cfg.client_cert is None and cfg.client_key is None
    assert "TLS 未启用" in caplog.text


def test_missing_credentials_disables_with_clear_error(caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    # 只有密码、缺用户名
    assert load_medicine_config(_enabled_env({
        USERNAME_ENV: "", PASSWORD_ENV: "secret-pass-xyz"
    })) is None
    assert USERNAME_ENV in caplog.text
    assert "未启动" in caplog.text
    assert "secret-pass-xyz" not in caplog.text

    # 只有用户名、缺密码
    caplog.clear()
    assert load_medicine_config(_enabled_env({PASSWORD_ENV: ""})) is None
    assert PASSWORD_ENV in caplog.text

    # 密码为纯空白同样视为缺失
    caplog.clear()
    assert load_medicine_config(_enabled_env({PASSWORD_ENV: "   "})) is None
    assert PASSWORD_ENV in caplog.text

    # 两者均缺：启动函数不导入 paho、直接返回 None
    caplog.clear()
    calls: list[int] = []
    assert start_medicine_service(
        RemoteController(),
        {ENABLE_ENV: "1", HOST_ENV: "127.0.0.1", TLS_ENV: "0"},
        paho_loader=lambda: calls.append(1),
    ) is None
    assert USERNAME_ENV in caplog.text and PASSWORD_ENV in caplog.text
    assert calls == []


def test_box_ids_empty_warns_accept_any_and_all_invalid_fails(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    cfg = load_medicine_config(_enabled_env())
    assert cfg.box_ids == ()
    assert "白名单" in caplog.text

    caplog.clear()
    assert load_medicine_config(_enabled_env({BOX_IDS_ENV: "BAD!, B@D"})) is None
    assert "没有合法的 boxId" in caplog.text


def test_empty_tts_template_warns_and_falls_back_to_generic(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    cfg = load_medicine_config(_enabled_env({TTS_TEMPLATE_ENV: "   "}))
    assert cfg is not None
    assert cfg.tts_template == ""
    assert "通用播报话术" in caplog.text
    assert render_reminder_text(cfg.tts_template, "A", "1片") == GENERIC_REMINDER_TEXT


def test_module_import_does_not_import_paho():
    code = (
        "import sys\n"
        "import companion.medicine\n"
        "assert not any(m == 'paho' or m.startswith('paho.') for m in sys.modules), "
        "'paho imported eagerly'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# 2. 主题与载荷校验
# ---------------------------------------------------------------------------
def test_parse_topic_accepts_valid_channels():
    assert parse_topic("xiaoyao/medicine/box01/status") == ("box01", "status")
    assert parse_topic("xiaoyao/medicine/box-1_a/reminder/triggered") == (
        "box-1_a",
        "reminder/triggered",
    )
    assert parse_topic("xiaoyao/medicine/box01/plan/state") == (
        "box01",
        "plan/state",
    )
    for bad in (
        None,
        123,
        "xiaoyao/power/status",
        "xiaoyao/power/box01/status",
        "xiaoyao/medicine/Box01/status",
        "xiaoyao/medicine/-box/status",
        "xiaoyao/medicine/status",
        "xiaoyao/medicine/box01/unknown",
        "xiaoyao/medicine/box01/reminder/result",
        "xiaoyao/medicine/box01/time/sync",
        "xiaoyao/medicine/box01/reminder/play",
        "xiaoyao/medicine/box01/status/extra",
    ):
        assert parse_topic(bad) is None


@pytest.mark.parametrize("channel", list(CHANNEL_TYPES))
def test_validate_accepts_valid_payload_for_every_channel(channel):
    payload = valid_payload_for(channel)
    msg = validate(channel, payload)
    assert msg.channel == channel
    assert msg.msg_type == CHANNEL_TYPES[channel]
    assert msg.box_id == "box01"
    assert msg.topic_box_id == "box01"
    assert msg.msg_id == "msg-1"
    assert msg.payload is payload


def test_unknown_fields_are_ignored():
    payload = valid_payload_for("reminder/triggered")
    payload["futureField"] = {"nested": [1, 2, 3]}
    payload["anotherUnknown"] = "x" * 100
    msg = validate("reminder/triggered", payload)
    assert msg.payload["futureField"] == {"nested": [1, 2, 3]}


def test_type_mismatch_is_unknown_message_type():
    payload = valid_payload_for("status")
    payload["type"] = "future.type"
    with pytest.raises(UnknownMessageTypeError):
        validate("status", payload)

    payload2 = valid_payload_for("status")
    payload2["type"] = "heartbeat"
    with pytest.raises(UnknownMessageTypeError):
        validate("status", payload2)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("schemaVersion"),
        lambda p: p.__setitem__("schemaVersion", 2),
        lambda p: p.__setitem__("schemaVersion", 0),
        lambda p: p.__setitem__("schemaVersion", -1),
        lambda p: p.__setitem__("schemaVersion", "1"),
        lambda p: p.__setitem__("schemaVersion", True),
        lambda p: p.__setitem__("schemaVersion", 1.0),
        lambda p: p.pop("msgId"),
        lambda p: p.__setitem__("msgId", ""),
        lambda p: p.__setitem__("msgId", "bad id"),
        lambda p: p.__setitem__("msgId", "a" * 65),
        lambda p: p.__setitem__("msgId", 5),
        lambda p: p.pop("type"),
        lambda p: p.__setitem__("type", ""),
        lambda p: p.__setitem__("type", 5),
        lambda p: p.__setitem__("type", "x" * 65),
        lambda p: p.pop("boxId"),
        lambda p: p.__setitem__("boxId", "Box01"),
        lambda p: p.__setitem__("boxId", "-box"),
        lambda p: p.__setitem__("boxId", "a" * 33),
        lambda p: p.pop("ts"),
        lambda p: p.__setitem__("ts", "2027-01-02T08:00:00"),
        lambda p: p.__setitem__("ts", "2027-01-02T08:00:00+08:00"),
        lambda p: p.__setitem__("ts", "not-a-time"),
        lambda p: p.__setitem__("ts", 123),
        lambda p: p.__setitem__("medName", "x" * 41),
        lambda p: p.__setitem__("doseText", "x" * 41),
        lambda p: p.__setitem__("displayText", "x" * 201),
        lambda p: p.__setitem__("scheduleId", "s" * 33),
        lambda p: p.__setitem__("reminderId", "r" * 65),
        lambda p: p.__setitem__("eventId", "e" * 65),
        lambda p: p.__setitem__("slot", 0),
        lambda p: p.__setitem__("slot", 100),
        lambda p: p.__setitem__("slot", "1"),
        lambda p: p.__setitem__("slot", True),
        lambda p: p.__setitem__("batteryPercent", -1),
        lambda p: p.__setitem__("batteryPercent", 101),
        lambda p: p.__setitem__("batteryPercent", "50"),
        lambda p: p.__setitem__("durationSec", 0),
        lambda p: p.__setitem__("durationSec", 301),
        lambda p: p.__setitem__("planVersion", -1),
        lambda p: p.__setitem__("baseVersion", -1.5),
        lambda p: p.__setitem__("seq", -1),
        lambda p: p.__setitem__("scheduleCount", -1),
        lambda p: p.__setitem__("lateSec", -2),
        lambda p: p.__setitem__("uptimeSec", -1),
        lambda p: p.__setitem__("rssiDbm", "x"),
        lambda p: p.__setitem__("localAlert", "yes"),
        lambda p: p.__setitem__("capabilities", []),
        lambda p: p.__setitem__("detail", "x"),
        lambda p: p.__setitem__("cmdId", "bad id"),
        lambda p: p.__setitem__("validUntil", "2027-01-02T08:00:00+08:00"),
        lambda p: p.__setitem__("scheduledTs", "not-a-time"),
        lambda p: p.__setitem__("appliedTs", "not-a-time"),
    ],
)
def test_invalid_common_and_known_fields_rejected(mutate):
    payload = valid_payload_for("reminder/triggered")
    mutate(payload)
    with pytest.raises(MedicineValidationError):
        validate("reminder/triggered", payload)


def test_box_id_whitelist_enforced():
    payload = valid_payload_for("status")
    assert validate("status", payload, allowed_box_ids=("box01",))
    with pytest.raises(MedicineValidationError):
        validate("status", payload, allowed_box_ids=("box02",))
    # 白名单为空 = 接受任意合法 boxId
    assert validate("status", payload, allowed_box_ids=())
    # payload boxId 与主题不一致
    mismatch = valid_payload_for("status")
    mismatch["boxId"] = "box02"
    with pytest.raises(MedicineValidationError):
        validate("status", mismatch, topic_box_id="box01")


def test_channel_specific_required_fields():
    # status.state
    p = valid_payload_for("status")
    p.pop("state")
    with pytest.raises(MedicineValidationError):
        validate("status", p)
    p = valid_payload_for("status", state="weird-state")
    assert validate("status", p).payload["state"] == "weird-state"

    # event.event
    p = valid_payload_for("event")
    p.pop("event")
    with pytest.raises(MedicineValidationError):
        validate("event", p)
    for bad_event in ("Bad-Event", "1abc", "", "x" * 33, "a b"):
        p = valid_payload_for("event", event=bad_event)
        with pytest.raises(MedicineValidationError):
            validate("event", p)

    # reminder.triggered reminderId 必填非空
    p = valid_payload_for("reminder/triggered")
    p.pop("reminderId")
    with pytest.raises(MedicineValidationError):
        validate("reminder/triggered", p)
    for bad_id in ("", "   ", "r" * 65, "bad\nid"):
        p = valid_payload_for("reminder/triggered", reminderId=bad_id)
        with pytest.raises(MedicineValidationError):
            validate("reminder/triggered", p)

    # ack.cmdId / result
    for field in ("cmdId", "result"):
        p = valid_payload_for("ack")
        p.pop(field)
        with pytest.raises(MedicineValidationError):
            validate("ack", p)
    p = valid_payload_for("ack", result="")
    with pytest.raises(MedicineValidationError):
        validate("ack", p)


def test_build_payloads_schema_and_ids():
    moment = datetime(2027, 1, 2, 8, 0, 0, tzinfo=timezone.utc)
    result = build_result_payload(
        "box01", "rem-1", "skipped", "等待超时",
        reason="busy_timeout", now=moment, msg_id="cmp-res-1",
    )
    assert result["schemaVersion"] == 1
    assert result["msgId"] == "cmp-res-1"
    assert result["type"] == "reminder.result"
    assert result["boxId"] == "box01"
    assert result["ts"] == "2027-01-02T08:00:00Z"
    assert result["reminderId"] == "rem-1"
    assert result["result"] == "skipped"
    assert result["reason"] == "busy_timeout"

    sync = build_time_sync_payload(
        "box01", now=moment, msg_id="cmp-time-1", cmd_id="cmd-time-1"
    )
    assert sync["schemaVersion"] == 1
    assert sync["type"] == "time.sync"
    assert sync["boxId"] == "box01"
    assert sync["ts"] == "2027-01-02T08:00:00Z"
    assert sync["epochMs"] == int(moment.timestamp() * 1000)
    assert sync["cmdId"] == "cmd-time-1"
    assert parse_utc_timestamp(sync["validUntil"]) is not None
    assert ID_RE.fullmatch(sync["msgId"]) and ID_RE.fullmatch(sync["cmdId"])

    # 生成的 msgId/cmdId 满足协议正则
    auto_sync = build_time_sync_payload("box01", now=moment)
    assert ID_RE.fullmatch(auto_sync["msgId"])
    assert ID_RE.fullmatch(auto_sync["cmdId"])
    auto_result = build_result_payload("box01", "rem-1", "accepted", "已受理", now=moment)
    assert ID_RE.fullmatch(auto_result["msgId"])
    assert format_utc(moment) == "2027-01-02T08:00:00Z"


def test_parse_utc_timestamp_accepts_only_utc():
    assert parse_utc_timestamp("2027-01-02T08:00:00Z") is not None
    assert parse_utc_timestamp("2027-01-02T08:00:00+00:00") is not None
    assert parse_utc_timestamp("2027-01-02T08:00:00.123Z") is not None
    assert parse_utc_timestamp("2027-01-02T08:00:00") is None
    assert parse_utc_timestamp("2027-01-02T08:00:00+08:00") is None
    assert parse_utc_timestamp("") is None
    assert parse_utc_timestamp(None) is None
    assert parse_utc_timestamp("x" * 50) is None


# ---------------------------------------------------------------------------
# 3. 服务级入站校验 / 日志脱敏 / retained / 未知类型
# ---------------------------------------------------------------------------
def test_service_rejects_malformed_payloads_without_logging_raw(
    services, caplog
):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)
    secret = "秘密药物阿司匹林XYZ"

    raw_cases = [
        b"\xff\xfe\x00",
        b"not-json " + secret.encode("utf-8"),
        json.dumps([1, 2, 3]).encode("utf-8"),
        json.dumps({"schemaVersion": 1}, ensure_ascii=False).encode("utf-8"),
        b'{"pad":"' + b"x" * (MAX_PAYLOAD_BYTES + 10) + b'"}',
    ]
    for raw in raw_cases:
        client.deliver(channel_topic("event"), raw)
    # boxId 与主题不一致：外层无效，直接丢弃且不回任何回执
    mismatch = valid_payload_for("status", boxId="box02")
    client.deliver(channel_topic("status", "box01"), mismatch)

    assert service.stats["dropped_invalid"] == len(raw_cases) + 1
    assert controller.poll_command() is None
    assert client.payloads() == []
    assert secret not in caplog.text
    assert "x" * 100 not in caplog.text
    assert "载荷超过 4096 字节" in caplog.text
    assert "JSON 解析失败" in caplog.text
    assert "UTF-8 解码失败" in caplog.text
    assert "boxId 与主题不一致" in caplog.text

    # 外层身份有效（合法 boxId + reminderId），业务字段 medName 超长：
    # 回 rejected，且日志/回执不含药名原文
    caplog.clear()
    bad_trigger = valid_payload_for(
        "reminder/triggered", medName=secret * 4, doseText="1片"
    )
    client.deliver(channel_topic("reminder/triggered"), bad_trigger)
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "rejected"
    assert results[0]["message"] == medicine.MSG_REJECTED
    assert results[0]["reminderId"] == bad_trigger["reminderId"]
    assert secret not in caplog.text
    assert "medName 字段非法" in caplog.text
    assert controller.poll_command() is None
    assert service.stats["rejected"] == 1


def test_outer_invalid_trigger_dropped_without_any_receipt(services, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)

    # reminderId 缺失 / 空白 / 超长 / 类型错 → 外层无效，丢弃且不回执
    for field_value in (None, "", "   ", "r" * 65, 123, "bad\nid"):
        payload = valid_payload_for("reminder/triggered")
        if field_value is None:
            payload.pop("reminderId")
        else:
            payload["reminderId"] = field_value
        payload["msgId"] = f"outer-{uuid.uuid4().hex[:8]}"
        client.deliver(channel_topic("reminder/triggered"), payload)
    assert client.result_payloads() == []

    # boxId 不在白名单 / 与主题不一致 / 格式非法 → 丢弃且不回执
    client2 = FakeClient()
    controller2 = RemoteController(speaker_ready=lambda: True)
    service2, controller2, client2, _, _ = make_service(
        services, controller=controller2, client=client2, box_ids=("box01",)
    )
    client2.deliver(
        channel_topic("reminder/triggered", "box02"),
        valid_payload_for(
            "reminder/triggered", boxId="box02", msgId="wl-1"
        ),
    )
    client2.deliver(
        channel_topic("reminder/triggered", "box01"),
        valid_payload_for(
            "reminder/triggered", boxId="box02", msgId="wl-2"
        ),
    )
    bad_box = valid_payload_for(
        "reminder/triggered", boxId="box01", msgId="wl-3"
    )
    bad_box["boxId"] = "Box01"
    client2.deliver(channel_topic("reminder/triggered", "box01"), bad_box)
    assert client2.result_payloads() == []
    assert controller2.poll_command() is None
    assert service2.stats["rejected"] == 0
    assert service2.stats["dropped_invalid"] >= 3

    # JSON 非法 / 超长 / schemaVersion 不支持 / ts 非法 → 丢弃不回执
    client.deliver(channel_topic("reminder/triggered"), b"{broken")
    oversized = valid_payload_for("reminder/triggered")
    oversized["pad"] = "x" * (MAX_PAYLOAD_BYTES + 1)
    client.deliver(channel_topic("reminder/triggered"), oversized)
    for mutate in (
        lambda p: p.__setitem__("schemaVersion", 2),
        lambda p: p.__setitem__("ts", "2027-01-02T08:00:00+08:00"),
        lambda p: p.pop("reminderId"),
    ):
        p = valid_payload_for("reminder/triggered")
        p["msgId"] = f"bad-{uuid.uuid4().hex[:8]}"
        mutate(p)
        client.deliver(channel_topic("reminder/triggered"), p)
    assert client.result_payloads() == []
    assert controller.poll_command() is None


def test_trigger_business_field_failure_replies_rejected(services, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)
    secret = "秘密药名不应入日志"
    cases = [
        {"medName": secret * 5},  # 超 40 字符
        {"doseText": "x" * 41},
        {"displayText": "x" * 201},
        {"scheduleId": "s" * 33},
        {"slot": 100},
        {"slot": 0},
        {"slot": "1"},
        {"scheduledTs": "not-a-time"},
        {"lateSec": -1},
        {"localAlert": "yes"},
        {"doseText": 123},
    ]
    for index, fields in enumerate(cases):
        payload = valid_payload_for(
            "reminder/triggered", msgId=f"biz-{index}", **fields
        )
        client.deliver(channel_topic("reminder/triggered"), payload)

    results = client.result_payloads()
    assert len(results) == len(cases)
    assert all(r["result"] == "rejected" for r in results)
    assert all(r["message"] == medicine.MSG_REJECTED for r in results)
    assert all("reminderId" in r for r in results)
    for result in results:
        assert secret not in json.dumps(result, ensure_ascii=False)
    assert secret not in caplog.text
    assert "拒绝药盒提醒" in caplog.text
    assert service.stats["rejected"] == len(cases)
    assert controller.poll_command() is None


def test_service_whitelist_filters_messages(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, _, _ = make_service(
        services, box_ids=("box01",)
    )
    client.deliver(
        channel_topic("heartbeat", "box02"),
        make_payload("heartbeat", box_id="box02", msg_id="hb-2"),
    )
    assert service.stats["dropped_invalid"] == 1
    assert "白名单" in caplog.text

    client.deliver(
        channel_topic("heartbeat", "box01"),
        make_payload("heartbeat", box_id="box01", msg_id="hb-1"),
    )
    assert service.stats["dropped_invalid"] == 1


def test_service_unknown_topic_and_unknown_type(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)

    client.deliver("xiaoyao/power/status", b"{}")
    client.deliver("xiaoyao/medicine/box01/reminder/result", b"{}")
    client.deliver("bad-topic", b"{}")
    assert service.stats["unknown_topic"] == 3

    payload = valid_payload_for("status")
    payload["type"] = "future.unknown"
    client.deliver(channel_topic("status"), payload)
    payload2 = valid_payload_for("event")
    payload2["type"] = "status"
    client.deliver(channel_topic("event"), payload2)
    assert service.stats["unknown_types"] == 2
    assert service.stats["dropped_invalid"] == 0

    # 未知 event 忽略并计数（合法格式）
    event = valid_payload_for("event", event="future_event")
    client.deliver(channel_topic("event"), event)
    assert service.stats["unknown_events"] == 1
    assert service.stats["dropped_invalid"] == 0
    assert "忽略未知药盒事件" in caplog.text
    assert controller.poll_command() is None


def test_service_retained_policy(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)

    # status / plan/state 允许 retained
    client.deliver(
        channel_topic("status"),
        valid_payload_for("status", msgId="st-1"),
        retain=True,
    )
    assert service.stats["dropped_invalid"] == 0
    client.deliver(
        channel_topic("plan/state"),
        valid_payload_for("plan/state", msgId="ps-1"),
        retain=True,
    )
    assert service.stats["plan_state_ignored"] == 1
    assert "保留未启用" in caplog.text

    # 非 retained 主题收到 retained 消息一律丢弃
    cases = [
        ("heartbeat", valid_payload_for("heartbeat", msgId="hb-r")),
        ("event", valid_payload_for("event", msgId="ev-r")),
        (
            "reminder/triggered",
            valid_payload_for("reminder/triggered", msgId="tr-r"),
        ),
        ("ack", valid_payload_for("ack", msgId="ack-r")),
    ]
    for channel, payload in cases:
        client.deliver(channel_topic(channel), payload, retain=True)
    assert service.stats["dropped_invalid"] == 4
    assert controller.poll_command() is None
    assert client.result_payloads() == []
    assert "非 retained 主题收到 retained 消息" in caplog.text


def test_service_status_events_ack_and_heartbeat_logs(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, clock, _ = make_service(services)

    client.deliver(
        channel_topic("status"),
        valid_payload_for(
            "status", msgId="st-online", state="online",
            batteryPercent=86, planVersion=3,
        ),
    )
    client.deliver(
        channel_topic("status"),
        valid_payload_for(
            "status", msgId="st-offline", state="offline", reason="lwt"
        ),
    )
    client.deliver(
        channel_topic("status"),
        valid_payload_for("status", msgId="st-unknown", state="weird"),
    )
    client.deliver(
        channel_topic("status"),
        valid_payload_for("status", msgId="st-proto", protocolVersion="2"),
    )
    assert "state=online" in caplog.text
    assert "state=offline" in caplog.text
    assert "reason=lwt" in caplog.text
    assert "state=未知" in caplog.text
    assert "协议版本不匹配" in caplog.text

    caplog.clear()
    client.deliver(
        channel_topic("event"),
        valid_payload_for("event", msgId="ev-1", event="pill_taken", slot=1),
    )
    assert "event=pill_taken" in caplog.text
    assert "slot=1" in caplog.text

    caplog.clear()
    client.deliver(
        channel_topic("ack"),
        valid_payload_for("ack", msgId="ack-1", cmdId="cmd-1", result="ok"),
    )
    assert "收到药盒 ack" in caplog.text
    assert "cmdId=cmd-1" in caplog.text
    assert "result=ok" in caplog.text
    # 重复 cmdId（不同 msgId）的 ack 忽略
    client.deliver(
        channel_topic("ack"),
        valid_payload_for("ack", msgId="ack-2", cmdId="cmd-1", result="ok"),
    )
    assert caplog.text.count("收到药盒 ack") == 1
    assert service.stats["duplicates"] >= 1

    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    client.deliver(
        channel_topic("heartbeat"),
        valid_payload_for("heartbeat", msgId="hb-1", batteryPercent=55),
    )
    assert "收到药盒心跳" in caplog.text
    assert "batteryPercent=55" in caplog.text


def test_heartbeat_timeout_warns_once_and_resets(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    service, controller, client, clock, _ = make_service(services)
    client.deliver(
        channel_topic("status"),
        valid_payload_for("status", msgId="st-1", state="online"),
    )
    clock.advance(medicine.HEARTBEAT_TIMEOUT_SEC + 1)
    service._tick()
    assert caplog.text.count("药盒心跳超时") == 1
    # 再次 tick 不重复告警，且不自动判离线（以 LWT/status 为准）
    service._tick()
    assert caplog.text.count("药盒心跳超时") == 1
    # 收到心跳后重置
    clock.advance(1)
    client.deliver(
        channel_topic("heartbeat"),
        valid_payload_for("heartbeat", msgId="hb-1"),
    )
    caplog.clear()
    clock.advance(medicine.HEARTBEAT_TIMEOUT_SEC + 1)
    service._tick()
    assert caplog.text.count("药盒心跳超时") == 1


def test_publish_error_does_not_crash(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    _service, controller, client, _, _ = make_service(services)
    client.publish_error = RuntimeError("publish boom")
    deliver_trigger(client, "rem-pub-err")
    # 不抛异常，controller 仍完成入队
    assert controller.poll_command()["command"] == COMMAND_PLAY_REMINDER
    assert "发布失败" in caplog.text


@pytest.mark.parametrize("rc", [4, SimpleNamespace(value=5)])
def test_nonzero_publish_rc_is_failure_and_not_counted(services, rc, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    client = FakeClient()
    client.publish_rc = rc
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services,
        controller=controller,
        client=client,
        box_ids=("box01",),
    )
    # 连接后 time/sync 发布返回非 0 rc：不算发布成功
    assert service.stats["time_sync_published"] == 0
    assert "发布未成功" in caplog.text

    caplog.clear()
    deliver_trigger(client, "rem-rc")
    assert service.stats["results_published"] == 0
    assert "发布未成功" in caplog.text
    # 设备侧仍正常入队播报（rc 只影响发布成功计数/回执可靠性判断）
    assert controller.poll_command()["params"]["reminderId"] == "rem-rc"


def test_publish_rc_success_object_counts_published(services):
    client = FakeClient()
    client.publish_rc = SimpleNamespace(value=0)
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services,
        controller=controller,
        client=client,
        box_ids=("box01",),
    )
    assert service.stats["time_sync_published"] == 1
    deliver_trigger(client, "rem-rc-ok")
    assert service.stats["results_published"] == 1


# ---------------------------------------------------------------------------
# 4. 幂等去重
# ---------------------------------------------------------------------------
def test_dedupe_cache_lru_eviction_and_window():
    clock = FakeClock()
    cache = DedupeCache(max_size=3, window_sec=10, clock=clock)
    assert cache.contains_or_add("a") is False
    assert cache.contains_or_add("b") is False
    assert cache.contains_or_add("c") is False
    assert cache.contains_or_add("a") is True  # 重复并刷新 LRU 位置
    assert cache.contains_or_add("d") is False  # 淘汰最久未用 b
    assert len(cache) == 3
    assert cache.contains_or_add("b") is False  # b 已被淘汰 → 视为新 key
    clock.advance(10.5)
    assert len(cache) == 0
    assert cache.contains_or_add("b") is False  # 窗口过期 → 视为新 key


def test_dedupe_cache_capacity_64():
    clock = FakeClock()
    cache = DedupeCache(clock=clock)
    for i in range(64):
        assert cache.contains_or_add(f"k{i}") is False
    assert len(cache) == 64
    assert cache.contains_or_add("k0") is True  # 重复并刷新 LRU
    assert cache.contains_or_add("k64") is False  # 淘汰最旧的 k1
    assert len(cache) == 64
    assert cache.contains_or_add("k1") is False  # 被淘汰后可重新加入（淘汰 k2）
    assert cache.contains_or_add("k3") is True  # k3 仍在表内
    assert cache.contains_or_add("k64") is True
    assert cache.contains_or_add("k2") is False  # k2 已被淘汰，重新加入（淘汰 k4）


def test_duplicate_msg_id_does_not_rebroadcast(services):
    service, controller, client, _, _ = make_service(services)
    payload = deliver_trigger(client, "rem-1", msg_id="same-msg")
    assert [r["result"] for r in client.result_payloads()] == ["accepted"]
    item = controller.poll_command()
    assert item["params"]["reminderId"] == "rem-1"

    client.deliver(channel_topic("reminder/triggered"), payload)
    assert [r["result"] for r in client.result_payloads()] == [
        "accepted",
        "duplicate",
    ]
    assert controller.poll_command() is None
    assert service.stats["duplicates"] == 1
    assert service.stats["duplicate_results"] == 1
    duplicate = client.result_payloads()[1]
    assert duplicate["result"] == "duplicate"
    assert duplicate["message"] == medicine.MSG_DUPLICATE


def test_duplicate_reminder_id_with_new_msg_id_replies_duplicate(services):
    service, controller, client, _, _ = make_service(services)
    deliver_trigger(client, "rem-dup", msg_id="m-1")
    assert controller.poll_command()["params"]["reminderId"] == "rem-dup"
    deliver_trigger(client, "rem-dup", msg_id="m-2")
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted", "duplicate"]
    assert results[1]["reminderId"] == "rem-dup"
    assert controller.poll_command() is None
    assert service.stats["accepted"] == 1


def test_reminder_dedupe_window_expiry_allows_new_trigger(services):
    _service, controller, client, clock, _ = make_service(services)
    deliver_trigger(client, "rem-win", msg_id="m-1")
    controller.poll_command()
    clock.advance(medicine.DEDUPE_WINDOW_SEC + 1)
    deliver_trigger(client, "rem-win", msg_id="m-2")
    assert [r["result"] for r in client.result_payloads()] == [
        "accepted",
        "accepted",
    ]
    assert controller.poll_command() is not None


def test_duplicate_event_msg_id_processed_once(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)
    payload = valid_payload_for("event", msgId="ev-same")
    client.deliver(channel_topic("event"), payload)
    client.deliver(channel_topic("event"), payload)
    assert caplog.text.count("收到药盒事件") == 1
    assert service.stats["duplicates"] == 1


def test_msg_id_dedupe_isolated_per_box_for_events(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)
    p1 = valid_payload_for("event", boxId="box01", msgId="same-evt")
    p2 = valid_payload_for("event", boxId="box02", msgId="same-evt")
    # 两个药盒使用相同 msgId：互不误判为重复
    client.deliver(channel_topic("event", "box01"), p1)
    client.deliver(channel_topic("event", "box02"), p2)
    assert caplog.text.count("收到药盒事件") == 2
    assert service.stats["duplicates"] == 0
    # 同盒重投仍去重
    client.deliver(channel_topic("event", "box01"), p1)
    assert caplog.text.count("收到药盒事件") == 2
    assert service.stats["duplicates"] == 1


def test_same_msg_id_across_boxes_not_deduplicated_for_reminders(services):
    service, controller, client, _, _ = make_service(services)
    payload1 = deliver_trigger(
        client, "same-rem", box_id="box01", msg_id="shared-msg"
    )
    item1 = controller.poll_command()
    payload2 = deliver_trigger(
        client, "same-rem", box_id="box02", msg_id="shared-msg"
    )
    item2 = controller.poll_command()
    results = client.result_payloads()
    assert [(r["boxId"], r["result"]) for r in results] == [
        ("box01", "accepted"),
        ("box02", "accepted"),
    ]
    assert service.stats["duplicates"] == 0
    assert item1["params"]["reminderId"] == "same-rem"
    assert item2["params"]["reminderId"] == "same-rem"

    # 同盒重投（同 msgId）正常回 duplicate
    client.deliver(channel_topic("reminder/triggered", "box01"), payload1)
    dup1 = client.result_payloads()[-1]
    assert (dup1["boxId"], dup1["result"]) == ("box01", "duplicate")
    client.deliver(channel_topic("reminder/triggered", "box02"), payload2)
    dup2 = client.result_payloads()[-1]
    assert (dup2["boxId"], dup2["result"]) == ("box02", "duplicate")
    assert service.stats["duplicates"] == 2


# ---------------------------------------------------------------------------
# 5. 提醒 → 播报链路
# ---------------------------------------------------------------------------
def test_reminder_idle_accepted_then_played(services):
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True
    )
    service, controller, client, _, wall = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "rem-1")

    results = client.result_payloads()
    assert len(results) == 1
    result = results[0]
    assert result["result"] == "accepted"
    assert result["message"] == medicine.MSG_ACCEPTED
    assert result["type"] == "reminder.result"
    assert result["schemaVersion"] == 1
    assert result["boxId"] == "box01"
    assert result["ts"] == "2027-01-02T08:00:00Z"
    assert result["reminderId"] == "rem-1"
    assert ID_RE.fullmatch(result["msgId"])
    assert "阿司匹林" not in result["message"]
    assert "1片" not in result["message"]
    published = client.published_messages()
    assert all(m["qos"] == 1 and m["retain"] is False for m in published)

    item = controller.poll_command()
    assert item["command"] == COMMAND_PLAY_REMINDER
    assert item["params"] == {
        "text": "该吃药了：阿司匹林，1片",
        "reminderId": "rem-1",
    }
    assert isinstance(item["_announcementToken"], str)
    assert item["_announcementToken"]
    assert controller.mode == "idle"
    assert service.stats["accepted"] == 1

    speaker = RecordingSpeaker()
    main._play_remote_announcement(item, speaker, controller)
    assert speaker.spoken == ["该吃药了：阿司匹林，1片"]
    assert controller.mode == "idle"
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted", "played"]
    assert results[1]["message"] == medicine.MSG_PLAYED
    assert "阿司匹林" not in json.dumps(results, ensure_ascii=False)
    assert service.stats["played"] == 1


def test_played_receipt_disabled_only_sends_accepted(services):
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services, controller=controller, played_receipt=False
    )
    deliver_trigger(client, "rem-no-played")
    item = controller.poll_command()
    speaker = RecordingSpeaker()
    main._play_remote_announcement(item, speaker, controller)
    assert speaker.spoken == ["该吃药了：阿司匹林，1片"]
    assert [r["result"] for r in client.result_payloads()] == ["accepted"]
    assert service.stats["played"] == 0


def test_playback_failure_sends_failed_never_played(services):
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "rem-fail")
    item = controller.poll_command()
    speaker = RecordingSpeaker(result=False)
    main._play_remote_announcement(item, speaker, controller)
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted", "failed"]
    assert results[1]["message"] == medicine.MSG_PLAYBACK_FAILED == "播报失败"
    assert "played" not in [r["result"] for r in results]
    assert "reason" not in results[1]
    assert controller.mode == "idle"
    # L1：播报失败单独计入 failed，不混入 skipped
    assert service.stats["failed"] == 1
    assert service.stats["skipped"] == 0
    assert service.stats["played"] == 0


def test_playback_exception_sends_failed_not_played(services):
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "rem-exc")
    item = controller.poll_command()

    class ExplodingSpeaker(RecordingSpeaker):
        def speak(self, text, stop_event=None):
            raise RuntimeError("speaker boom")

    with pytest.raises(RuntimeError, match="speaker boom"):
        main._play_remote_announcement(item, ExplodingSpeaker(), controller)
    # finally 恢复状态并回调失败；不因异常发 played
    assert controller.mode == "idle"
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted", "failed"]
    assert "played" not in [r["result"] for r in results]
    assert service.stats["failed"] == 1
    assert service.stats["skipped"] == 0
    assert service.stats["played"] == 0


def test_two_boxes_same_reminder_id_receipts_attributed_per_box(services):
    """M2：两盒同 reminderId 并发在途时，按提交 token 精确回执，不串盒。"""
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "shared-rem", box_id="box01", msg_id="m-b1")
    item1 = controller.poll_command()
    # 主循环已取出 item1 但尚未进入 reminder 模式的并发窗口：
    # box02 使用相同 reminderId 仍可被受理，pending 记录不得互相覆盖
    deliver_trigger(client, "shared-rem", box_id="box02", msg_id="m-b2")
    item2 = controller.poll_command()
    assert item1["params"]["reminderId"] == "shared-rem"
    assert item2["params"]["reminderId"] == "shared-rem"
    assert item1["_announcementToken"] != item2["_announcementToken"]
    assert len(service._pending_accepted) == 2
    assert [(r["boxId"], r["result"]) for r in client.result_payloads()] == [
        ("box01", "accepted"),
        ("box02", "accepted"),
    ]

    main._play_remote_announcement(item1, RecordingSpeaker(), controller)
    results = client.result_payloads()
    assert results[-1]["boxId"] == "box01"
    assert results[-1]["reminderId"] == "shared-rem"
    assert results[-1]["result"] == "played"
    assert client.published_messages()[-1]["topic"] == topic_for(
        "box01", "reminder/result"
    )
    assert len(service._pending_accepted) == 1

    main._play_remote_announcement(item2, RecordingSpeaker(), controller)
    results = client.result_payloads()
    assert [(r["boxId"], r["reminderId"], r["result"]) for r in results] == [
        ("box01", "shared-rem", "accepted"),
        ("box02", "shared-rem", "accepted"),
        ("box01", "shared-rem", "played"),
        ("box02", "shared-rem", "played"),
    ]
    assert client.published_messages()[-1]["topic"] == topic_for(
        "box02", "reminder/result"
    )
    assert service._pending_accepted == {}
    assert service.stats["played"] == 2
    assert service.stats["failed"] == 0
    assert controller.mode == "idle"


def test_announcement_without_token_does_not_match_medicine_pending(services):
    """HTTP play_reminder 等无 token 完成回调不会误消耗药盒待回执记录。"""
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "shared-rem", box_id="box01", msg_id="m-b1")
    item = controller.poll_command()
    assert len(service._pending_accepted) == 1
    # 模拟 HTTP 播报同 reminderId 但无 token
    main._play_remote_announcement(
        {
            "command": COMMAND_PLAY_REMINDER,
            "params": {"text": "该吃药了", "reminderId": "shared-rem"},
        },
        RecordingSpeaker(),
        controller,
    )
    assert len(service._pending_accepted) == 1
    assert [r["result"] for r in client.result_payloads()] == ["accepted"]
    # 药盒提交携带 token 的正常完成仍能精确回执
    main._play_remote_announcement(item, RecordingSpeaker(), controller)
    results = client.result_payloads()
    assert [(r["boxId"], r["result"]) for r in results] == [
        ("box01", "accepted"),
        ("box01", "played"),
    ]


def test_playback_cancelled_during_shutdown_sends_skipped_shutting_down(
    services,
):
    controller = RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    service, controller, client, _, _ = make_service(
        services, controller=controller, played_receipt=True
    )
    deliver_trigger(client, "rem-cancel")
    item = controller.poll_command()

    def speak_then_shutdown(text, stop_event):
        controller.dispatch_command(COMMAND_SHUTDOWN, {})
        if stop_event is not None:
            stop_event.set()
        return False

    class CancelSpeaker(RecordingSpeaker):
        def speak(self, text, stop_event=None):
            self.spoken.append(text)
            return speak_then_shutdown(text, stop_event)

    speaker = CancelSpeaker()
    main._play_remote_announcement(item, speaker, controller)
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted", "skipped"]
    # 关机监听器已先发出 skipped(shutting_down)，最终回调不重复回执
    assert results[1]["reason"] == "shutting_down"
    assert len(client.result_payloads()) == 2


@pytest.mark.parametrize("mode", ["chatting", "reminder"])
def test_busy_retries_until_idle_then_accepted(services, mode):
    controller = RemoteController(speaker_ready=lambda: True)
    controller.begin_activity(mode)
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    deliver_trigger(client, "rem-busy")
    assert client.result_payloads() == []
    assert len(service._pending_retries) == 1

    clock.advance(0.5)
    service._process_pending_retries()
    assert client.result_payloads() == []
    assert len(service._pending_retries) == 1

    controller.end_activity("idle")
    clock.advance(0.5)
    service._process_pending_retries()
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted"]
    assert len(service._pending_retries) == 0
    assert controller.poll_command()["params"]["reminderId"] == "rem-busy"


def test_queue_full_busy_retries_until_queue_drains(services):
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    assert controller.dispatch_command(COMMAND_TEST_ANNOUNCEMENT, {}) == "已开始"
    deliver_trigger(client, "rem-queue-full")
    assert client.result_payloads() == []
    assert len(service._pending_retries) == 1

    first = controller.poll_command()
    assert first["command"] == COMMAND_TEST_ANNOUNCEMENT
    clock.advance(0.5)
    service._process_pending_retries()
    assert [r["result"] for r in client.result_payloads()] == ["accepted"]
    assert controller.poll_command()["params"]["reminderId"] == "rem-queue-full"


def test_busy_timeout_sends_skipped_busy_timeout_once(services):
    controller = RemoteController(speaker_ready=lambda: True)
    controller.begin_activity("chatting")
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    deliver_trigger(client, "rem-timeout")
    clock.advance(60.1)
    service._process_pending_retries()
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "busy_timeout"
    assert results[0]["message"] == medicine.MSG_BUSY_TIMEOUT
    assert service._pending_retries == []
    assert service.stats["skipped"] == 1

    # 再次处理不会重复回执
    clock.advance(5)
    service._process_pending_retries()
    assert len(client.result_payloads()) == 1
    assert controller.poll_command() is None


def test_ttl_zero_does_not_retry(services):
    controller = RemoteController(speaker_ready=lambda: True)
    controller.begin_activity("chatting")
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=0.0
    )
    deliver_trigger(client, "rem-ttl0")
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "busy_timeout"
    assert service._pending_retries == []
    assert controller.poll_command() is None


@pytest.mark.parametrize("speaker_ready", [True, False])
def test_listening_mode_skips_immediately_without_retry(
    services, speaker_ready
):
    controller = RemoteController(
        initial_mode="listening", speaker_ready=lambda: speaker_ready
    )
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    deliver_trigger(client, "rem-mic")
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "listening_mode"
    assert results[0]["message"] == medicine.MSG_LISTENING_MODE
    assert service._pending_retries == []
    assert controller.mode == "listening"
    assert controller.poll_command() is None
    # 后续 tick / 重试不会改变矩阵再播报
    clock.advance(1)
    service._process_pending_retries()
    assert len(client.result_payloads()) == 1
    assert controller.mode == "listening"


@pytest.mark.parametrize("speaker_ready", [False])
def test_no_speaker_skips_immediately(services, speaker_ready):
    controller = RemoteController(
        speaker_ready=lambda: speaker_ready, microphone_ready=lambda: True
    )
    service, controller, client, _, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    deliver_trigger(client, "rem-nospeaker")
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "no_speaker"
    assert results[0]["message"] == medicine.MSG_NO_SPEAKER
    assert service._pending_retries == []
    assert controller.poll_command() is None


def test_priority_shutting_down_over_listening_no_speaker_busy(services):
    # shutting_down 优先于 listening_mode / no_speaker
    controller = RemoteController(
        initial_mode="listening",
        speaker_ready=lambda: False,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    service, controller, client, _, _ = make_service(
        services, controller=controller
    )
    assert controller.dispatch_command(COMMAND_SHUTDOWN, {})
    deliver_trigger(client, "rem-p1")
    results = client.result_payloads()
    assert [(r["result"], r.get("reason")) for r in results] == [
        ("skipped", "shutting_down")
    ]
    assert service._pending_retries == []


def test_priority_listening_over_no_speaker(services):
    controller = RemoteController(
        initial_mode="listening", speaker_ready=lambda: False
    )
    service, controller, client, _, _ = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "rem-p2")
    results = client.result_payloads()
    assert [(r["result"], r.get("reason")) for r in results] == [
        ("skipped", "listening_mode")
    ]
    assert service._pending_retries == []


def test_priority_no_speaker_over_busy_retry(services):
    available = {"speaker": True}
    controller = RemoteController(
        speaker_ready=lambda: available["speaker"]
    )
    controller.begin_activity("chatting")
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    # speaker 可用且 chatting → 进入忙碌有限重试
    deliver_trigger(client, "rem-p3", msg_id="p3-1")
    assert client.result_payloads() == []
    assert len(service._pending_retries) == 1

    # 重试期间 speaker 不可用 → no_speaker 优先于忙碌重试，立即回执
    available["speaker"] = False
    clock.advance(0.5)
    service._process_pending_retries()
    results = client.result_payloads()
    assert [(r["result"], r.get("reason")) for r in results] == [
        ("skipped", "no_speaker")
    ]
    assert service._pending_retries == []

    # 收到新提醒时 chatting + speaker 不可用 → 立即 no_speaker，不进重试
    deliver_trigger(client, "rem-p4", msg_id="p4-1")
    results = client.result_payloads()
    assert len(results) == 2
    assert results[1]["result"] == "skipped"
    assert results[1]["reason"] == "no_speaker"
    assert service._pending_retries == []


def test_tsSource_parsed_and_logged_with_time_sync_flow(services, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    service, controller, client, _, _ = make_service(
        services, box_ids=("box01",)
    )
    syncs = client.time_sync_payloads()
    assert len(syncs) == 1
    cmd_id = syncs[0]["cmdId"]

    # 校时流程：收到 time/sync → 药盒 ack → 随后 status 更新 tsSource
    client.deliver(
        channel_topic("ack"),
        valid_payload_for("ack", msgId="ack-ts", cmdId=cmd_id, result="ok"),
    )
    client.deliver(
        channel_topic("status"),
        valid_payload_for(
            "status", msgId="st-ts", tsSource="synced"
        ),
    )
    assert f"cmdId={cmd_id}" in caplog.text
    assert "tsSource=synced" in caplog.text

    # heartbeat 支持可选 tsSource 解析/日志
    client.deliver(
        channel_topic("heartbeat"),
        valid_payload_for(
            "heartbeat", msgId="hb-ts", tsSource="unsynced"
        ),
    )
    assert "tsSource=unsynced" in caplog.text


def test_shutting_down_window_skips_immediately(services):
    controller = RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    assert (
        controller.dispatch_command(COMMAND_SHUTDOWN, {})
        == remote.SHUTDOWN_ACCEPTED_MESSAGE
    )
    assert controller.shutting_down is True
    deliver_trigger(client, "rem-shutdown")
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "shutting_down"
    assert results[0]["message"] == medicine.MSG_SHUTTING_DOWN
    assert service._pending_retries == []
    assert controller.poll_command() is None
    clock.advance(1)
    service._process_pending_retries()
    assert len(client.result_payloads()) == 1


def test_shutdown_drains_pending_retries_and_accepted(services):
    controller = RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    # 1) chatting → 进入重试队列
    controller.begin_activity("chatting")
    deliver_trigger(client, "rem-retry", msg_id="m-retry")
    assert len(service._pending_retries) == 1
    # 2) 结束对话回 idle，另一条提醒已受理待播
    controller.end_activity("idle")
    deliver_trigger(client, "rem-accepted", msg_id="m-accepted")
    assert controller.poll_command()["params"]["reminderId"] == "rem-accepted"
    results_before = client.result_payloads()
    assert [r["result"] for r in results_before] == ["accepted"]

    accepted_msg = controller.dispatch_command(COMMAND_SHUTDOWN, {})
    assert accepted_msg == remote.SHUTDOWN_ACCEPTED_MESSAGE
    results = client.result_payloads()[1:]
    assert [(r["reminderId"], r["result"], r.get("reason")) for r in results] == [
        ("rem-retry", "skipped", "shutting_down"),
        ("rem-accepted", "skipped", "shutting_down"),
    ]
    assert service._pending_retries == []
    assert service._pending_accepted == {}
    # 关机后播报完成回调不再重复回执
    controller.note_announcement_finished("rem-accepted", False)
    assert len(client.result_payloads()) == 3

    # 不阻塞既有 shutdown 延迟调度
    assert controller.poll_command() is None


def test_shutdown_listener_exception_does_not_break_shutdown(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    controller = RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )

    def bad_listener():
        raise RuntimeError("listener boom")

    controller.add_shutdown_listener(bad_listener)
    assert (
        controller.dispatch_command(COMMAND_SHUTDOWN, {})
        == remote.SHUTDOWN_ACCEPTED_MESSAGE
    )
    assert controller.shutting_down is True
    assert "关机开始回调监听器异常" in caplog.text


def test_reminder_timeout_while_pending_retry_then_shutdown_tick(services):
    controller = RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    service, controller, client, clock, _ = make_service(
        services, controller=controller, reminder_ttl_sec=60.0
    )
    controller.begin_activity("chatting")
    deliver_trigger(client, "rem-x")
    assert len(service._pending_retries) == 1
    # 直接置关机中标记（模拟关机监听器已被外部清理的窗口）后 tick 兜底清理
    with controller._lock:
        controller._shutting_down = True
    clock.advance(1)
    service._tick()
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "skipped"
    assert results[0]["reason"] == "shutting_down"
    assert service._pending_retries == []


def test_worker_thread_processes_retries_automatically(services):
    controller = RemoteController(speaker_ready=lambda: True)
    controller.begin_activity("chatting")
    _service, controller, client, _clock, _ = make_service(
        services,
        controller=controller,
        reminder_ttl_sec=5.0,
        worker_interval=0.02,
    )
    deliver_trigger(client, "rem-worker")
    assert client.result_payloads() == []
    controller.end_activity("idle")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not client.result_payloads():
        time.sleep(0.02)
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["accepted"]


def test_reminder_template_branches(caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    assert render_reminder_text(
        DEFAULT_TTS_TEMPLATE, "阿司匹林", "1片"
    ) == "该吃药了：阿司匹林，1片"
    assert render_reminder_text(
        "请服用{name}（{dose}）", "A", "2片"
    ) == "请服用A（2片）"
    # 缺 name / 缺 dose / 都缺
    assert render_reminder_text(DEFAULT_TTS_TEMPLATE, None, "1片") == "该吃药了：1片"
    assert render_reminder_text(DEFAULT_TTS_TEMPLATE, "", "1片") == "该吃药了：1片"
    assert render_reminder_text(DEFAULT_TTS_TEMPLATE, "A", None) == "该吃药了：A"
    assert render_reminder_text(DEFAULT_TTS_TEMPLATE, "A", "") == "该吃药了：A"
    assert (
        render_reminder_text(DEFAULT_TTS_TEMPLATE, None, None)
        == GENERIC_REMINDER_TEXT
        == "该吃药了，请按时服药哦"
    )
    assert render_reminder_text(DEFAULT_TTS_TEMPLATE, "  ", "  ") == GENERIC_REMINDER_TEXT
    # 模板为空回落通用话术
    assert render_reminder_text("", "A", "1片") == GENERIC_REMINDER_TEXT
    assert render_reminder_text("   ", "A", "1片") == GENERIC_REMINDER_TEXT
    # 未知占位符按字面保留并告警
    assert render_reminder_text("{name}:{other}", "A", "1片") == "A:{other}"
    assert "不支持的占位符" in caplog.text
    # 控制字符/换行清理 + trim
    assert (
        render_reminder_text("  {name}\n\t{dose}\x00  ", " A\n", "1片")
        == "A 1片"
    )
    # 超过 200 字符截断并告警
    caplog.clear()
    long_template = "{name}" * 60
    out = render_reminder_text(long_template, "A" * 40, "1片")
    assert len(out) == 200
    assert out == "A" * 200
    assert "超过 200 字符" in caplog.text
    # 仅控制字符 → 空串（服务应回 rejected）
    assert render_reminder_text("{name}", "\x00\n", "1片") == ""


def test_reminder_template_enabled_through_config_and_missing_fields(
    services,
):
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services,
        controller=controller,
        tts_template="请服用{name}（{dose}）",
    )
    deliver_trigger(client, "rem-tpl", med_name="药A", dose_text="2片")
    item = controller.poll_command()
    assert item["params"]["text"] == "请服用药A（2片）"

    deliver_trigger(client, "rem-tpl-2", med_name=None, dose_text=None)
    item2 = controller.poll_command()
    assert item2["params"]["text"] == GENERIC_REMINDER_TEXT
    assert "药名" not in item2["params"]["text"]


def test_reminder_render_empty_replies_rejected(services):
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services, controller=controller, tts_template="{name}"
    )
    deliver_trigger(
        client, "rem-empty", med_name="\x00\n", dose_text="1片"
    )
    results = client.result_payloads()
    assert len(results) == 1
    assert results[0]["result"] == "rejected"
    assert results[0]["message"] == medicine.MSG_REJECTED
    assert controller.poll_command() is None
    assert service.stats["rejected"] == 1


# ---------------------------------------------------------------------------
# 6. time/sync
# ---------------------------------------------------------------------------
def test_time_sync_published_on_connect_for_whitelist(services):
    service, controller, client, clock, wall = make_service(
        services,
        box_ids=("box01", "box02"),
        time_sync_interval_sec=21600.0,
    )
    # 订阅 6 个主题
    assert client.subscribed
    topics = [t for batch in client.subscribed for t, _ in batch]
    assert topics == [
        "xiaoyao/medicine/+/status",
        "xiaoyao/medicine/+/heartbeat",
        "xiaoyao/medicine/+/event",
        "xiaoyao/medicine/+/reminder/triggered",
        "xiaoyao/medicine/+/ack",
        "xiaoyao/medicine/+/plan/state",
    ]
    syncs = client.time_sync_payloads()
    assert sorted(s["boxId"] for s in syncs) == ["box01", "box02"]
    for payload in syncs:
        assert payload["schemaVersion"] == 1
        assert payload["type"] == "time.sync"
        assert payload["ts"] == "2027-01-02T08:00:00Z"
        assert payload["epochMs"] == int(wall.moment.timestamp() * 1000)
        assert ID_RE.fullmatch(payload["msgId"])
        assert ID_RE.fullmatch(payload["cmdId"])
        assert parse_utc_timestamp(payload["validUntil"]) is not None
        assert payload["validUntil"] > payload["ts"]
    for item in client.published_messages():
        assert item["qos"] == 1
        assert item["retain"] is False
    assert service.stats["time_sync_published"] == 2


def test_time_sync_without_whitelist_publishes_on_first_seen(services):
    service, controller, client, _, _ = make_service(services, box_ids=())
    assert client.time_sync_payloads() == []

    client.deliver(
        channel_topic("heartbeat", "box01"),
        make_payload("heartbeat", box_id="box01", msg_id="hb-1"),
    )
    syncs = client.time_sync_payloads()
    assert len(syncs) == 1
    assert syncs[0]["boxId"] == "box01"
    assert syncs[0]["ts"] == "2027-01-02T08:00:00Z"

    # 同一 box 再次上报不重复立即同步
    client.deliver(
        channel_topic("heartbeat", "box01"),
        make_payload("heartbeat", box_id="box01", msg_id="hb-2"),
    )
    assert len(client.time_sync_payloads()) == 1

    # 新 box 首次出现时同步一次
    client.deliver(
        channel_topic("heartbeat", "box02"),
        make_payload("heartbeat", box_id="box02", msg_id="hb-3"),
    )
    syncs = client.time_sync_payloads()
    assert [s["boxId"] for s in syncs] == ["box01", "box02"]


def test_time_sync_periodic_interval(services):
    service, controller, client, clock, _ = make_service(
        services,
        box_ids=("box01",),
        time_sync_interval_sec=21600.0,
    )
    assert len(client.time_sync_payloads()) == 1
    clock.advance(21599.0)
    service._tick()
    assert len(client.time_sync_payloads()) == 1
    clock.advance(2.0)
    service._tick()
    syncs = client.time_sync_payloads()
    assert len(syncs) == 2
    assert syncs[-1]["boxId"] == "box01"
    assert service.stats["time_sync_published"] == 2


def test_time_sync_interval_zero_disables_periodic_only(services):
    service, controller, client, clock, _ = make_service(
        services, box_ids=("box01",), time_sync_interval_sec=0.0
    )
    assert len(client.time_sync_payloads()) == 1
    clock.advance(100000.0)
    service._tick()
    assert len(client.time_sync_payloads()) == 1


def test_time_sync_first_seen_box_from_retained_status(services):
    service, controller, client, _, _ = make_service(services, box_ids=())
    assert client.time_sync_payloads() == []
    client.deliver(
        channel_topic("status", "box03"),
        valid_payload_for("status", boxId="box03", msgId="st-b3"),
        retain=True,
    )
    syncs = client.time_sync_payloads()
    assert [s["boxId"] for s in syncs] == ["box03"]


def test_time_sync_not_published_when_disconnected(services):
    service, controller, client, clock, _ = make_service(
        services, box_ids=(), start=True, connect=False
    )
    client.deliver(
        channel_topic("heartbeat", "box01"),
        make_payload("heartbeat", box_id="box01", msg_id="hb-1"),
    )
    assert client.time_sync_payloads() == []
    # 连接后对已“已知”的 boxId 补发一次
    client.simulate_connect()
    syncs = client.time_sync_payloads()
    assert [s["boxId"] for s in syncs] == ["box01"]


def test_time_sync_on_reconnect_republishes(services):
    service, controller, client, clock, _ = make_service(
        services, box_ids=("box01",), time_sync_interval_sec=21600.0
    )
    assert len(client.time_sync_payloads()) == 1
    client.simulate_disconnect(reason_code=7)
    clock.advance(5)
    client.simulate_connect()
    assert len(client.time_sync_payloads()) == 2


# ---------------------------------------------------------------------------
# 7. TLS / 凭据配置到客户端（不实际连接）
# ---------------------------------------------------------------------------
def test_create_mqtt_client_configures_protocol_tls_credentials():
    fake_paho = make_fake_paho()
    cfg = make_config(
        host="127.0.0.1",
        port=8883,
        use_tls=True,
        ca_cert="/tmp/ca.pem",
        client_cert="/tmp/client.pem",
        client_key="/tmp/client.key",
        username="secret-user",
        password="secret-pass",
        client_id="custom-client",
    )
    client = create_mqtt_client(cfg, paho_loader=lambda: fake_paho)
    assert isinstance(client, FakePahoClient)
    assert client.init_args == ("VERSION2",)
    assert client.init_kwargs == {
        "client_id": "custom-client",
        "protocol": "MQTTv311",
        "clean_session": True,
    }
    assert client.reconnect_args == (1, 60)
    assert client.username_args == ("secret-user", "secret-pass")
    assert client.tls_kwargs == {
        "ca_certs": "/tmp/ca.pem",
        "certfile": "/tmp/client.pem",
        "keyfile": "/tmp/client.key",
        "cert_reqs": ssl.CERT_REQUIRED,
        "tls_version": ssl.PROTOCOL_TLS_CLIENT,
    }
    assert client.tls_insecure is False


def test_create_mqtt_client_plaintext_no_tls_and_no_credentials():
    fake_paho = make_fake_paho()
    cfg = make_config(use_tls=False, port=1883)
    client = create_mqtt_client(cfg, paho_loader=lambda: fake_paho)
    assert client.tls_kwargs is None
    assert client.tls_insecure is None
    assert client.username_args is None
    assert client.init_kwargs["clean_session"] is True
    assert client.init_kwargs["protocol"] == "MQTTv311"


def test_start_medicine_service_wires_real_client_parameters(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    ca = tmp_path / "ca.pem"
    ca.write_text("ca", encoding="utf-8")
    fake_paho = make_fake_paho()
    controller = RemoteController(speaker_ready=lambda: True)
    env = {
        ENABLE_ENV: "1",
        HOST_ENV: "127.0.0.1",
        PORT_ENV: "8883",
        TLS_ENV: "1",
        CA_CERT_ENV: str(ca),
        USERNAME_ENV: "secret-user-xyz",
        PASSWORD_ENV: "secret-pass-xyz",
        BOX_IDS_ENV: "box01",
        "XIAOYAO_REMOTE_TOKEN": "remote-token-secret-xyz",
    }
    svc = start_medicine_service(
        controller,
        env,
        paho_loader=lambda: fake_paho,
        worker_interval=60.0,
    )
    assert svc is not None
    try:
        client = svc._client
        assert isinstance(client, FakePahoClient)
        assert client.connect_async_calls == [("127.0.0.1", 8883, KEEPALIVE_SEC)]
        assert client.reconnect_args == (1, 60)
        assert client.tls_kwargs["ca_certs"] == str(ca)
        assert client.username_args == ("secret-user-xyz", "secret-pass-xyz")
        # 凭据/私钥/token 不进入日志
        assert "secret-user-xyz" not in caplog.text
        assert "secret-pass-xyz" not in caplog.text
        assert "remote-token-secret-xyz" not in caplog.text
        # 启动日志显示已启动但不含凭据
        assert "药盒 MQTT 服务已启动" in caplog.text
        # 模拟连接后按白名单发布 time/sync
        client.simulate_connect()
        syncs = client.time_sync_payloads()
        assert [s["boxId"] for s in syncs] == ["box01"]
    finally:
        svc.stop()
        svc.stop()
    assert client.disconnect_calls == 1


# ---------------------------------------------------------------------------
# 8. 日志脱敏 / 凭据不泄露
# ---------------------------------------------------------------------------
def test_logs_redacted_by_default(services, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services,
        controller=controller,
        tts_template="请服用{name}（{dose}）",
    )
    deliver_trigger(
        client, "rem-redact", med_name="阿司匹林肠溶片", dose_text="两片"
    )
    results = client.result_payloads()
    assert results[0]["result"] == "accepted"
    assert "阿司匹林" not in caplog.text
    assert "两片" not in caplog.text
    assert "请服用" not in caplog.text
    assert "rem-redact" in caplog.text
    for result in results:
        assert "阿司匹林" not in result["message"]
        assert "两片" not in result["message"]

    # 播报完成也不会把文本写入日志
    item = controller.poll_command()
    main._play_remote_announcement(item, RecordingSpeaker(), controller)
    assert "阿司匹林" not in caplog.text
    assert "两片" not in caplog.text


def test_logs_show_text_only_when_redact_disabled(services, caplog):
    caplog.set_level(logging.INFO, logger="companion.medicine")
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, _, _ = make_service(
        services,
        controller=controller,
        tts_template="请服用{name}（{dose}）",
        log_redact=False,
    )
    deliver_trigger(
        client, "rem-show", med_name="阿司匹林肠溶片", dose_text="两片"
    )
    assert "请服用阿司匹林肠溶片（两片）" in caplog.text


def test_invalid_trigger_with_secret_not_logged(services, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    _service, controller, client, _, _ = make_service(services)
    secret = "秘密药名ZZZ"
    payload = valid_payload_for(
        "reminder/triggered", medName=secret * 6, doseText="1片"
    )
    client.deliver(channel_topic("reminder/triggered"), payload)
    assert secret not in caplog.text
    assert "medName" in caplog.text
    results = client.result_payloads()
    assert [r["result"] for r in results] == ["rejected"]
    assert secret not in json.dumps(results, ensure_ascii=False)
    assert controller.poll_command() is None


def test_parse_error_log_never_contains_payload_text(services, caplog):
    caplog.set_level(logging.DEBUG, logger="companion.medicine")
    _service, controller, client, _, _ = make_service(services)
    secret = "秘密药名ZZZ"
    broken = ('{"schemaVersion":1,"medName":"' + secret).encode("utf-8")
    client.deliver(channel_topic("reminder/triggered"), broken)
    assert secret not in caplog.text
    assert "JSON 解析失败" in caplog.text


# ---------------------------------------------------------------------------
# 9. 生命周期与异常隔离
# ---------------------------------------------------------------------------
def test_start_stop_idempotent_and_threads_stop(services):
    service, controller, client, _, _ = make_service(
        services, start=False, connect=False
    )
    service.start()
    service.start()  # 幂等
    assert service.started is True
    assert client.connect_async_calls == [("127.0.0.1", 1883, KEEPALIVE_SEC)]
    assert client.loop_forever_calls == 1
    assert client.loop_kwargs == [{"timeout": 1.0, "retry_first_connection": True}]
    client.simulate_connect()
    assert service.connected is True
    service.stop()
    service.stop()  # 幂等
    assert service.started is False
    assert client.disconnect_calls == 1
    assert service._worker_thread is not None and not service._worker_thread.is_alive()
    assert service._loop_thread is not None and not service._loop_thread.is_alive()
    assert controller._announcement_listeners == []
    assert controller._shutdown_listeners == []
    # 停止后不再启动
    service.start()
    assert len(client.connect_async_calls) == 1


def test_stop_before_start_is_safe_and_prevents_start():
    controller = RemoteController()
    client = FakeClient()
    service = MedicineMqttService(
        make_config(), controller, client, worker_interval=60.0
    )
    service.stop()
    service.stop()
    service.start()
    assert service.started is False
    assert client.connect_async_calls == []
    assert client.disconnect_calls == 1


class _SlowBlockingClient(FakeClient):
    """模拟网络线程不响应 disconnect 的情况，验证 stop 超时上限。"""

    def loop_forever(self, timeout=1.0, retry_first_connection=False):
        self._stop_loop.wait(30.0)
        return 0

    def disconnect(self):
        self.disconnect_calls += 1
        return 0


def test_stop_is_bounded_even_if_network_thread_hangs(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    client = _SlowBlockingClient()
    controller = RemoteController()
    service = MedicineMqttService(
        make_config(), controller, client, worker_interval=60.0
    )
    services.append(service)
    service.start()
    started = time.monotonic()
    service.stop()
    elapsed = time.monotonic() - started
    assert elapsed < 2.8  # join 超时上限 ≤2s（加少量调度开销）
    assert "未在" in caplog.text
    # 清理网络线程，避免等待 30s
    client._stop_loop.set()
    if service._loop_thread is not None:
        service._loop_thread.join(timeout=1.0)


def test_stats_updates_are_thread_safe(services):
    """L2：多线程并发入站消息时 stats 计数经 self._lock 保护且不丢失。"""
    service, controller, client, _, _ = make_service(services)
    thread_count = 6
    per_thread = 20

    def worker(tid: int) -> None:
        for i in range(per_thread):
            client.deliver(
                channel_topic("heartbeat"),
                valid_payload_for(
                    "heartbeat", msgId=f"hb-thread-{tid}-{i}"
                ),
            )

    threads = [
        threading.Thread(target=worker, args=(tid,), daemon=True)
        for tid in range(thread_count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)
    assert service.stats["received"] == thread_count * per_thread
    assert service.stats["duplicates"] == 0
    assert service.stats["dropped_invalid"] == 0


def test_service_never_raises_from_on_message(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    service, controller, client, _, _ = make_service(services)

    class BadMessage:
        topic = property(lambda self: (_ for _ in ()).throw(RuntimeError("bad")))

    # 直接触发 on_message 异常路径：不抛出
    client.on_message(client, None, BadMessage())
    assert "处理药盒 MQTT 消息异常" in caplog.text

    # 未知对象 payload 也不抛异常
    client.on_message(
        client, None, SimpleNamespace(topic=channel_topic("event"), payload=12345)
    )
    assert service.stats["dropped_invalid"] >= 1


def test_disconnect_logs_are_throttled(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    _service, controller, client, clock, _ = make_service(services)
    client.simulate_disconnect(reason_code=1)
    client.simulate_disconnect(reason_code=1)
    client.simulate_disconnect(reason_code=1)
    assert caplog.text.count("连接断开") == 1
    clock.advance(medicine.LOG_THROTTLE_SEC + 1)
    client.simulate_disconnect(reason_code=1)
    assert caplog.text.count("连接断开") == 2


def test_connect_rejected_logs_and_does_not_subscribe(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    _service, controller, client, _, _ = make_service(
        services, start=True, connect=False
    )
    client.simulate_connect(reason_code=5)
    assert "连接被拒绝" in caplog.text
    assert client.subscribed == []


def test_paho_reason_code_objects_are_handled(services, caplog):
    """paho 2.x ReasonCode 不可 int()，需读取 .value/.is_failure。"""
    caplog.set_level(logging.WARNING, logger="companion.medicine")

    class FakeReasonCode:
        def __init__(self, value, is_failure):
            self.value = value
            self.is_failure = is_failure

        def __int__(self):  # 模拟 paho 2.x：不可 int() 转换
            raise TypeError("cannot convert ReasonCode to int")

    _service, controller, client, _, _ = make_service(
        services, start=True, connect=False
    )
    client.simulate_connect(reason_code=FakeReasonCode(135, True))
    assert "连接被拒绝" in caplog.text
    assert "reason=135" in caplog.text
    assert client.subscribed == []

    # 成功 ReasonCode(value=0) 正常订阅并发布 time/sync
    client.simulate_connect(reason_code=FakeReasonCode(0, False))
    assert client.subscribed != []


def test_announcement_finished_ignores_unknown_or_none_id(services):
    service, controller, client, _, _ = make_service(services)
    controller.note_announcement_finished(None, True)
    controller.note_announcement_finished("unknown-id", True)
    assert client.result_payloads() == []


def test_announcement_finished_listener_exception_isolated(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    controller = RemoteController(speaker_ready=lambda: True)

    def bad_finished(reminder_id, ok, token):
        raise RuntimeError("finished boom")

    controller.add_announcement_listener(bad_finished)
    main._play_remote_announcement(
        {
            "command": COMMAND_PLAY_REMINDER,
            "params": {"text": "该吃药了", "reminderId": "rem-x"},
        },
        RecordingSpeaker(),
        controller,
    )
    assert controller.mode == "idle"
    assert "播报完成回调监听器异常" in caplog.text


def test_stale_accepted_warns_and_clears(services, caplog):
    caplog.set_level(logging.WARNING, logger="companion.medicine")
    controller = RemoteController(speaker_ready=lambda: True)
    service, controller, client, clock, _ = make_service(
        services, controller=controller
    )
    deliver_trigger(client, "rem-stale")
    clock.advance(medicine.ACCEPTED_STALE_WARN_SEC + 1)
    service._tick()
    assert caplog.text.count("未收到播报完成回调") == 1
    assert service._pending_accepted == {}
    service._tick()
    assert caplog.text.count("未收到播报完成回调") == 1


# ---------------------------------------------------------------------------
# 10. RemoteController 内部接口 / main.py 集成
# ---------------------------------------------------------------------------
def test_submit_medicine_reminder_shares_validation_and_queue():
    controller = RemoteController(speaker_ready=lambda: True)
    assert (
        controller.submit_medicine_reminder("  该吃药了  ", "rem-1")
        == "已开始"
    )
    assert controller.poll_command() == {
        "command": COMMAND_PLAY_REMINDER,
        "params": {"text": "该吃药了", "reminderId": "rem-1"},
    }
    assert controller.mode == "idle"

    # 与 HTTP play_reminder 相同的参数校验
    for args in (
        ("", "r"),
        ("   ", "r"),
        ("字" * 201, "r"),
        (123, "r"),
        ("ok", 5),
        ("ok", "r" * 65),
    ):
        with pytest.raises(RemoteApiError) as exc:
            controller.submit_medicine_reminder(*args)
        assert exc.value.status == 400
        assert exc.value.code == "invalid_request"
    assert controller.poll_command() is None

    # reminderId=None 时不写入 params
    assert controller.submit_medicine_reminder("提醒") == "已开始"
    assert controller.poll_command() == {
        "command": COMMAND_PLAY_REMINDER,
        "params": {"text": "提醒"},
    }


@pytest.mark.parametrize("mode", ["listening", "chatting", "reminder"])
def test_submit_medicine_reminder_busy_matrix_shared(mode):
    controller = RemoteController(speaker_ready=lambda: True)
    controller.set_mode(mode)
    with pytest.raises(RemoteApiError) as exc:
        controller.submit_medicine_reminder("提醒", "r-1")
    assert exc.value.status == 409
    assert exc.value.code == "busy"
    assert controller.poll_command() is None


def test_submit_medicine_reminder_no_speaker_and_shutting_down():
    controller = RemoteController(speaker_ready=lambda: False)
    with pytest.raises(RemoteApiError) as exc:
        controller.submit_medicine_reminder("提醒", "r-1")
    assert exc.value.status == 503
    assert exc.value.code == "unavailable"

    controller2 = RemoteController(
        speaker_ready=lambda: True,
        allow_remote_shutdown=True,
        shutdown_executor=lambda: True,
        shutdown_scheduler=lambda delay, cb: None,
    )
    assert controller2.dispatch_command(COMMAND_SHUTDOWN, {})
    with pytest.raises(RemoteApiError) as exc:
        controller2.submit_medicine_reminder("提醒", "r-1")
    assert exc.value.status == 409
    assert exc.value.message == remote.SHUTDOWN_BUSY_MESSAGE


def test_http_play_reminder_semantics_unchanged():
    controller = RemoteController(speaker_ready=lambda: True)
    assert controller.dispatch_command(
        COMMAND_PLAY_REMINDER, {"text": " 吃药了 ", "reminderId": "r-1"}
    ) == "已开始"
    assert controller.poll_command() == {
        "command": COMMAND_PLAY_REMINDER,
        "params": {"text": "吃药了", "reminderId": "r-1"},
    }
    assert controller.status_snapshot()["speakerReady"] is True


# ---- main.run 集成替身 ----
class _FakeBrain:
    def __init__(self, *args, **kwargs):
        self.api_key = ""


class _FakeSpeaker:
    def __init__(self, *args, **kwargs):
        self.spoken = []

    def available(self):
        return True

    def speak(self, text, stop_event=None):
        self.spoken.append(text)
        return True


class _FakeRecognizer:
    def __init__(self, *args, **kwargs):
        self.modes_seen = []
        self.mode_provider = lambda: None

    def available(self):
        return True

    def model_ready(self):
        return True

    def listen(self, max_wait_sec=10, stop_event=None):
        self.modes_seen.append(self.mode_provider())
        raise KeyboardInterrupt

    def transcribe(self, wav):
        return ""


class _FakeWaker:
    def __init__(self, *args, **kwargs):
        self.opened = False
        self.closed = False
        self.clear_calls = 0
        self.events: list[str] = []

    def open(self):
        self.opened = True
        self.events.append("open")

    def close(self):
        self.closed = True
        self.events.append("close")

    def clear_wake(self):
        self.clear_calls += 1

    def wait_for_wake(self, timeout=None, clear_first=True):
        raise KeyboardInterrupt


class _FakeRemoteService:
    def __init__(self, events: list[str] | None = None):
        self.events = events if events is not None else []
        self.shutdown_calls = 0
        self.close_calls = 0

    def shutdown(self):
        self.shutdown_calls += 1
        self.events.append("remote.shutdown")

    def server_close(self):
        self.close_calls += 1
        self.events.append("remote.close")


class _FakeMedicineService:
    def __init__(self, events: list[str] | None = None):
        self.events = events if events is not None else []
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1
        self.events.append("medicine.stop")


def test_main_run_starts_and_stops_medicine_only_in_wake_and_mic(
    monkeypatch,
):
    events: list[str] = []
    med_services: list[_FakeMedicineService] = []
    remote_services: list[_FakeRemoteService] = []
    started_controllers: list[RemoteController] = []

    def fake_start_med(controller):
        started_controllers.append(controller)
        svc = _FakeMedicineService(events)
        med_services.append(svc)
        return svc

    def fake_start_remote(controller, environ=None):
        svc = _FakeRemoteService(events)
        remote_services.append(svc)
        return svc

    wakers: list[_FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = _FakeWaker()
        w.events = events
        wakers.append(w)
        return w

    monkeypatch.setattr(
        main.medicine, "start_medicine_service", fake_start_med
    )
    monkeypatch.setattr(main.remote, "start_remote_service", fake_start_remote)
    monkeypatch.setattr(main, "ChatBrain", _FakeBrain)
    monkeypatch.setattr(main, "Speaker", _FakeSpeaker)
    monkeypatch.setattr(main, "SpeechRecognizer", _FakeRecognizer)
    monkeypatch.setattr(main, "WakeListener", make_waker)

    # --wake：启动 medicine 与 remote；finally 顺序 medicine → remote → waker
    main.run(voice=True, mic=False, wake=True)
    assert len(med_services) == 1
    assert len(remote_services) == 1
    assert med_services[0].stop_calls == 1
    assert remote_services[0].shutdown_calls == 1
    assert remote_services[0].close_calls == 1
    assert wakers[0].closed
    assert started_controllers[0].mode == "idle"
    assert events.index("medicine.stop") < events.index("remote.shutdown")
    assert events.index("remote.close") < events.index("close")

    # --mic：同样启动并停止
    events.clear()
    main.run(voice=True, mic=True, wake=False)
    assert len(med_services) == 2
    assert med_services[1].stop_calls == 1
    assert remote_services[1].shutdown_calls == 1
    assert started_controllers[1].mode == "listening"
    assert events == [
        "medicine.stop",
        "remote.shutdown",
        "remote.close",
    ]

    # 文字模式：不启动药盒 MQTT 与远程服务
    events.clear()
    med_count = len(med_services)
    remote_count = len(remote_services)
    monkeypatch.setattr(main, "_text_loop", lambda brain, speaker, history: None)
    main.run(voice=False, mic=False, wake=False)
    assert len(med_services) == med_count
    assert len(remote_services) == remote_count


def test_main_run_survives_medicine_start_exception(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="companion.main")

    def boom_start(controller):
        raise RuntimeError("medicine boom")

    monkeypatch.setattr(
        main.medicine, "start_medicine_service", boom_start
    )
    monkeypatch.setattr(
        main.remote,
        "start_remote_service",
        lambda controller, environ=None: _FakeRemoteService(),
    )
    monkeypatch.setattr(main, "ChatBrain", _FakeBrain)
    monkeypatch.setattr(main, "Speaker", _FakeSpeaker)
    monkeypatch.setattr(main, "SpeechRecognizer", _FakeRecognizer)
    wakers: list[_FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = _FakeWaker()
        wakers.append(w)
        return w

    monkeypatch.setattr(main, "WakeListener", make_waker)
    main.run(voice=True, mic=False, wake=True)
    assert wakers[0].opened and wakers[0].closed
    assert "启动药盒 MQTT 服务异常" in caplog.text


def test_main_run_survives_medicine_stop_exception(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="companion.main")

    class BoomStopService:
        def stop(self):
            raise RuntimeError("stop boom")

    monkeypatch.setattr(
        main.medicine,
        "start_medicine_service",
        lambda controller: BoomStopService(),
    )
    remote_service = _FakeRemoteService()

    def fake_remote(controller, environ=None):
        return remote_service

    wakers: list[_FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = _FakeWaker()
        wakers.append(w)
        return w

    monkeypatch.setattr(main.remote, "start_remote_service", fake_remote)
    monkeypatch.setattr(main, "ChatBrain", _FakeBrain)
    monkeypatch.setattr(main, "Speaker", _FakeSpeaker)
    monkeypatch.setattr(main, "SpeechRecognizer", _FakeRecognizer)
    monkeypatch.setattr(main, "WakeListener", make_waker)
    main.run(voice=True, mic=False, wake=True)
    assert remote_service.shutdown_calls == 1
    assert wakers[0].closed
    assert "关闭药盒 MQTT 服务失败" in caplog.text


def test_play_remote_announcement_notifies_controller_finished():
    controller = RemoteController(speaker_ready=lambda: True)
    notifications: list[tuple] = []
    modes_during_callback: list[str] = []

    def listener(reminder_id, ok, token):
        notifications.append((reminder_id, ok, token))
        modes_during_callback.append(controller.mode)

    controller.add_announcement_listener(listener)
    speaker = RecordingSpeaker()
    main._play_remote_announcement(
        {
            "command": COMMAND_PLAY_REMINDER,
            "params": {"text": "该吃药了", "reminderId": "rem-9"},
        },
        speaker,
        controller,
    )
    assert notifications == [("rem-9", True, None)]
    # M2：先回调完成通知（仍在 reminder 模式），再恢复 previous_mode
    assert modes_during_callback == ["reminder"]
    assert controller.mode == "idle"

    notifications.clear()
    main._play_remote_announcement(
        {
            "command": COMMAND_PLAY_REMINDER,
            "params": {"text": "该吃药了"},
        },
        RecordingSpeaker(result=False),
        controller,
    )
    assert notifications == [(None, False, None)]

    notifications.clear()
    main._play_remote_announcement(
        {"command": COMMAND_TEST_ANNOUNCEMENT, "params": {}},
        RecordingSpeaker(),
        controller,
    )
    assert notifications == [(None, True, None)]

    # 药盒内部提交携带的 token 原样透传给完成回调
    notifications.clear()
    main._play_remote_announcement(
        {
            "command": COMMAND_PLAY_REMINDER,
            "params": {"text": "该吃药了", "reminderId": "rem-tok"},
            "_announcementToken": "tok-abc",
        },
        RecordingSpeaker(),
        controller,
    )
    assert notifications == [("rem-tok", True, "tok-abc")]


def test_play_remote_announcement_no_speaker_notifies_false():
    controller = RemoteController()
    notifications: list[tuple] = []
    controller.add_announcement_listener(
        lambda reminder_id, ok, token: notifications.append(
            (reminder_id, ok, token)
        )
    )
    main._play_remote_announcement(
        {
            "command": COMMAND_PLAY_REMINDER,
            "params": {"text": "该吃药了", "reminderId": "rem-ns"},
        },
        speaker=None,
        controller=controller,
    )
    assert notifications == [("rem-ns", False, None)]
    assert controller.mode == "idle"
