"""remote.py / main.py 远程控制离线单元测试（不依赖硬件与外网）。

覆盖：鉴权（先鉴权再路由）、统一错误体、404/405(Allow)/413/400/500、忙碌矩阵、
队列 maxsize=1、stop 旁路、各指令入队与取消、/health、/status、摄像头 503、
配置读取与服务启停、main 循环模式与静默停止。
"""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import logging
import re
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from companion import main, remote
from companion.remote import (
    COMMAND_PLAY_REMINDER,
    COMMAND_STOP,
    COMMAND_TEST_ANNOUNCEMENT,
    COMMAND_WAKE,
    RemoteApiError,
    RemoteController,
    RemoteService,
    SERVICE_VERSION,
    load_remote_config,
    start_remote_service,
)

TOKEN = "test-token-0123456789abcdef"


# ---------------------------------------------------------------------------
# 测试工具：HTTP 客户端与服务夹具
# ---------------------------------------------------------------------------
class HttpResult:
    def __init__(self, status: int, headers: dict, raw: bytes, version: int):
        self.status = status
        self.headers = headers
        self.raw = raw
        self.version = version
        try:
            self.json = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            self.json = None


def http_request(port: int, method: str, path: str, *, body: bytes | None = None,
                 json_body=None, headers: dict | None = None,
                 token: str | None = TOKEN) -> HttpResult:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    hdrs = {}
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if headers:
        hdrs.update(headers)
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return HttpResult(
            resp.status,
            {k.lower(): v for k, v in resp.getheaders()},
            raw,
            resp.version,
        )
    finally:
        conn.close()


def parse_raw_response(raw: bytes) -> tuple[int, dict, bytes]:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = int(lines[0].split(b" ", 2)[1])
    headers = {}
    for line in lines[1:]:
        if b":" in line:
            k, v = line.split(b":", 1)
            headers[k.decode("latin1").lower()] = v.decode("latin1").strip()
    return status, headers, body


def raw_http(port: int, request_bytes: bytes) -> tuple[int, dict, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        sock.sendall(request_bytes)
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    return parse_raw_response(b"".join(chunks))


def raw_post_headers(port: int, header_lines: list[str], body: bytes = b"") -> tuple[int, dict, bytes]:
    lines = [
        "POST /api/v1/commands HTTP/1.0",
        f"Authorization: Bearer {TOKEN}",
        "Host: 127.0.0.1",
        *header_lines,
        "",
        "",
    ]
    return raw_http(port, "\r\n".join(lines).encode("utf-8") + body)


@pytest.fixture
def make_server():
    services: list[RemoteService] = []

    def _make(controller: RemoteController | None = None,
              token: str = TOKEN,
              max_connections: int = remote.DEFAULT_MAX_CONNECTIONS,
              ) -> tuple[RemoteService, RemoteController]:
        if controller is None:
            controller = RemoteController(
                microphone_ready=lambda: True,
                speaker_ready=lambda: True,
            )
        svc = RemoteService(
            controller, token=token, host="127.0.0.1", port=0,
            max_connections=max_connections,
        )
        svc.start()
        services.append(svc)
        return svc, controller

    yield _make
    for svc in services:
        svc.stop()


@pytest.fixture
def server(make_server):
    return make_server()


def post_command(port: int, payload: dict, *, token: str | None = TOKEN) -> HttpResult:
    return http_request(port, "POST", "/api/v1/commands", json_body=payload, token=token)


def assert_error(res: HttpResult, status: int, code: str) -> None:
    assert res.status == status
    assert res.json is not None
    assert res.json["success"] is False
    assert res.json["error"]["code"] == code
    assert res.json["error"]["message"] == res.json["message"]
    assert isinstance(res.json["message"], str) and res.json["message"]
    assert res.headers.get("content-type", "").startswith("application/json")
    assert "access-control-allow-origin" not in res.headers
    assert int(res.headers["content-length"]) == len(res.raw)


def assert_200(res: HttpResult, message: str = "已开始") -> None:
    assert res.status == 200
    assert res.json == {"success": True, "message": message}
    assert res.headers.get("cache-control") == "no-store"
    assert "access-control-allow-origin" not in res.headers
    assert int(res.headers["content-length"]) == len(res.raw)


# ---------------------------------------------------------------------------
# 鉴权与统一错误体
# ---------------------------------------------------------------------------
def test_health_requires_bearer_and_returns_contract_fields(server):
    svc, _ = server
    unauth = http_request(svc.port, "GET", "/api/v1/health", token=None)
    assert_error(unauth, 401, "unauthorized")
    assert unauth.headers.get("www-authenticate") == "Bearer"
    assert TOKEN not in unauth.raw.decode("utf-8")

    wrong = http_request(svc.port, "GET", "/api/v1/health", token="wrong-token")
    assert_error(wrong, 401, "unauthorized")
    assert wrong.headers.get("www-authenticate") == "Bearer"
    assert "wrong-token" not in wrong.raw.decode("utf-8")
    assert "wrong-token" not in wrong.json["message"]

    basic = http_request(
        svc.port, "GET", "/api/v1/health",
        token=None, headers={"Authorization": f"Basic {TOKEN}"},
    )
    assert_error(basic, 401, "unauthorized")
    empty_bearer = http_request(
        svc.port, "GET", "/api/v1/health",
        token=None, headers={"Authorization": "Bearer   "},
    )
    assert_error(empty_bearer, 401, "unauthorized")

    ok = http_request(svc.port, "GET", "/api/v1/health")
    assert ok.status == 200
    assert ok.version == 10  # 保持默认 HTTP/1.0
    assert "access-control-allow-origin" not in ok.headers
    assert ok.headers.get("cache-control") == "no-store"
    assert ok.headers.get("content-type") == "application/json; charset=utf-8"
    assert int(ok.headers["content-length"]) == len(ok.raw)
    assert ok.json["status"] == "ok"
    assert ok.json["version"] == SERVICE_VERSION == "0.1.0"
    assert isinstance(ok.json["uptimeSeconds"], int)
    assert ok.json["uptimeSeconds"] >= 0


def test_token_case_sensitive_and_trimmed_at_config(server, make_server):
    svc, _ = server
    upper = http_request(svc.port, "GET", "/api/v1/health", token=TOKEN.upper())
    assert_error(upper, 401, "unauthorized")

    # 构造注入的 token 两端空白会被 trim 后用于比较
    svc2, _ = make_server(token=f"  {TOKEN}  ")
    ok = http_request(svc2.port, "GET", "/api/v1/health")
    assert ok.status == 200


def test_auth_runs_before_routing_for_unknown_paths(server):
    svc, _ = server
    for path in ("/api/v1/not-exist", "/api/v1", "/not-exist", "/"):
        unauth = http_request(svc.port, "GET", path, token=None)
        assert_error(unauth, 401, "unauthorized")
        assert unauth.headers.get("www-authenticate") == "Bearer"

    with_auth = http_request(svc.port, "GET", "/api/v1/not-exist")
    assert_error(with_auth, 404, "not_found")

    outside = http_request(svc.port, "GET", "/not-exist")
    assert_error(outside, 404, "not_found")


def test_method_not_allowed_returns_allow_header(server):
    svc, _ = server
    cases = [
        ("GET", "/api/v1/commands", "POST"),
        ("POST", "/api/v1/health", "GET"),
        ("POST", "/api/v1/status", "GET"),
        ("PUT", "/api/v1/health", "GET"),
        ("DELETE", "/api/v1/status", "GET"),
        ("PATCH", "/api/v1/commands", "POST"),
        ("OPTIONS", "/api/v1/camera/stream", "GET"),
    ]
    for method, path, allow in cases:
        body = None
        headers = None
        if method == "POST":
            body = b"{}"
            headers = {"Content-Type": "application/json"}
        res = http_request(svc.port, method, path, body=body, headers=headers)
        assert_error(res, 405, "method_not_allowed")
        assert res.headers.get("allow") == allow

    # HEAD 按 HTTP 语义无响应体，但仍返回 405 + Allow + Content-Length
    head = http_request(svc.port, "HEAD", "/api/v1/health")
    assert head.status == 405
    assert head.headers.get("allow") == "GET"
    assert head.headers.get("content-type", "").startswith("application/json")
    assert int(head.headers["content-length"]) > 0
    assert head.raw == b""

    # 未授权时先 401 而非 405
    unauth = http_request(svc.port, "GET", "/api/v1/commands", token=None)
    assert_error(unauth, 401, "unauthorized")


def test_undefined_http_method_maps_to_405_with_allow_and_auth_first(server):
    svc, _ = server
    raw = (
        "FOO /api/v1/health HTTP/1.0\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        "Host: 127.0.0.1\r\n\r\n"
    ).encode()
    status, headers, body = raw_http(svc.port, raw)
    assert status == 405
    assert headers.get("allow") == "GET"
    parsed = json.loads(body.decode("utf-8"))
    assert parsed["success"] is False
    assert parsed["error"]["code"] == "method_not_allowed"

    raw_no_auth = b"FOO /api/v1/not-exist HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n"
    status, headers, body = raw_http(svc.port, raw_no_auth)
    assert status == 401
    assert headers.get("www-authenticate") == "Bearer"
    assert json.loads(body.decode("utf-8"))["error"]["code"] == "unauthorized"


def test_malformed_request_line_returns_json_not_html(server):
    svc, _ = server
    status, headers, body = raw_http(svc.port, b"THIS IS NOT HTTP\r\n\r\n")
    assert status == 400
    assert headers.get("content-type", "").startswith("application/json")
    parsed = json.loads(body.decode("utf-8"))
    assert parsed["success"] is False
    assert parsed["error"]["code"] == "invalid_request"
    assert b"<html" not in body.lower()


def test_access_log_has_no_query_or_token(server, caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    svc, _ = server
    secret_query = "secret-query-token-value"
    res = http_request(
        svc.port, "GET", f"/api/v1/status?token={secret_query}", token=TOKEN
    )
    assert res.status == 200
    unauth = http_request(
        svc.port, "GET", f"/api/v1/status?token={secret_query}", token=None
    )
    assert unauth.status == 401

    log_text = caplog.text
    assert "GET /api/v1/status 200" in log_text
    assert "GET /api/v1/status 401" in log_text
    assert "ms" in log_text
    assert secret_query not in log_text
    assert TOKEN not in log_text


def test_handler_socket_timeout_closes_idle_connection(make_server, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    monkeypatch.setattr(remote._RemoteRequestHandler, "timeout", 0.2)
    svc, _ = make_server()

    sock = socket.create_connection(("127.0.0.1", svc.port), timeout=3)
    try:
        sock.settimeout(2.0)
        started = time.monotonic()
        data = sock.recv(1)
        elapsed = time.monotonic() - started
    finally:
        sock.close()

    assert data == b""  # 服务端主动关闭半开连接
    assert elapsed < 2.0
    assert "超时" in caplog.text
    # 超时连接不影响后续请求
    assert http_request(svc.port, "GET", "/api/v1/health").status == 200


def test_handler_body_read_timeout_returns_400_json(make_server, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    monkeypatch.setattr(remote._RemoteRequestHandler, "timeout", 0.2)
    svc, _ = make_server()

    sock = socket.create_connection(("127.0.0.1", svc.port), timeout=3)
    try:
        request = (
            "POST /api/v1/commands HTTP/1.0\r\n"
            f"Authorization: Bearer {TOKEN}\r\n"
            "Host: 127.0.0.1\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: 100\r\n\r\n"
            '{"command"'
        ).encode("utf-8")
        sock.sendall(request)
        sock.settimeout(2.0)
        chunks = []
        started = time.monotonic()
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
        elapsed = time.monotonic() - started
    finally:
        sock.close()

    assert elapsed < 2.0
    status, headers, body = parse_raw_response(b"".join(chunks))
    assert status == 400
    assert headers.get("content-type", "").startswith("application/json")
    parsed = json.loads(body.decode("utf-8"))
    assert parsed["success"] is False
    assert parsed["error"]["code"] == "invalid_request"
    assert "超时" in caplog.text


def test_write_header_timeout_does_not_send_second_response(
    server, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    svc, _ = server

    def raise_timeout(self, code, message=None):
        raise TimeoutError("write timed out")

    monkeypatch.setattr(remote._RemoteRequestHandler, "send_response", raise_timeout)
    with socket.create_connection(("127.0.0.1", svc.port), timeout=3) as sock:
        sock.settimeout(2.0)
        sock.sendall(
            (
                "GET /api/v1/health HTTP/1.0\r\n"
                f"Authorization: Bearer {TOKEN}\r\n"
                "Host: 127.0.0.1\r\n\r\n"
            ).encode("utf-8")
        )
        chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)

    assert b"".join(chunks) == b""  # 写响应头超时后直接关闭，不二次输出 400
    assert "写远程控制响应超时" in caplog.text
    assert "读取远程控制请求超时" not in caplog.text

    # 恢复后服务仍可正常响应
    monkeypatch.undo()
    assert http_request(svc.port, "GET", "/api/v1/health").status == 200


def test_concurrency_limit_returns_503_when_slots_full(make_server, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    svc, _ = make_server(max_connections=1)

    sock = socket.create_connection(("127.0.0.1", svc.port), timeout=3)
    try:
        deadline = time.monotonic() + 2.0
        while svc.server.active_connections < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert svc.server.active_connections == 1

        rejected = http_request(svc.port, "GET", "/api/v1/health")
        assert_error(rejected, 503, "unavailable")
        assert "并发" in rejected.json["message"]
        assert "并发连接数达到上限" in caplog.text

        sock.close()
        deadline = time.monotonic() + 2.0
        while svc.server.active_connections > 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert svc.server.active_connections == 0
        assert http_request(svc.port, "GET", "/api/v1/health").status == 200
    finally:
        sock.close()


def test_auth_failure_tracking_is_non_blocking_and_resets(
    make_server, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    svc, _ = make_server()
    wrong = "wrong-token-xyz-123"

    def forbid_sleep(seconds):
        raise AssertionError("401 限流不应阻塞 sleep 占用并发槽")

    monkeypatch.setattr(remote.time, "sleep", forbid_sleep)

    # 连续失败达到阈值仍立即返回 401（无 sleep），并记录一次阈值告警
    for _ in range(5):
        res = http_request(svc.port, "GET", "/api/v1/health", token=wrong)
        assert_error(res, 401, "unauthorized")
        assert res.headers.get("www-authenticate") == "Bearer"
    assert "鉴权连续失败 5 次" in caplog.text
    assert wrong not in caplog.text
    assert TOKEN not in caplog.text

    # 成功鉴权后重置该 IP 计数
    assert http_request(svc.port, "GET", "/api/v1/health").status == 200
    assert svc.server.note_auth_failure("127.0.0.1") == 1


def test_auth_failure_window_throttled_log_and_oldest_eviction(make_server, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    svc, _ = make_server()
    now = [100.0]
    svc.server._clock = lambda: now[0]

    # 窗口内递增，达到阈值记日志；间隔内节流不重复告警
    counts = [svc.server.note_auth_failure("10.0.0.1") for _ in range(5)]
    assert counts == [1, 2, 3, 4, 5]
    log_count = caplog.text.count("鉴权连续失败")
    assert log_count == 1
    assert svc.server.note_auth_failure("10.0.0.1") == 6
    assert caplog.text.count("鉴权连续失败") == 1
    now[0] += remote.AUTH_FAILURE_LOG_INTERVAL_SEC + 0.1
    assert svc.server.note_auth_failure("10.0.0.1") == 7
    assert caplog.text.count("鉴权连续失败") == 2

    # 超过窗口重新计数
    now[0] += remote.AUTH_FAILURE_WINDOW_SEC + 0.1
    assert svc.server.note_auth_failure("10.0.0.1") == 1

    # 超过上限按最旧失败时间淘汰，不整表清空
    svc2, _ = make_server()
    clock = [0.0]
    svc2.server._clock = lambda: clock[0]
    for i in range(remote.AUTH_FAILURE_MAX_IPS):
        clock[0] += 1.0
        svc2.server.note_auth_failure(f"10.1.{i // 256}.{i % 256}")
    assert len(svc2.server._auth_failures) == remote.AUTH_FAILURE_MAX_IPS
    assert "10.1.0.0" in svc2.server._auth_failures
    clock[0] += 1.0
    svc2.server.note_auth_failure("10.9.9.9")
    assert len(svc2.server._auth_failures) == remote.AUTH_FAILURE_MAX_IPS
    assert "10.1.0.0" not in svc2.server._auth_failures
    assert "10.1.0.1" in svc2.server._auth_failures
    assert "10.9.9.9" in svc2.server._auth_failures


# ---------------------------------------------------------------------------
# GET /status 与摄像头
# ---------------------------------------------------------------------------
def test_status_is_memory_snapshot_and_reflects_modes(server, monkeypatch):
    svc, controller = server
    state = {"mic": True, "spk": False}
    controller._microphone_ready = lambda: state["mic"]
    controller._speaker_ready = lambda: state["spk"]

    def fail_subprocess(*args, **kwargs):
        raise AssertionError("/status 不得启动子进程")

    monkeypatch.setattr(subprocess, "Popen", fail_subprocess)
    monkeypatch.setattr(subprocess, "run", fail_subprocess)
    monkeypatch.setattr(subprocess, "check_output", fail_subprocess)

    res = http_request(svc.port, "GET", "/api/v1/status")
    assert res.status == 200
    assert res.headers.get("cache-control") == "no-store"
    assert res.headers.get("content-type") == "application/json; charset=utf-8"
    data = res.json
    assert set(data) == {
        "online", "mode", "microphoneReady", "cameraReady",
        "speakerReady", "firmwareVersion", "uptimeSeconds", "updatedAt",
    }
    assert data["online"] is True
    assert data["mode"] == "idle"
    assert data["microphoneReady"] is True
    assert data["cameraReady"] is False
    assert data["speakerReady"] is False
    assert data["firmwareVersion"] == SERVICE_VERSION
    assert isinstance(data["uptimeSeconds"], int)
    assert data["uptimeSeconds"] >= 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", data["updatedAt"])
    updated = datetime.strptime(data["updatedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    assert abs((datetime.now(timezone.utc) - updated).total_seconds()) < 30

    for mode in ("listening", "chatting", "reminder", "idle"):
        controller.set_mode(mode)
        data = http_request(svc.port, "GET", "/api/v1/status").json
        assert data["mode"] == mode

    state["mic"] = False
    state["spk"] = True
    data = http_request(svc.port, "GET", "/api/v1/status").json
    assert data["microphoneReady"] is False
    assert data["speakerReady"] is True
    assert data["cameraReady"] is False


def test_health_and_status_share_uptime_source(make_server):
    now = [1000.0]
    controller = RemoteController(
        microphone_ready=lambda: True,
        speaker_ready=lambda: True,
        clock=lambda: now[0],
    )
    svc, _ = make_server(controller)
    now[0] = 1007.8
    health = http_request(svc.port, "GET", "/api/v1/health").json
    status = http_request(svc.port, "GET", "/api/v1/status").json
    assert health["uptimeSeconds"] == 7
    assert status["uptimeSeconds"] == 7
    assert controller.status_snapshot()["uptimeSeconds"] == 7


def test_camera_stream_returns_503_json_without_stream(server):
    svc, _ = server
    res = http_request(svc.port, "GET", "/api/v1/camera/stream")
    assert_error(res, 503, "unavailable")
    assert res.json == {
        "success": False,
        "message": "摄像头未接入",
        "error": {"code": "unavailable", "message": "摄像头未接入"},
    }
    assert res.headers.get("content-type", "").startswith("application/json")
    assert "multipart" not in res.headers.get("content-type", "")


# ---------------------------------------------------------------------------
# POST /commands：请求格式与校验
# ---------------------------------------------------------------------------
def test_commands_content_type_and_content_length_checks(server):
    svc, _ = server
    body = json.dumps({"command": "test_announcement"}).encode("utf-8")

    # Content-Type 非 application/json / 缺失 → 400
    wrong_ct = http_request(
        svc.port, "POST", "/api/v1/commands", body=body,
        headers={"Content-Type": "text/plain"},
    )
    assert_error(wrong_ct, 400, "invalid_request")
    missing_ct = http_request(
        svc.port, "POST", "/api/v1/commands", body=body,
        headers={"Content-Type": ""},
    )
    assert_error(missing_ct, 400, "invalid_request")

    # 带 charset 参数的 application/json 可接受
    ok = http_request(
        svc.port, "POST", "/api/v1/commands", body=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    assert_200(ok)
    assert svc.port > 0

    # 缺/非法 Content-Length → 400
    status, _, raw = raw_post_headers(svc.port, ["Content-Type: application/json"])
    assert status == 400
    assert json.loads(raw)["error"]["code"] == "invalid_request"

    for bad_len in ("abc", "-1"):
        status, _, raw = raw_post_headers(
            svc.port,
            ["Content-Type: application/json", f"Content-Length: {bad_len}"],
        )
        assert status == 400
        assert json.loads(raw)["error"]["code"] == "invalid_request"


def test_payload_limit_is_16kb(server):
    svc, _ = server
    prefix = b'{"command":"test_announcement","params":{"pad":"'
    suffix = b'"}}'
    exact = prefix + b"a" * (16 * 1024 - len(prefix) - len(suffix)) + suffix
    assert len(exact) == 16 * 1024
    ok = http_request(
        svc.port, "POST", "/api/v1/commands", body=exact,
        headers={"Content-Type": "application/json"},
    )
    assert_200(ok)

    status, headers, raw = raw_post_headers(
        svc.port,
        ["Content-Type: application/json", f"Content-Length: {16 * 1024 + 1}"],
    )
    assert status == 413
    assert headers.get("content-type", "").startswith("application/json")
    parsed = json.loads(raw)
    assert parsed["success"] is False
    assert parsed["error"]["code"] == "payload_too_large"
    assert int(headers["content-length"]) == len(raw)


def test_commands_json_shape_validation(server):
    svc, _ = server

    bad_json = http_request(
        svc.port, "POST", "/api/v1/commands", body=b"{bad",
        headers={"Content-Type": "application/json"},
    )
    assert_error(bad_json, 400, "invalid_request")

    for payload in (
        [],
        "string",
        {},
        {"command": 123},
        {"command": "   "},
        {"command": "unknown_command"},
        {"command": "wake_conversation", "params": []},
        {"command": "wake_conversation", "params": "x"},
        {"command": "wake_conversation", "params": None},
    ):
        res = post_command(svc.port, payload)
        assert_error(res, 400, "invalid_request")

    # params 可省略
    res = post_command(svc.port, {"command": "wake_conversation"})
    assert_200(res)


def test_play_reminder_and_test_announcement_validation(server):
    svc, controller = server

    res = post_command(svc.port, {
        "command": "play_reminder",
        "params": {"text": "  该吃药啦  ", "reminderId": "rem-001", "ignored": 1},
    })
    assert_200(res)
    assert controller.poll_command() == {
        "command": COMMAND_PLAY_REMINDER,
        "params": {"text": "该吃药啦", "reminderId": "rem-001"},
    }

    # text 边界：200 字符合法，201 非法；空白/缺失/类型错误均 400
    res = post_command(svc.port, {
        "command": "play_reminder", "params": {"text": "字" * 200},
    })
    assert_200(res)
    assert len(controller.poll_command()["params"]["text"]) == 200

    for params in (
        {},
        {"text": None},
        {"text": 123},
        {"text": ""},
        {"text": "   \t "},
        {"text": "字" * 201},
        {"text": "ok", "reminderId": 5},
        {"text": "ok", "reminderId": "r" * 65},
    ):
        res = post_command(svc.port, {"command": "play_reminder", "params": params})
        assert_error(res, 400, "invalid_request")
    assert controller.poll_command() is None

    # reminderId 64 字符合法
    res = post_command(svc.port, {
        "command": "play_reminder",
        "params": {"text": "ok", "reminderId": "r" * 64},
    })
    assert_200(res)
    controller.poll_command()

    # test_announcement 忽略未知参数
    res = post_command(svc.port, {
        "command": "test_announcement",
        "params": {"text": "忽略我", "foo": [1, 2]},
    })
    assert_200(res)
    assert controller.poll_command() == {
        "command": COMMAND_TEST_ANNOUNCEMENT, "params": {},
    }


def test_play_and_test_return_503_without_speaker(make_server):
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: False,
    )
    svc, _ = make_server(controller)
    for payload in (
        {"command": "play_reminder", "params": {"text": "提醒"}},
        {"command": "test_announcement"},
    ):
        res = post_command(svc.port, payload)
        assert_error(res, 503, "unavailable")
    assert controller.poll_command() is None


# ---------------------------------------------------------------------------
# 忙碌矩阵、队列与 stop 旁路
# ---------------------------------------------------------------------------
MATRIX = {
    ("idle", COMMAND_WAKE): (200, "已开始"),
    ("idle", COMMAND_STOP): (200, "当前无进行中的对话"),
    ("idle", COMMAND_PLAY_REMINDER): (200, "已开始"),
    ("idle", COMMAND_TEST_ANNOUNCEMENT): (200, "已开始"),
    ("listening", COMMAND_WAKE): (200, "已在监听"),
    ("listening", COMMAND_STOP): (200, "当前无进行中的对话"),
    ("listening", COMMAND_PLAY_REMINDER): (409, "busy"),
    ("listening", COMMAND_TEST_ANNOUNCEMENT): (409, "busy"),
    ("chatting", COMMAND_WAKE): (200, "已在对话中"),
    ("chatting", COMMAND_STOP): (200, "已请求停止"),
    ("chatting", COMMAND_PLAY_REMINDER): (409, "busy"),
    ("chatting", COMMAND_TEST_ANNOUNCEMENT): (409, "busy"),
    ("reminder", COMMAND_WAKE): (409, "busy"),
    ("reminder", COMMAND_STOP): (200, "已请求停止"),
    ("reminder", COMMAND_PLAY_REMINDER): (409, "busy"),
    ("reminder", COMMAND_TEST_ANNOUNCEMENT): (409, "busy"),
}


@pytest.mark.parametrize("mode", ["idle", "listening", "chatting", "reminder"])
@pytest.mark.parametrize(
    "command",
    [COMMAND_WAKE, COMMAND_STOP, COMMAND_PLAY_REMINDER, COMMAND_TEST_ANNOUNCEMENT],
)
def test_busy_matrix_over_http(make_server, mode, command):
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True,
    )
    cancel_event = controller.begin_activity(mode)
    svc, _ = make_server(controller)
    payload = {"command": command}
    if command == COMMAND_PLAY_REMINDER:
        payload["params"] = {"text": "吃药提醒"}

    res = post_command(svc.port, payload)
    expected_status, expected_message = MATRIX[(mode, command)]
    if expected_status == 200:
        assert_200(res, expected_message)
    else:
        assert_error(res, 409, "busy")

    item = controller.poll_command()
    if mode == "idle" and command != COMMAND_STOP:
        assert item is not None
        assert item["command"] == command
    else:
        assert item is None

    if command == COMMAND_STOP and mode in ("chatting", "reminder"):
        assert cancel_event.is_set()
    elif command == COMMAND_STOP:
        assert not cancel_event.is_set()
    else:
        assert not cancel_event.is_set()


def test_mic_mode_play_and_test_409_even_without_speaker(make_server):
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: False,
    )
    controller.set_mode("listening")
    svc, _ = make_server(controller)
    for payload in (
        {"command": "play_reminder", "params": {"text": "提醒"}},
        {"command": "test_announcement"},
    ):
        res = post_command(svc.port, payload)
        assert_error(res, 409, "busy")


def test_queue_maxsize_one_rejects_new_enqueue_commands(server):
    svc, controller = server
    assert_200(post_command(svc.port, {"command": "wake_conversation"}))
    # 在途未消费：其余入队命令均 409 busy
    assert_error(
        post_command(svc.port, {"command": "wake_conversation"}), 409, "busy"
    )
    assert_error(
        post_command(svc.port, {"command": "test_announcement"}), 409, "busy"
    )
    assert_error(
        post_command(svc.port, {
            "command": "play_reminder", "params": {"text": "提醒"},
        }),
        409, "busy",
    )
    # stop 走旁路，不受队列占用影响，且 idle 下幂等 200
    stop_res = post_command(svc.port, {"command": "stop_conversation"})
    assert_200(stop_res, "当前无进行中的对话")
    assert controller.poll_command()["command"] == COMMAND_WAKE
    assert controller.poll_command() is None


def test_stop_bypasses_full_queue_in_chatting_and_reminder(server):
    svc, controller = server
    # chatting + 队列中仍有在途命令：stop 仍 200 并置位取消事件
    assert_200(post_command(svc.port, {"command": "wake_conversation"}))
    cancel_event = controller.begin_activity("chatting")
    res = post_command(svc.port, {"command": "stop_conversation"})
    assert_200(res, "已请求停止")
    assert cancel_event.is_set()
    controller.set_mode("idle")
    assert controller.poll_command()["command"] == COMMAND_WAKE

    # reminder + 队列中仍有在途命令：stop 仍 200 并置位取消事件
    assert_200(post_command(svc.port, {"command": "test_announcement"}))
    cancel_event = controller.begin_activity("reminder")
    res = post_command(svc.port, {"command": "stop_conversation"})
    assert_200(res, "已请求停止")
    assert cancel_event.is_set()
    controller.set_mode("idle")
    assert controller.poll_command()["command"] == COMMAND_TEST_ANNOUNCEMENT


def test_wake_in_chatting_is_idempotent_and_does_not_cancel(server):
    svc, controller = server
    cancel_event = controller.begin_activity("chatting")
    res = post_command(svc.port, {"command": "wake_conversation"})
    assert_200(res, "已在对话中")
    assert not cancel_event.is_set()
    assert controller.poll_command() is None


def test_dispatch_command_raises_for_unknown_command():
    controller = RemoteController()
    with pytest.raises(RemoteApiError) as exc:
        controller.dispatch_command("nope", {})
    assert exc.value.status == 400
    assert exc.value.code == "invalid_request"


@pytest.mark.parametrize(
    "mode, speaker_ready, payload, expected_status, expected_code",
    [
        # 400（参数校验）优先于 409/503
        ("chatting", True, {"command": "play_reminder", "params": {}}, 400, "invalid_request"),
        ("listening", True, {"command": "play_reminder", "params": {"text": "   "}}, 400, "invalid_request"),
        ("idle", False, {"command": "play_reminder", "params": {"text": "字" * 201}}, 400, "invalid_request"),
        ("chatting", True, {"command": "unknown_cmd"}, 400, "invalid_request"),
        # 409（忙碌）优先于 503（无 speaker）
        ("chatting", True, {"command": "play_reminder", "params": {"text": "提醒"}}, 409, "busy"),
        ("reminder", False, {"command": "test_announcement"}, 409, "busy"),
        ("listening", False, {"command": "play_reminder", "params": {"text": "提醒"}}, 409, "busy"),
        # idle 下无 speaker → 503
        ("idle", False, {"command": "test_announcement"}, 503, "unavailable"),
        ("idle", False, {"command": "play_reminder", "params": {"text": "提醒"}}, 503, "unavailable"),
    ],
)
def test_command_validation_priority(make_server, mode, speaker_ready, payload,
                                     expected_status, expected_code):
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: speaker_ready,
    )
    controller.set_mode(mode)
    svc, _ = make_server(controller)
    res = post_command(svc.port, payload)
    if expected_status == 409:
        assert_error(res, 409, "busy")
    elif expected_status == 503:
        assert_error(res, 503, "unavailable")
    else:
        assert_error(res, expected_status, expected_code)
    assert controller.poll_command() is None


def test_route_priority_before_body_validation(server, make_server):
    svc, _ = server
    # 未授权优先级已在其他用例覆盖；404/405 优先于 Content-Length/Content-Type 校验
    res = http_request(
        svc.port, "GET", "/api/v1/not-exist",
        headers={"Content-Length": "99999"},
    )
    assert_error(res, 404, "not_found")
    res = http_request(
        svc.port, "PUT", "/api/v1/health",
        headers={"Content-Length": "99999"},
    )
    assert_error(res, 405, "method_not_allowed")
    assert res.headers.get("allow") == "GET"

    # Content-Length 校验仅限 POST /commands；GET /status 带 Content-Length 正常 200
    res = http_request(
        svc.port, "GET", "/api/v1/status",
        headers={"Content-Length": "99999"},
    )
    assert res.status == 200

    # Content-Type 按 MIME 匹配（大小写不敏感、允许参数）
    svc2, _ = make_server()
    res = http_request(
        svc2.port, "POST", "/api/v1/commands",
        body=b'{"command":"test_announcement"}',
        headers={"Content-Type": "Application/JSON; charset=utf-8"},
    )
    assert_200(res)


def test_speaker_ready_callback_runs_outside_lock(make_server):
    controller = RemoteController()
    observed_modes: list[str] = []

    def speaker_ready():
        # 若在持有 self._lock 时调用，此处获取同一把不可重入锁会死锁
        observed_modes.append(controller.mode)
        return True

    controller._speaker_ready = speaker_ready
    svc, _ = make_server(controller)
    res = post_command(svc.port, {"command": "test_announcement"})
    assert_200(res)
    assert observed_modes == ["idle"]


def test_begin_activity_discard_pending_drops_queued_commands():
    controller = RemoteController(speaker_ready=lambda: True)
    assert controller.dispatch_command(COMMAND_WAKE, {}) == "已开始"
    controller.begin_activity("chatting", discard_pending=True)
    # 切回 idle 后队列也已为空：被丢弃而非残留
    controller.set_mode("idle")
    assert controller.poll_command() is None


def test_poll_command_discards_expired_commands(caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    now = [100.0]
    controller = RemoteController(
        speaker_ready=lambda: True, clock=lambda: now[0],
    )
    assert controller.dispatch_command(COMMAND_WAKE, {}) == "已开始"
    now[0] += remote.COMMAND_TTL_SEC + 0.1
    assert controller.poll_command() is None
    assert "过期" in caplog.text


def test_poll_command_discards_commands_when_mode_not_idle(caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    controller = RemoteController(speaker_ready=lambda: True)
    assert controller.dispatch_command(COMMAND_WAKE, {}) == "已开始"
    controller.set_mode("chatting")
    assert controller.poll_command() is None
    assert "非 idle" in caplog.text
    # 队列已清空：切回 idle 也不会再执行
    controller.set_mode("idle")
    assert controller.poll_command() is None


# ---------------------------------------------------------------------------
# 500 与异常隔离
# ---------------------------------------------------------------------------
class BrokenStatusController(RemoteController):
    def status_snapshot(self):
        raise RuntimeError("status boom")


class BrokenDispatchController(RemoteController):
    def dispatch_command(self, command, params):
        raise RuntimeError("dispatch boom")


def test_unexpected_exception_returns_500_json_and_server_survives(make_server):
    svc, _ = make_server(BrokenStatusController(speaker_ready=lambda: True))
    res = http_request(svc.port, "GET", "/api/v1/status")
    assert_error(res, 500, "internal")
    assert "boom" not in res.raw.decode("utf-8")
    # 服务仍可用
    assert http_request(svc.port, "GET", "/api/v1/health").status == 200

    svc2, _ = make_server(BrokenDispatchController(speaker_ready=lambda: True))
    res2 = post_command(svc2.port, {"command": "test_announcement"})
    assert_error(res2, 500, "internal")
    assert http_request(svc2.port, "GET", "/api/v1/health").status == 200


# ---------------------------------------------------------------------------
# 配置读取与服务生命周期
# ---------------------------------------------------------------------------
def test_load_remote_config_trims_and_parses_env(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")

    cfg = load_remote_config({remote.TOKEN_ENV: f"  {TOKEN}  "})
    assert cfg is not None
    assert cfg.token == TOKEN
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 8080
    assert cfg.camera_device is None
    assert TOKEN not in repr(cfg)

    cfg = load_remote_config({
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: " 127.0.0.1 ",
        remote.PORT_ENV: " 9090 ",
        remote.CAMERA_DEVICE_ENV: "/dev/video0",
    })
    assert (cfg.host, cfg.port, cfg.camera_device) == ("127.0.0.1", 9090, "/dev/video0")

    cfg0 = load_remote_config({remote.TOKEN_ENV: TOKEN, remote.PORT_ENV: "0"})
    assert cfg0.port == 0


def test_load_remote_config_rejects_missing_or_invalid(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    for env in ({}, {remote.TOKEN_ENV: ""}, {remote.TOKEN_ENV: "   \t"}):
        assert load_remote_config(env) is None
    assert remote.TOKEN_ENV in caplog.text

    for bad_port in ("abc", "-1", "65536"):
        assert load_remote_config({
            remote.TOKEN_ENV: TOKEN, remote.PORT_ENV: bad_port,
        }) is None


def test_load_remote_config_short_token_warns_without_leaking(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    short_token = "abc123"
    cfg = load_remote_config({remote.TOKEN_ENV: short_token})
    assert cfg is not None
    assert cfg.token == short_token
    assert "不足" in caplog.text
    assert short_token not in caplog.text
    assert TOKEN not in caplog.text


def test_start_remote_service_with_env_and_lifecycle(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    controller = RemoteController(
        microphone_ready=lambda: True, speaker_ready=lambda: True,
    )
    svc = start_remote_service(controller, environ={
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: "127.0.0.1",
        remote.PORT_ENV: "0",
    })
    assert svc is not None
    try:
        assert svc.port > 0
        thread = next(
            t for t in threading.enumerate() if t.name == "xiaoyao-remote-http"
        )
        assert thread.daemon is True
        res = http_request(svc.port, "GET", "/api/v1/health")
        assert res.status == 200
        assert "明文 HTTP" in caplog.text
        assert "仅限可信局域网" in caplog.text
        assert TOKEN not in caplog.text
        # 重复 start 幂等
        svc.start()
    finally:
        svc.shutdown()
        svc.server_close()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    # 重复关闭安全
    svc.shutdown()
    svc.server_close()


def test_start_remote_service_returns_none_when_token_missing(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    controller = RemoteController()
    assert start_remote_service(controller, environ={}) is None
    assert remote.TOKEN_ENV in caplog.text


def test_start_remote_service_returns_none_on_bind_failure(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")

    class FailingService:
        def __init__(self, *args, **kwargs):
            raise OSError("address already in use")

    monkeypatch.setattr(remote, "RemoteService", FailingService)
    controller = RemoteController()
    svc = start_remote_service(controller, environ={
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: "127.0.0.1",
        remote.PORT_ENV: "8080",
    })
    assert svc is None
    assert "继续运行" in caplog.text
    assert TOKEN not in caplog.text


def test_remote_service_stop_before_start_is_safe():
    controller = RemoteController()
    svc = RemoteService(controller, token=TOKEN, host="127.0.0.1", port=0)
    svc.stop()
    svc.stop()


# ---------------------------------------------------------------------------
# main.py：模式、静默停止、播报回落、仅 wake/mic 启动服务与 close 生命周期
# ---------------------------------------------------------------------------
class RecordingSpeaker:
    def __init__(self, *, mode_provider=None, on_speak=None):
        self.spoken: list[str] = []
        self.mode_during_speak: list[str | None] = []
        self.stop_events: list = []
        self._mode_provider = mode_provider or (lambda: None)
        self._on_speak = on_speak

    def available(self) -> bool:
        return True

    def speak(self, text: str, stop_event=None) -> bool:
        self.spoken.append(text)
        self.stop_events.append(stop_event)
        self.mode_during_speak.append(self._mode_provider())
        if self._on_speak is not None:
            self._on_speak(text, stop_event)
        return True


class StopOnceRecognizer:
    """listen 时置位 stop_event 并返回 None，模拟远程 stop 取消监听。"""

    def __init__(self, mode_provider=None):
        self._mode_provider = mode_provider or (lambda: None)
        self.modes_seen: list[str | None] = []

    def listen(self, max_wait_sec=10, stop_event=None):
        self.modes_seen.append(self._mode_provider())
        if stop_event is not None:
            stop_event.set()
        return None


def test_chat_loop_stop_event_exits_silently_without_farewell():
    controller = RemoteController()
    stop_event = controller.begin_activity("chatting")
    speaker = RecordingSpeaker(mode_provider=lambda: controller.mode)
    recognizer = StopOnceRecognizer(mode_provider=lambda: controller.mode)

    result = main._chat_loop(
        brain=SimpleNamespace(),
        speaker=speaker,
        recognizer=recognizer,
        history=[],
        wake_mode=True,
        stop_event=stop_event,
    )
    assert result == "stopped"
    assert recognizer.modes_seen == ["chatting"]
    assert speaker.spoken == []  # 静默退出，不播报告别语


def test_remote_wake_chat_clears_mode_and_returns_idle_on_stop():
    controller = RemoteController()
    speaker = RecordingSpeaker(mode_provider=lambda: controller.mode)
    recognizer = StopOnceRecognizer(mode_provider=lambda: controller.mode)
    history = [("旧问题", "旧回答")]

    result = main._remote_wake_chat(
        brain=SimpleNamespace(),
        speaker=speaker,
        recognizer=recognizer,
        history=history,
        controller=controller,
    )
    assert result == "stopped"
    assert controller.mode == "idle"
    assert speaker.spoken == ["我在呢，想聊点什么？"]
    assert history == [("旧问题", "旧回答")]  # 不重置历史


def test_remote_wake_chat_cancels_during_greeting():
    controller = RemoteController()
    speaker = RecordingSpeaker(
        mode_provider=lambda: controller.mode,
        on_speak=lambda text, ev: ev.set() if ev is not None else None,
    )
    recognizer = StopOnceRecognizer(mode_provider=lambda: controller.mode)
    result = main._remote_wake_chat(
        brain=SimpleNamespace(),
        speaker=speaker,
        recognizer=recognizer,
        history=[],
        controller=controller,
    )
    assert result == "stopped"
    assert recognizer.modes_seen == []  # 问候语被取消后不再进入 listen
    assert controller.mode == "idle"


def test_play_remote_announcement_sets_reminder_mode_and_restores(caplog):
    caplog.set_level(logging.INFO, logger="companion.main")
    controller = RemoteController()
    controller.set_mode("idle")
    speaker = RecordingSpeaker(mode_provider=lambda: controller.mode)

    main._play_remote_announcement(
        {"command": COMMAND_PLAY_REMINDER,
         "params": {"text": "该吃药啦", "reminderId": "rem-9"}},
        speaker=speaker,
        controller=controller,
    )
    assert controller.mode == "idle"
    assert speaker.spoken == ["该吃药啦"]
    assert speaker.mode_during_speak == ["reminder"]
    assert speaker.stop_events[0] is not None
    assert "rem-9" in caplog.text

    speaker2 = RecordingSpeaker(mode_provider=lambda: controller.mode)
    main._play_remote_announcement(
        {"command": COMMAND_TEST_ANNOUNCEMENT, "params": {}},
        speaker=speaker2,
        controller=controller,
    )
    assert speaker2.spoken == [main.TEST_ANNOUNCEMENT_TEXT]
    assert speaker2.mode_during_speak == ["reminder"]
    assert controller.mode == "idle"


def test_build_remote_controller_readiness_callbacks():
    class FakeRec:
        def __init__(self):
            self.avail = True
            self.model = True

        def available(self):
            return self.avail

        def model_ready(self):
            return self.model

    rec = FakeRec()
    speaker = RecordingSpeaker()
    controller = main._build_remote_controller(rec, speaker, "idle")
    snap = controller.status_snapshot()
    assert snap["microphoneReady"] is True
    assert snap["speakerReady"] is True
    assert snap["cameraReady"] is False

    rec.avail = False
    assert controller.status_snapshot()["microphoneReady"] is False
    rec.avail = True
    rec.model = False
    assert controller.status_snapshot()["microphoneReady"] is False

    # --no-voice：speaker=None → speakerReady=False
    controller_no_voice = main._build_remote_controller(rec, None, "idle")
    assert controller_no_voice.status_snapshot()["speakerReady"] is False


def test_play_remote_announcement_discards_pending_queue_on_entry():
    controller = RemoteController(speaker_ready=lambda: True)
    # 模拟 poll_command 取出后、进入 reminder 前的微秒窗口内又入队一条命令
    assert controller.dispatch_command(COMMAND_TEST_ANNOUNCEMENT, {}) == "已开始"
    speaker = RecordingSpeaker(mode_provider=lambda: controller.mode)
    main._play_remote_announcement(
        {"command": COMMAND_TEST_ANNOUNCEMENT, "params": {}},
        speaker=speaker,
        controller=controller,
    )
    assert speaker.spoken == [main.TEST_ANNOUNCEMENT_TEXT]
    assert speaker.mode_during_speak == ["reminder"]
    assert controller.mode == "idle"
    assert controller.poll_command() is None  # 残留命令已随进入 reminder 被丢弃


def test_play_remote_announcement_stop_cancels_and_restores_mode():
    controller = RemoteController()
    stop_events_seen = []

    def stop_during_speak(text, ev):
        stop_events_seen.append(ev)
        controller.dispatch_command(COMMAND_STOP, {})
        assert ev.is_set()

    speaker = RecordingSpeaker(
        mode_provider=lambda: controller.mode, on_speak=stop_during_speak,
    )
    main._play_remote_announcement(
        {"command": COMMAND_PLAY_REMINDER, "params": {"text": "提醒"}},
        speaker=speaker,
        controller=controller,
    )
    assert len(stop_events_seen) == 1
    assert controller.mode == "idle"


class FakeBrain:
    def __init__(self, *args, **kwargs):
        self.api_key = ""

    def reply(self, text, history=None):
        return "回复", "online"


class FakeRemoteService:
    def __init__(self):
        self.shutdown_calls = 0
        self.close_calls = 0

    def shutdown(self):
        self.shutdown_calls += 1

    def server_close(self):
        self.close_calls += 1


class FakeWaker:
    def __init__(self, *args, **kwargs):
        self.opened = False
        self.closed = False
        self.clear_calls = 0
        self.wait_calls = 0
        self.clear_first_values: list[bool] = []
        self.wait_behaviour = None

    def open(self):
        self.opened = True

    def close(self):
        self.closed = True

    def clear_wake(self):
        self.clear_calls += 1

    def wait_for_wake(self, timeout=None, clear_first=True):
        self.wait_calls += 1
        self.clear_first_values.append(clear_first)
        if self.wait_behaviour is not None:
            return self.wait_behaviour(self.wait_calls)
        raise KeyboardInterrupt


class InterruptRecognizer:
    def __init__(self, *args, **kwargs):
        self.modes_seen: list[str | None] = []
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


class FakeSpeakerForRun:
    def __init__(self, *args, **kwargs):
        self.spoken = []

    def available(self):
        return True

    def speak(self, text, stop_event=None):
        self.spoken.append(text)
        return True


def test_run_starts_remote_only_in_wake_and_mic_and_closes_resources(monkeypatch):
    started: list[tuple[RemoteController, FakeRemoteService]] = []

    def fake_start(controller, environ=None):
        svc = FakeRemoteService()
        started.append((controller, svc))
        return svc

    monkeypatch.setattr(main.remote, "start_remote_service", fake_start)
    monkeypatch.setattr(main, "ChatBrain", FakeBrain)
    monkeypatch.setattr(main, "Speaker", FakeSpeakerForRun)
    monkeypatch.setattr(main, "SpeechRecognizer", InterruptRecognizer)

    wakers: list[FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = FakeWaker()
        wakers.append(w)
        return w

    monkeypatch.setattr(main, "WakeListener", make_waker)

    # --wake：启动 remote → KeyboardInterrupt → finally 关闭 remote 与 waker
    main.run(voice=True, mic=False, wake=True)
    assert len(started) == 1
    controller, svc = started[0]
    assert controller.mode == "idle"
    assert svc.shutdown_calls == 1
    assert svc.close_calls == 1
    assert len(wakers) == 1
    assert wakers[0].opened and wakers[0].closed

    # --mic：initial mode=listening，同样关闭 remote
    started.clear()
    main.run(voice=True, mic=True, wake=False)
    assert len(started) == 1
    controller, svc = started[0]
    assert controller.mode == "listening"
    assert svc.shutdown_calls == 1
    assert svc.close_calls == 1

    # 文字模式：不启动远程服务
    started.clear()
    monkeypatch.setattr(main, "_text_loop", lambda brain, speaker, history: None)
    main.run(voice=False, mic=False, wake=False)
    assert started == []


def test_run_wake_loop_consumes_queued_wake_command(monkeypatch):
    started: list[tuple[RemoteController, FakeRemoteService]] = []
    recognizer_holder = {}

    def fake_start(controller, environ=None):
        svc = FakeRemoteService()
        # 模拟 HTTP 线程在 idle 时已受理 wake_conversation
        assert controller.dispatch_command(COMMAND_WAKE, {}) == "已开始"
        started.append((controller, svc))
        return svc

    monkeypatch.setattr(main.remote, "start_remote_service", fake_start)
    monkeypatch.setattr(main, "ChatBrain", FakeBrain)
    speakers: list[FakeSpeakerForRun] = []

    def make_speaker(*args, **kwargs):
        s = FakeSpeakerForRun()
        speakers.append(s)
        return s

    monkeypatch.setattr(main, "Speaker", make_speaker)

    def make_recognizer(*args, **kwargs):
        r = InterruptRecognizer()
        r.mode_provider = lambda: started[0][0].mode
        recognizer_holder["rec"] = r
        return r

    monkeypatch.setattr(main, "SpeechRecognizer", make_recognizer)

    wakers: list[FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = FakeWaker()
        w.wait_behaviour = lambda n: None  # 首轮超时返回，让主循环轮询命令队列
        wakers.append(w)
        return w

    monkeypatch.setattr(main, "WakeListener", make_waker)

    main.run(voice=True, mic=False, wake=True)
    controller, svc = started[0]
    # 主循环以 clear_first=False 轮询；进入前与退出后各显式清理一次
    assert wakers[0].clear_first_values == [False]
    assert wakers[0].clear_calls == 2
    assert recognizer_holder["rec"].modes_seen == ["chatting"]
    assert speakers[0].spoken == ["我在呢，想聊点什么？"]
    assert controller.mode == "idle"  # 异常退出后恢复 idle
    assert svc.shutdown_calls == 1 and svc.close_calls == 1
    assert wakers[0].closed


def test_run_wake_hardware_wake_discards_pending_queued_command(monkeypatch):
    started: list[tuple[RemoteController, FakeRemoteService]] = []
    speaker_holder = {}

    def fake_start(controller, environ=None):
        svc = FakeRemoteService()
        # 模拟远程 play_reminder 已受理但尚未被消费时，硬件唤醒同时到来
        assert controller.dispatch_command(
            COMMAND_PLAY_REMINDER, {"text": "不应播放的旧提醒"}
        ) == "已开始"
        started.append((controller, svc))
        return svc

    monkeypatch.setattr(main.remote, "start_remote_service", fake_start)
    monkeypatch.setattr(main, "ChatBrain", FakeBrain)
    monkeypatch.setattr(main, "SpeechRecognizer", InterruptRecognizer)

    def make_speaker(*args, **kwargs):
        s = FakeSpeakerForRun()
        speaker_holder["spk"] = s
        return s

    monkeypatch.setattr(main, "Speaker", make_speaker)

    wakers: list[FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = FakeWaker()
        w.wait_behaviour = lambda n: {"keyword": "xiao3 yao4"}  # 立即硬件唤醒
        wakers.append(w)
        return w

    monkeypatch.setattr(main, "WakeListener", make_waker)

    main.run(voice=True, mic=False, wake=True)
    controller, svc = started[0]
    assert speaker_holder["spk"].spoken == ["我在呢，想聊点什么？"]
    assert controller.mode == "idle"
    # 进入对话时已丢弃残留的 play_reminder 命令，未执行旧提醒
    assert controller.poll_command() is None
    assert wakers[0].clear_first_values == [False]
    assert wakers[0].clear_calls == 2
    assert svc.shutdown_calls == 1 and svc.close_calls == 1
    assert wakers[0].closed


def test_run_wake_closes_waker_even_when_remote_shutdown_raises(monkeypatch):
    class BoomService(FakeRemoteService):
        def shutdown(self):
            raise RuntimeError("shutdown boom")

    monkeypatch.setattr(
        main.remote, "start_remote_service",
        lambda controller, environ=None: BoomService(),
    )
    monkeypatch.setattr(main, "ChatBrain", FakeBrain)
    monkeypatch.setattr(main, "Speaker", FakeSpeakerForRun)
    monkeypatch.setattr(main, "SpeechRecognizer", InterruptRecognizer)
    wakers: list[FakeWaker] = []

    def make_waker(*args, **kwargs):
        w = FakeWaker()
        wakers.append(w)
        return w

    monkeypatch.setattr(main, "WakeListener", make_waker)

    main.run(voice=True, mic=False, wake=True)
    assert wakers[0].opened
    assert wakers[0].closed


def test_run_wake_loop_plays_reminder_and_restores_idle(monkeypatch):
    started: list[tuple[RemoteController, FakeRemoteService]] = []
    speaker_holder = {}

    class ModeSpeaker(FakeSpeakerForRun):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.modes = []

        def speak(self, text, stop_event=None):
            self.modes.append(started[0][0].mode)
            return super().speak(text, stop_event)

    def fake_start(controller, environ=None):
        svc = FakeRemoteService()
        assert controller.dispatch_command(
            COMMAND_PLAY_REMINDER, {"text": "该吃药了", "reminderId": "r-1"}
        ) == "已开始"
        started.append((controller, svc))
        return svc

    monkeypatch.setattr(main.remote, "start_remote_service", fake_start)
    monkeypatch.setattr(main, "ChatBrain", FakeBrain)
    monkeypatch.setattr(main, "SpeechRecognizer", InterruptRecognizer)

    def make_speaker(*args, **kwargs):
        s = ModeSpeaker()
        speaker_holder["spk"] = s
        return s

    monkeypatch.setattr(main, "Speaker", make_speaker)

    class WakeThenInterrupt(FakeWaker):
        def wait_for_wake(self, timeout=None, clear_first=True):
            self.wait_calls += 1
            self.clear_first_values.append(clear_first)
            if self.wait_calls == 1:
                return None  # 先轮询队列执行播报
            raise KeyboardInterrupt

    monkeypatch.setattr(main, "WakeListener", WakeThenInterrupt)

    main.run(voice=True, mic=False, wake=True)
    controller, svc = started[0]
    assert speaker_holder["spk"].spoken == ["该吃药了"]
    assert speaker_holder["spk"].modes == ["reminder"]
    assert controller.mode == "idle"  # 播报结束回落到播放前状态
    assert svc.shutdown_calls == 1 and svc.close_calls == 1
