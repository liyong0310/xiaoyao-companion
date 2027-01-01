"""远程关机（契约 v1.3 shutdown_device）离线单元测试（绝不真正执行关机命令）。

覆盖：403 未启用（统一错误体）、400 非空 params、任意 mode 200 且先停止活动、
先响应后延迟 2 秒调用执行器、关机中窗口全部命令 409「设备正在关机」、
并发 shutdown 原子抢占、执行失败/调度失败恢复可服务状态并记日志（不含 token）、
鉴权 401 优先、方法选择（auto 会话/XDG_RUNTIME_DIR/总线探测与显式方式）、
执行器 argv/shell=False/超时/失败日志、配置与启动日志。
"""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import logging
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from companion import remote, shutdown
from companion.remote import (
    COMMAND_PLAY_REMINDER,
    COMMAND_SHUTDOWN,
    COMMAND_STOP,
    COMMAND_TEST_ANNOUNCEMENT,
    COMMAND_WAKE,
    RemoteApiError,
    RemoteController,
    RemoteService,
    load_remote_config,
    start_remote_service,
)

TOKEN = "test-token-0123456789abcdef"
OTHER_TOKEN = "another-secret-token-9876543210"


# ---------------------------------------------------------------------------
# 测试工具
# ---------------------------------------------------------------------------
class HttpResult:
    def __init__(self, status: int, headers: dict, raw: bytes):
        self.status = status
        self.headers = headers
        self.raw = raw
        try:
            self.json = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            self.json = None


def http_request(port: int, method: str, path: str, *, json_body=None,
                 headers: dict | None = None, token: str | None = TOKEN) -> HttpResult:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    hdrs = {}
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    body = None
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
        )
    finally:
        conn.close()


def post_command(port: int, payload: dict, *, token: str | None = TOKEN) -> HttpResult:
    return http_request(port, "POST", "/api/v1/commands", json_body=payload, token=token)


def assert_error(res: HttpResult, status: int, code: str, message: str | None = None) -> None:
    assert res.status == status
    assert res.json is not None
    assert res.json["success"] is False
    assert res.json["error"]["code"] == code
    assert res.json["error"]["message"] == res.json["message"]
    assert isinstance(res.json["message"], str) and res.json["message"]
    if message is not None:
        assert res.json["message"] == message
    assert res.headers.get("content-type", "").startswith("application/json")
    assert "access-control-allow-origin" not in res.headers
    assert int(res.headers["content-length"]) == len(res.raw)


def wait_for(predicate, *, timeout: float = 2.0, interval: float = 0.005) -> bool:
    """轮询等待条件成立（HTTP 线程在 flush 响应后才调用调度器）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class FakeScheduler:
    """记录延迟与回调；默认不执行回调，由测试手动触发。"""

    def __init__(self, *, fail: bool = False):
        self.calls: list[tuple[float, object]] = []
        self.fail = fail

    def __call__(self, delay, callback):
        if self.fail:
            raise RuntimeError("scheduler boom")
        self.calls.append((delay, callback))

    def run_last(self) -> None:
        _delay, callback = self.calls[-1]
        callback()


class FakeExecutor:
    def __init__(self, results=None, *, exc: BaseException | None = None):
        self.results = list(results) if results is not None else [True]
        self.exc = exc
        self.calls = 0

    def __call__(self) -> bool:
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        if self.results:
            return self.results.pop(0)
        return True


@pytest.fixture
def make_server():
    services: list[RemoteService] = []

    def _make(controller: RemoteController) -> RemoteService:
        svc = RemoteService(controller, token=TOKEN, host="127.0.0.1", port=0)
        svc.start()
        services.append(svc)
        return svc

    yield _make
    for svc in services:
        svc.stop()


def make_controller(mode: str = "idle", *, allow: bool = True,
                    executor: FakeExecutor | None = None,
                    scheduler: FakeScheduler | None = None):
    executor = executor if executor is not None else FakeExecutor()
    scheduler = scheduler if scheduler is not None else FakeScheduler()
    controller = RemoteController(
        microphone_ready=lambda: True,
        speaker_ready=lambda: True,
        allow_remote_shutdown=allow,
        shutdown_executor=executor,
        shutdown_scheduler=scheduler,
    )
    cancel_event = controller.begin_activity(mode)
    return controller, executor, scheduler, cancel_event


# ---------------------------------------------------------------------------
# 403 未启用 / 400 参数 / 401 鉴权优先
# ---------------------------------------------------------------------------
def test_shutdown_disabled_returns_403_unified_body(make_server):
    controller, executor, scheduler, cancel_event = make_controller(
        "idle", allow=False
    )
    svc = make_server(controller)
    res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
    assert_error(res, 403, "forbidden", "远程关机未启用")
    assert res.json == {
        "success": False,
        "message": "远程关机未启用",
        "error": {"code": "forbidden", "message": "远程关机未启用"},
    }
    assert scheduler.calls == []
    assert executor.calls == 0
    assert not cancel_event.is_set()

    # 非空闲模式下同样优先 403，且不取消当前活动
    for mode in ("listening", "chatting", "reminder"):
        controller, executor, scheduler, cancel_event = make_controller(
            mode, allow=False
        )
        svc = make_server(controller)
        res = post_command(svc.port, {"command": COMMAND_SHUTDOWN, "params": {}})
        assert_error(res, 403, "forbidden", "远程关机未启用")
        assert scheduler.calls == []
        assert executor.calls == 0
        assert not cancel_event.is_set()


def test_shutdown_disabled_direct_dispatch_raises_forbidden():
    controller = RemoteController(
        allow_remote_shutdown=False,
        shutdown_executor=FakeExecutor(),
        shutdown_scheduler=FakeScheduler(),
    )
    with pytest.raises(RemoteApiError) as exc:
        controller.dispatch_command(COMMAND_SHUTDOWN, {})
    assert exc.value.status == 403
    assert exc.value.code == "forbidden"
    assert exc.value.message == "远程关机未启用"


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize(
    "params",
    [
        {"foo": 1},
        {"text": ""},
        {"force": True},
        {"a": None},
    ],
)
def test_shutdown_non_empty_params_400_before_403(make_server, allow, params):
    controller, executor, scheduler, _ = make_controller("idle", allow=allow)
    svc = make_server(controller)
    res = post_command(
        svc.port, {"command": COMMAND_SHUTDOWN, "params": params}
    )
    assert_error(res, 400, "invalid_request")
    assert scheduler.calls == []
    assert executor.calls == 0


def test_shutdown_empty_or_omitted_params_accepted(make_server):
    for payload in (
        {"command": COMMAND_SHUTDOWN},
        {"command": COMMAND_SHUTDOWN, "params": {}},
    ):
        controller, executor, scheduler, _ = make_controller("idle", allow=True)
        svc = make_server(controller)
        res = post_command(svc.port, payload)
        assert res.status == 200
        assert res.json == {"success": True, "message": "设备将在 2 秒后关机"}
        assert wait_for(lambda: len(scheduler.calls) == 1)
        assert executor.calls == 0


@pytest.mark.parametrize(
    "token, payload",
    [
        (None, {"command": COMMAND_SHUTDOWN}),
        ("wrong-token", {"command": COMMAND_SHUTDOWN}),
        (None, {"command": COMMAND_SHUTDOWN, "params": {"bad": 1}}),
        ("wrong-token", {"command": "unknown_command"}),
    ],
)
def test_auth_401_has_priority_over_400_403_and_window(
    make_server, token, payload
):
    controller, executor, scheduler, _ = make_controller("idle", allow=False)
    svc = make_server(controller)
    res = post_command(svc.port, payload, token=token)
    assert_error(res, 401, "unauthorized")
    assert res.headers.get("www-authenticate") == "Bearer"
    assert scheduler.calls == []
    assert executor.calls == 0


# ---------------------------------------------------------------------------
# 任意 mode 200、先停止活动、响应先于执行
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["idle", "listening", "chatting", "reminder"])
def test_shutdown_allowed_in_all_modes_and_stops_activity(make_server, mode):
    controller, executor, scheduler, cancel_event = make_controller(mode, allow=True)
    svc = make_server(controller)
    res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
    assert res.status == 200
    assert res.json == {"success": True, "message": "设备将在 2 秒后关机"}
    assert res.headers.get("cache-control") == "no-store"
    assert res.headers.get("content-type", "").startswith("application/json")
    assert int(res.headers["content-length"]) == len(res.raw)
    assert "access-control-allow-origin" not in res.headers

    # 先走 stop 旁路：chatting/reminder 取消当前监听/播报
    assert cancel_event.is_set() is (mode in ("chatting", "reminder"))
    # 尚未真正执行关机：响应发出后调度器记录一次，延迟固定 2 秒
    assert executor.calls == 0
    assert wait_for(lambda: len(scheduler.calls) == 1)
    delay, callback = scheduler.calls[0]
    assert delay == remote.SHUTDOWN_DELAY_SEC == 2.0
    assert callable(callback)
    # 关机中 /status 与 /health 仍正常（不新增字段、不进入错误状态）
    status = http_request(svc.port, "GET", "/api/v1/status")
    assert status.status == 200
    assert status.json["online"] is True
    assert status.json["mode"] in remote.VALID_MODES
    assert set(status.json) == {
        "online", "mode", "microphoneReady", "cameraReady",
        "speakerReady", "firmwareVersion", "uptimeSeconds", "updatedAt",
    }
    assert http_request(svc.port, "GET", "/api/v1/health").status == 200


def test_shutdown_discards_pending_queue_before_execution(make_server):
    controller, executor, scheduler, _ = make_controller("idle", allow=True)
    svc = make_server(controller)
    # 先入队一条 wake_conversation，再立即发 shutdown
    assert post_command(svc.port, {"command": COMMAND_WAKE}).status == 200
    res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
    assert res.status == 200
    # 在途命令被丢弃，避免关机延迟窗口内启动新对话
    assert controller.poll_command() is None
    assert wait_for(lambda: len(scheduler.calls) == 1)
    assert scheduler.calls[0][0] == 2.0
    assert executor.calls == 0


def test_response_written_and_flushed_before_delayed_executor_call(
    make_server, monkeypatch
):
    controller, executor, scheduler, _ = make_controller("idle", allow=True)
    svc = make_server(controller)
    events: list[str] = []

    original_send_json = remote._RemoteRequestHandler._send_json

    def recording_send_json(self, status, payload, headers=None):
        original_send_json(self, status, payload, headers=headers)
        if status == 200 and payload.get("message") == remote.SHUTDOWN_ACCEPTED_MESSAGE:
            events.append("response_written_and_flushed")

    def recording_scheduler(delay, callback):
        events.append("scheduler_started")
        scheduler(delay, callback)

    monkeypatch.setattr(
        remote._RemoteRequestHandler, "_send_json", recording_send_json
    )
    controller._shutdown_scheduler = recording_scheduler

    res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
    assert res.status == 200
    assert res.json == {"success": True, "message": "设备将在 2 秒后关机"}
    assert wait_for(lambda: len(scheduler.calls) == 1)
    # 顺序：先写并 flush 200，再启动延迟定时器；延迟固定 2 秒
    assert events == ["response_written_and_flushed", "scheduler_started"]
    assert scheduler.calls[0][0] == 2.0
    # 200 已完整返回时执行器尚未被调用
    assert executor.calls == 0
    # 延迟回调触发后执行器恰好调用一次
    scheduler.run_last()
    assert executor.calls == 1


def test_default_scheduler_runs_daemon_timer_thread():
    seen = {}
    done = threading.Event()

    def callback():
        current = threading.current_thread()
        seen["name"] = current.name
        seen["daemon"] = current.daemon
        done.set()

    remote._schedule_shutdown_timer(0.05, callback)
    assert done.wait(timeout=2.0)
    assert seen == {"name": "xiaoyao-remote-shutdown", "daemon": True}


# ---------------------------------------------------------------------------
# 关机中窗口 409
# ---------------------------------------------------------------------------
def test_shutdown_window_rejects_all_commands_with_409(make_server):
    controller, executor, scheduler, _ = make_controller("idle", allow=True)
    svc = make_server(controller)
    assert post_command(svc.port, {"command": COMMAND_SHUTDOWN}).status == 200
    assert wait_for(lambda: len(scheduler.calls) == 1)
    assert executor.calls == 0  # 延迟回调尚未触发

    for payload in (
        {"command": COMMAND_SHUTDOWN},
        {"command": COMMAND_SHUTDOWN, "params": {}},
        {"command": COMMAND_WAKE},
        {"command": COMMAND_STOP},
        {"command": COMMAND_PLAY_REMINDER, "params": {"text": "提醒"}},
        {"command": COMMAND_TEST_ANNOUNCEMENT},
    ):
        res = post_command(svc.port, payload)
        assert_error(res, 409, "busy", "设备正在关机")
        assert res.json == {
            "success": False,
            "message": "设备正在关机",
            "error": {"code": "busy", "message": "设备正在关机"},
        }
    # 窗口内不重复调度、不提前执行、不自动重试
    assert len(scheduler.calls) == 1
    assert executor.calls == 0
    # 校验顺序 400 优先于 409：非法参数/未知命令仍 400
    assert_error(
        post_command(svc.port, {"command": "unknown_command"}),
        400, "invalid_request",
    )
    assert_error(
        post_command(svc.port, {
            "command": COMMAND_PLAY_REMINDER, "params": {"text": "   "},
        }),
        400, "invalid_request",
    )
    assert_error(
        post_command(svc.port, {
            "command": COMMAND_SHUTDOWN, "params": {"force": 1},
        }),
        400, "invalid_request",
    )
    # 窗口内状态/健康接口保持可用
    assert http_request(svc.port, "GET", "/api/v1/status").status == 200
    assert http_request(svc.port, "GET", "/api/v1/health").status == 200


def test_concurrent_shutdown_http_only_one_accepted(make_server):
    controller, executor, scheduler, _ = make_controller("chatting", allow=True)
    svc = make_server(controller)
    barrier = threading.Barrier(2)
    results: list[HttpResult] = []
    lock = threading.Lock()

    def worker():
        barrier.wait(timeout=3)
        res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
        with lock:
            results.append(res)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert len(results) == 2
    statuses = sorted(r.status for r in results)
    assert statuses == [200, 409]
    loser = next(r for r in results if r.status == 409)
    assert loser.json["error"]["code"] == "busy"
    assert loser.json["message"] == "设备正在关机"
    winner = next(r for r in results if r.status == 200)
    assert winner.json == {"success": True, "message": "设备将在 2 秒后关机"}
    assert wait_for(lambda: len(scheduler.calls) == 1)
    assert executor.calls == 0


def test_concurrent_dispatch_shutdown_atomic_check_and_set():
    for _ in range(20):
        executor = FakeExecutor()
        scheduler = FakeScheduler()
        controller = RemoteController(
            allow_remote_shutdown=True,
            shutdown_executor=executor,
            shutdown_scheduler=scheduler,
        )
        controller.begin_activity("chatting")
        barrier = threading.Barrier(2)
        outcomes: list[tuple] = []
        lock = threading.Lock()

        def worker():
            barrier.wait(timeout=3)
            try:
                message = controller.dispatch_command(COMMAND_SHUTDOWN, {})
                outcome = ("ok", message)
            except RemoteApiError as exc:
                outcome = (exc.status, exc.code, exc.message)
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert sorted(map(str, outcomes)) == sorted(
            [
                str(("ok", "设备将在 2 秒后关机")),
                str((409, "busy", "设备正在关机")),
            ]
        )
        # 直接 dispatch 只做原子抢占，不启动定时器；countdown 只能启动一次
        assert scheduler.calls == []
        assert controller.start_shutdown_countdown() is True
        assert controller.start_shutdown_countdown() is False
        assert len(scheduler.calls) == 1
        assert scheduler.calls[0][0] == 2.0
        assert executor.calls == 0


# ---------------------------------------------------------------------------
# 执行失败/调度失败恢复可服务状态
# ---------------------------------------------------------------------------
def test_executor_failure_recovers_and_logs_without_token(
    make_server, caplog, monkeypatch
):
    caplog.set_level(logging.INFO, logger="companion.remote")
    monkeypatch.setenv("XIAOYAO_REMOTE_TOKEN", TOKEN)
    executor = FakeExecutor(results=[False, True])
    scheduler = FakeScheduler()
    controller, _, _, _ = make_controller(
        "chatting", allow=True, executor=executor, scheduler=scheduler
    )
    svc = make_server(controller)
    assert post_command(svc.port, {"command": COMMAND_SHUTDOWN}).status == 200
    assert wait_for(lambda: len(scheduler.calls) == 1)

    # 延迟回调执行失败：记录日志、清除关机中标记、设备保持运行
    scheduler.run_last()
    assert executor.calls == 1
    assert "远程关机命令执行失败" in caplog.text
    # 失败后恢复可服务：其他命令恢复正常矩阵（不再 409「设备正在关机」）
    res = post_command(svc.port, {"command": COMMAND_STOP})
    assert res.status == 200
    assert res.json["message"] == "已请求停止"
    # 不自动重试
    assert executor.calls == 1
    # 允许重试：再次 shutdown 成功受理，回调后执行器第二次调用成功
    assert post_command(svc.port, {"command": COMMAND_SHUTDOWN}).status == 200
    assert wait_for(lambda: len(scheduler.calls) == 2)
    scheduler.run_last()
    assert executor.calls == 2
    # 成功路径保持关机中等待系统关闭：后续命令仍 409
    assert_error(
        post_command(svc.port, {"command": COMMAND_STOP}),
        409, "busy", "设备正在关机",
    )
    assert TOKEN not in caplog.text
    assert OTHER_TOKEN not in caplog.text


def test_executor_exception_recovers_without_crashing(make_server, caplog):
    caplog.set_level(logging.WARNING, logger="companion.remote")
    executor = FakeExecutor(exc=RuntimeError("executor boom"))
    scheduler = FakeScheduler()
    controller, _, _, _ = make_controller(
        "reminder", allow=True, executor=executor, scheduler=scheduler
    )
    svc = make_server(controller)
    assert post_command(svc.port, {"command": COMMAND_SHUTDOWN}).status == 200
    assert wait_for(lambda: len(scheduler.calls) == 1)
    scheduler.run_last()  # 不抛出未捕获异常
    assert executor.calls == 1
    assert "执行远程关机命令异常" in caplog.text
    assert "恢复可服务状态" in caplog.text
    # 恢复后允许其他命令（reminder 下 stop 200）
    res = post_command(svc.port, {"command": COMMAND_STOP})
    assert res.status == 200
    assert res.json["message"] == "已请求停止"


def test_scheduler_failure_after_200_recovers_serviceable_state(make_server, caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    executor = FakeExecutor()
    scheduler = FakeScheduler(fail=True)
    controller, _, _, cancel_event = make_controller(
        "chatting", allow=True, executor=executor, scheduler=scheduler
    )
    svc = make_server(controller)
    # 先写并 flush 200 后才启动定时器；调度失败无法回滚 200，但须恢复可服务
    res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
    assert res.status == 200
    assert res.json == {"success": True, "message": "设备将在 2 秒后关机"}
    assert wait_for(lambda: not controller._shutting_down)
    assert executor.calls == 0
    assert not cancel_event.is_set()  # 本次置位的取消标记已回滚
    assert "调度远程关机任务失败" in caplog.text
    assert "恢复可服务状态" in caplog.text
    # 服务保持可用：stop 恢复正常 200 并置位取消事件
    res = post_command(svc.port, {"command": COMMAND_STOP})
    assert res.status == 200
    assert res.json["message"] == "已请求停止"
    assert cancel_event.is_set()


def test_shutdown_error_log_does_not_leak_token(make_server, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="companion")
    monkeypatch.setenv("XIAOYAO_REMOTE_TOKEN", TOKEN)
    controller, executor, scheduler, _ = make_controller("idle", allow=True)
    svc = make_server(controller)
    assert post_command(svc.port, {"command": COMMAND_SHUTDOWN}).status == 200
    assert wait_for(lambda: len(scheduler.calls) == 1)
    scheduler.run_last()
    assert TOKEN not in caplog.text


# ---------------------------------------------------------------------------
# L1：失败恢复仅清理本次关机流程自己置位的取消标记
# ---------------------------------------------------------------------------
def test_failure_recovery_preserves_preexisting_cancel_event():
    controller, _, scheduler, cancel_event = make_controller(
        "chatting",
        allow=True,
        executor=FakeExecutor(results=[False]),
        scheduler=FakeScheduler(),
    )
    # 关机前取消标记已由其他命令置位（例如先前 stop_conversation 尚未被消费）
    cancel_event.set()
    assert controller.dispatch_command(
        COMMAND_SHUTDOWN, {}
    ) == remote.SHUTDOWN_ACCEPTED_MESSAGE
    assert controller.start_shutdown_countdown() is True
    scheduler.run_last()
    assert not controller._shutting_down
    # 失败恢复不得误清关机前已置位的取消标记
    assert cancel_event.is_set()
    # 恢复后可服务：stop 仍正常 200
    assert controller.dispatch_command(COMMAND_STOP, {}) == "已请求停止"


def test_failure_recovery_clears_cancel_event_set_by_shutdown():
    controller, _, scheduler, cancel_event = make_controller(
        "chatting",
        allow=True,
        executor=FakeExecutor(results=[False]),
        scheduler=FakeScheduler(),
    )
    assert not cancel_event.is_set()
    assert controller.dispatch_command(
        COMMAND_SHUTDOWN, {}
    ) == remote.SHUTDOWN_ACCEPTED_MESSAGE
    assert cancel_event.is_set()  # 本次关机流程置位以停止对话
    assert controller.start_shutdown_countdown() is True
    scheduler.run_last()
    assert not controller._shutting_down
    # 本次自己置位的取消标记随失败恢复清除（允许原活动继续）
    assert not cancel_event.is_set()


def test_failure_recovery_does_not_clear_cancel_event_it_did_not_set():
    controller, _, scheduler, cancel_event = make_controller(
        "listening",
        allow=True,
        executor=FakeExecutor(results=[False]),
        scheduler=FakeScheduler(),
    )
    cancel_event.set()
    assert controller.dispatch_command(
        COMMAND_SHUTDOWN, {}
    ) == remote.SHUTDOWN_ACCEPTED_MESSAGE
    assert controller.start_shutdown_countdown() is True
    scheduler.run_last()
    assert cancel_event.is_set()


def test_scheduler_failure_preserves_preexisting_cancel_event():
    controller, _, scheduler, cancel_event = make_controller(
        "chatting",
        allow=True,
        executor=FakeExecutor(),
        scheduler=FakeScheduler(fail=True),
    )
    cancel_event.set()
    assert controller.dispatch_command(
        COMMAND_SHUTDOWN, {}
    ) == remote.SHUTDOWN_ACCEPTED_MESSAGE
    assert controller.start_shutdown_countdown() is False
    assert not controller._shutting_down
    assert cancel_event.is_set()


# ---------------------------------------------------------------------------
# 方法选择与命令构造（companion/shutdown.py）
# ---------------------------------------------------------------------------
def test_build_shutdown_command_absolute_argv_without_user_flag():
    polkit_argv = shutdown.build_shutdown_command(shutdown.METHOD_POLKIT)
    assert polkit_argv == [
        "/usr/bin/systemctl", "--no-ask-password", "poweroff",
    ]
    assert "--user" not in polkit_argv
    assert all(arg.startswith("/") for arg in polkit_argv[:1])

    assert shutdown.build_shutdown_command(shutdown.METHOD_SUDO_SYSTEMCTL) == [
        "/usr/bin/sudo", "-n", "/usr/bin/systemctl", "poweroff",
    ]
    assert shutdown.build_shutdown_command(shutdown.METHOD_SUDO_SHUTDOWN) == [
        "/usr/bin/sudo", "-n", "/usr/sbin/shutdown", "-h", "now",
    ]

    # 路径可注入（以板端 readlink -f 为准）
    assert shutdown.build_shutdown_command(
        shutdown.METHOD_POLKIT, systemctl_path="/usr/lib/systemd/systemctl",
    ) == ["/usr/lib/systemd/systemctl", "--no-ask-password", "poweroff"]
    assert shutdown.build_shutdown_command(
        shutdown.METHOD_SUDO_SYSTEMCTL,
        sudo_path="/bin/sudo",
        systemctl_path="/sbin/systemctl",
    ) == ["/bin/sudo", "-n", "/sbin/systemctl", "poweroff"]
    assert shutdown.build_shutdown_command(
        shutdown.METHOD_SUDO_SHUTDOWN,
        sudo_path="/usr/bin/sudo",
        shutdown_path="/sbin/shutdown",
    ) == ["/usr/bin/sudo", "-n", "/sbin/shutdown", "-h", "now"]

    with pytest.raises(ValueError):
        shutdown.build_shutdown_command("unknown")


def test_parse_shutdown_method_defaults_and_invalid_fallback(caplog):
    caplog.set_level(logging.WARNING, logger="companion.shutdown")
    for raw in (None, "", "   \t"):
        assert shutdown.parse_shutdown_method(raw) == "auto"
    for raw, expected in (
        ("auto", "auto"),
        ("polkit", "polkit"),
        ("sudo_systemctl", "sudo_systemctl"),
        ("sudo_shutdown", "sudo_shutdown"),
        ("  polkit  ", "polkit"),
    ):
        assert shutdown.parse_shutdown_method(raw) == expected
    for bad in ("logind", "shutdown", "sudo", "POLKIT", "systemctl"):
        assert shutdown.parse_shutdown_method(bad) == "auto"
    assert "无效" in caplog.text
    assert "回落 auto" in caplog.text
    assert TOKEN not in caplog.text


def test_resolve_shutdown_method_auto_branches():
    checked: list[str] = []
    probed: list[str] = []

    def only_bus(path: str) -> bool:
        checked.append(path)
        return path == "/run/user/1000/bus"

    def local_active(session_id: str) -> bool:
        probed.append(session_id)
        return True

    # 无 XDG_SESSION_ID（即便总线存在）→ sudo_systemctl，且不探测总线/会话
    assert shutdown.resolve_shutdown_method(
        {}, uid=1000, bus_exists=lambda p: True, session_probe=local_active
    ) == "sudo_systemctl"
    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "   "},
        uid=1000,
        bus_exists=lambda p: True,
        session_probe=local_active,
    ) == "sudo_systemctl"
    assert checked == []
    assert probed == []

    # XDG_SESSION_ID 非空 + 未设 XDG_RUNTIME_DIR：探测 /run/user/<uid>/bus
    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "3"},
        uid=1000,
        bus_exists=only_bus,
        session_probe=local_active,
    ) == "polkit"
    assert checked == ["/run/user/1000/bus"]
    assert probed == ["3"]

    # XDG_SESSION_ID 非空 + XDG_RUNTIME_DIR 设置：探测 <XDG_RUNTIME_DIR>/bus
    checked.clear()
    probed.clear()
    seen = {}

    def runtime_bus(path: str) -> bool:
        seen["path"] = path
        return path == "/run/user/1000/bus"

    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "3", "XDG_RUNTIME_DIR": "/run/user/1000/"},
        bus_exists=runtime_bus,
        session_probe=local_active,
    ) == "polkit"
    assert seen["path"] == "/run/user/1000/bus"
    assert probed == ["3"]

    seen.clear()
    probed.clear()
    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "3", "XDG_RUNTIME_DIR": "/custom/run"},
        bus_exists=runtime_bus,
        session_probe=local_active,
    ) == "sudo_systemctl"
    assert seen["path"] == "/custom/run/bus"
    # 总线不存在时不调用会话探测（保守直接回落）
    assert probed == []

    # 总线不存在 → sudo_systemctl
    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "3"},
        uid=1000,
        bus_exists=lambda p: False,
        session_probe=local_active,
    ) == "sudo_systemctl"


@pytest.mark.parametrize(
    "ssh_env",
    [
        {"SSH_CONNECTION": "10.0.0.2 51234 10.0.0.1 22"},
        {"SSH_TTY": "/dev/pts/0"},
        {"SSH_CLIENT": "10.0.0.2 51234 22"},
    ],
)
def test_resolve_shutdown_method_auto_excludes_ssh_sessions(ssh_env):
    probed: list[str] = []
    resolved = shutdown.resolve_shutdown_method(
        {
            "XDG_SESSION_ID": "3",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            **ssh_env,
        },
        bus_exists=lambda p: True,
        session_probe=lambda sid: probed.append(sid) or True,
    )
    assert resolved == "sudo_systemctl"
    assert probed == []


@pytest.mark.parametrize(
    "probe_result, expected",
    [
        (True, "polkit"),
        (False, "sudo_systemctl"),  # 如 Remote=yes 或 Active=no
        (None, "sudo_systemctl"),  # 无法判定 → 保守回落
    ],
)
def test_resolve_shutdown_method_auto_session_probe_results(probe_result, expected):
    probed: list[str] = []
    resolved = shutdown.resolve_shutdown_method(
        {
            "XDG_SESSION_ID": "3",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "SSH_CONNECTION": "",  # 空值不视为 SSH
        },
        bus_exists=lambda p: True,
        session_probe=lambda sid: probed.append(sid) or probe_result,
    )
    assert resolved == expected
    assert probed == ["3"]


def test_resolve_shutdown_method_auto_probe_exception_falls_back_conservatively():
    def broken_probe(session_id):
        raise RuntimeError("probe boom")

    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "3", "XDG_RUNTIME_DIR": "/run/user/1000"},
        bus_exists=lambda p: True,
        session_probe=broken_probe,
    ) == "sudo_systemctl"


def test_probe_logind_session_active_parses_remote_and_active():
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="Remote=no\nActive=yes\n", stderr="")

    assert shutdown.probe_logind_session_active(
        " 7 ", runner=runner, loginctl_path="/usr/bin/loginctl",
    ) is True
    assert calls[0][0] == [
        "/usr/bin/loginctl", "show-session", "7", "-p", "Remote", "-p", "Active",
    ]
    assert calls[0][1]["shell"] is False
    assert calls[0][1]["capture_output"] is True
    assert calls[0][1]["timeout"] == shutdown.LOGINCTL_PROBE_TIMEOUT_SEC == 2.0

    for stdout, expected in (
        ("Remote=yes\nActive=yes\n", False),
        ("Remote=no\nActive=no\n", False),
        ("Remote=yes\nActive=no\n", False),
        ("Remote=no\n", None),
        ("Active=yes\n", None),
        ("garbage", None),
    ):
        result = shutdown.probe_logind_session_active(
            "7",
            runner=lambda argv, _out=stdout, **kwargs: SimpleNamespace(
                returncode=0, stdout=_out, stderr=""
            ),
            loginctl_path="/usr/bin/loginctl",
        )
        assert result is expected, stdout


def test_probe_logind_session_active_undetermined_returns_none(monkeypatch):
    # loginctl 未安装 → None（不执行子进程）
    monkeypatch.setattr(shutdown.shutil, "which", lambda name: None)

    def forbidden_runner(*args, **kwargs):
        raise AssertionError("loginctl 不存在时不应启动子进程")

    monkeypatch.setattr(shutdown.subprocess, "run", forbidden_runner)
    assert shutdown.probe_logind_session_active("7") is None
    assert shutdown.probe_logind_session_active("") is None

    # 非 0 退出码 / 异常 / 超时 → None
    def make_runner(exc=None, returncode=0):
        def runner(argv, **kwargs):
            if exc is not None:
                raise exc
            return SimpleNamespace(returncode=returncode, stdout="", stderr="err")
        return runner

    for runner in (
        make_runner(returncode=1),
        make_runner(FileNotFoundError("missing")),
        make_runner(subprocess.TimeoutExpired("loginctl", 2)),
        make_runner(OSError("boom")),
    ):
        assert shutdown.probe_logind_session_active(
            "7", runner=runner, loginctl_path="/usr/bin/loginctl",
        ) is None


def test_resolve_shutdown_method_uid_unavailable_and_explicit(monkeypatch):
    # 无 XDG_RUNTIME_DIR 且无法获取 uid（Windows/受限环境）→ 不选 polkit
    monkeypatch.setattr(shutdown.os, "getuid", None, raising=False)
    assert shutdown.resolve_shutdown_method(
        {"XDG_SESSION_ID": "3"},
        bus_exists=lambda p: True,
        session_probe=lambda sid: True,
    ) == "sudo_systemctl"

    # 显式指定方式优先于会话探测（含 polkit 显式指定不受 SSH 影响）
    env_session = {"XDG_SESSION_ID": "3", "SSH_CONNECTION": "1 2 3 4"}
    for method in ("polkit", "sudo_systemctl", "sudo_shutdown"):
        assert shutdown.resolve_shutdown_method(
            {**env_session, shutdown.METHOD_ENV: method},
            uid=1000,
            bus_exists=lambda p: True,
            session_probe=lambda sid: True,
        ) == method
    # 非法值告警并回落 auto（有本地活动会话+总线 → polkit）
    assert shutdown.resolve_shutdown_method(
        {
            "XDG_SESSION_ID": "3",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            shutdown.METHOD_ENV: "bogus",
        },
        uid=1000,
        bus_exists=lambda p: True,
        session_probe=lambda sid: True,
    ) == "polkit"


def test_make_shutdown_executor_logs_method_and_runs_injected_runner(caplog):
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    calls = []

    def fake_runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    executor = shutdown.make_shutdown_executor(
        {shutdown.METHOD_ENV: "sudo_systemctl"},
        runner=fake_runner,
    )
    assert "sudo_systemctl" in caplog.text
    assert "remote" not in caplog.text
    assert TOKEN not in caplog.text
    assert executor() is True
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "poweroff"]
    assert isinstance(argv, list)
    assert all(isinstance(a, str) for a in argv)
    assert kwargs["shell"] is False
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True
    assert kwargs["timeout"] == shutdown.SHUTDOWN_TIMEOUT_SEC == 10.0
    assert kwargs["check"] is False


def test_make_shutdown_executor_auto_polkit_without_user_flag(caplog):
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    calls = []
    probed: list[str] = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def local_active(session_id: str) -> bool:
        probed.append(session_id)
        return True

    executor = shutdown.make_shutdown_executor(
        {
            shutdown.METHOD_ENV: "auto",
            "XDG_SESSION_ID": "7",
            "XDG_RUNTIME_DIR": "/run/user/1000",
        },
        bus_exists=lambda path: path == "/run/user/1000/bus",
        session_probe=local_active,
        runner=fake_runner,
    )
    # 判定只在构造执行器（启动）时进行一次，不随执行/每请求重复探测
    assert probed == ["7"]
    assert "polkit" in caplog.text
    assert "SSH" in caplog.text and "loginctl" in caplog.text
    assert executor() is True
    assert executor() is True
    assert probed == ["7"]
    assert calls[0] == ["/usr/bin/systemctl", "--no-ask-password", "poweroff"]
    assert "--user" not in calls[0]
    assert "--user" not in caplog.text


def test_make_shutdown_executor_auto_falls_back_when_session_undetermined(caplog):
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    calls = []
    probed: list[str] = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    executor = shutdown.make_shutdown_executor(
        {
            shutdown.METHOD_ENV: "auto",
            "XDG_SESSION_ID": "7",
            "XDG_RUNTIME_DIR": "/run/user/1000",
        },
        bus_exists=lambda path: path == "/run/user/1000/bus",
        session_probe=lambda sid: probed.append(sid) or None,
        runner=fake_runner,
    )
    assert probed == ["7"]
    assert "sudo_systemctl" in caplog.text
    assert executor() is True
    assert calls == [["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "poweroff"]]


def test_make_shutdown_executor_auto_ssh_env_falls_back_to_sudo(caplog):
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    calls = []
    probed: list[str] = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    executor = shutdown.make_shutdown_executor(
        {
            shutdown.METHOD_ENV: "auto",
            "XDG_SESSION_ID": "7",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "SSH_CONNECTION": "10.0.0.2 51234 10.0.0.1 22",
        },
        bus_exists=lambda path: True,
        session_probe=lambda sid: probed.append(sid) or True,
        runner=fake_runner,
    )
    # SSH 环境直接排除 polkit，且不调用 loginctl 探测
    assert probed == []
    assert "sudo_systemctl" in caplog.text
    assert executor() is True
    assert calls == [["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "poweroff"]]


def test_make_shutdown_executor_injected_paths(caplog):
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    calls = []

    def fake_runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    executor = shutdown.make_shutdown_executor(
        {shutdown.METHOD_ENV: "sudo_shutdown"},
        runner=fake_runner,
        sudo_path="/bin/sudo",
        shutdown_path="/sbin/shutdown",
        timeout_sec=5.0,
    )
    assert executor() is True
    assert calls == [["/bin/sudo", "-n", "/sbin/shutdown", "-h", "now"]]


# ---------------------------------------------------------------------------
# run_shutdown_command 失败日志与返回
# ---------------------------------------------------------------------------
def test_run_shutdown_command_success_logs(caplog):
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    assert shutdown.run_shutdown_command(
        ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "poweroff"], runner=runner,
    ) is True
    assert calls[0][1]["shell"] is False
    assert "已提交系统关机命令" in caplog.text


def test_run_shutdown_command_nonzero_logs_exit_and_stderr_summary(caplog):
    caplog.set_level(logging.ERROR, logger="companion.shutdown")

    def runner(argv, **kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Failed to connect to bus\nInteractive authentication required",
        )

    assert shutdown.run_shutdown_command(
        ["/usr/bin/systemctl", "--no-ask-password", "poweroff"], runner=runner,
    ) is False
    assert "exit=1" in caplog.text
    assert "Failed to connect to bus Interactive authentication required" in caplog.text
    assert TOKEN not in caplog.text


def test_run_shutdown_command_truncates_long_stderr(caplog):
    caplog.set_level(logging.ERROR, logger="companion.shutdown")

    def runner(argv, **kwargs):
        return SimpleNamespace(returncode=2, stdout="", stderr="x" * 500)

    assert shutdown.run_shutdown_command(
        ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "poweroff"], runner=runner,
    ) is False
    assert ("x" * 200 + "…") in caplog.text
    assert ("x" * 201) not in caplog.text


@pytest.mark.parametrize(
    "exc, expected_text",
    [
        (FileNotFoundError("missing"), "关机命令不存在"),
        (subprocess.TimeoutExpired("cmd", 10), "关机命令执行超时"),
        (OSError("permission denied"), "执行关机命令失败"),
    ],
)
def test_run_shutdown_command_failure_modes(caplog, exc, expected_text):
    caplog.set_level(logging.ERROR, logger="companion.shutdown")

    def runner(argv, **kwargs):
        raise exc

    assert shutdown.run_shutdown_command(
        ["/usr/bin/systemctl", "--no-ask-password", "poweroff"], runner=runner,
    ) is False
    assert expected_text in caplog.text
    assert TOKEN not in caplog.text


def test_run_shutdown_command_empty_argv(caplog):
    caplog.set_level(logging.ERROR, logger="companion.shutdown")
    assert shutdown.run_shutdown_command([]) is False
    assert "关机命令为空" in caplog.text


# ---------------------------------------------------------------------------
# 配置读取与启动日志
# ---------------------------------------------------------------------------
def test_load_remote_config_shutdown_flag(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    cfg = load_remote_config({remote.TOKEN_ENV: TOKEN})
    assert cfg is not None
    assert cfg.allow_remote_shutdown is False

    cfg = load_remote_config({
        remote.TOKEN_ENV: TOKEN,
        remote.ALLOW_REMOTE_SHUTDOWN_ENV: " 1 ",
    })
    assert cfg.allow_remote_shutdown is True
    assert TOKEN not in repr(cfg)

    for value in ("0", "true", "yes", "on", "2"):
        caplog.clear()
        cfg = load_remote_config({
            remote.TOKEN_ENV: TOKEN,
            remote.ALLOW_REMOTE_SHUTDOWN_ENV: value,
        })
        assert cfg is not None
        assert cfg.allow_remote_shutdown is False
        assert "无效" in caplog.text
        assert TOKEN not in caplog.text


def test_start_remote_service_logs_shutdown_enabled_without_token(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    controller = RemoteController()
    svc = start_remote_service(controller, environ={
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: "127.0.0.1",
        remote.PORT_ENV: "0",
        remote.ALLOW_REMOTE_SHUTDOWN_ENV: "1",
        shutdown.METHOD_ENV: "sudo_shutdown",
    })
    assert svc is not None
    try:
        assert "远程关机命令: 已启用" in caplog.text
        assert "sudo_shutdown" in caplog.text
        assert "/usr/sbin/shutdown -h now" in caplog.text
        assert TOKEN not in caplog.text
    finally:
        svc.stop()


def test_start_remote_service_logs_shutdown_disabled_by_default(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    controller = RemoteController()
    svc = start_remote_service(controller, environ={
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: "127.0.0.1",
        remote.PORT_ENV: "0",
    })
    assert svc is not None
    try:
        assert "远程关机命令: 未启用" in caplog.text
        assert TOKEN not in caplog.text
        # 未启用时经 HTTP 返回 403
        res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
        assert_error(res, 403, "forbidden", "远程关机未启用")
    finally:
        svc.stop()


def test_start_remote_service_enables_controller_from_env(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    executor = FakeExecutor()
    scheduler = FakeScheduler()
    controller = RemoteController(
        speaker_ready=lambda: True,
        shutdown_executor=executor,
        shutdown_scheduler=scheduler,
    )
    svc = start_remote_service(controller, environ={
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: "127.0.0.1",
        remote.PORT_ENV: "0",
        remote.ALLOW_REMOTE_SHUTDOWN_ENV: "1",
    })
    assert svc is not None
    try:
        res = post_command(svc.port, {"command": COMMAND_SHUTDOWN})
        assert res.status == 200
        assert res.json == {"success": True, "message": "设备将在 2 秒后关机"}
        assert wait_for(lambda: len(scheduler.calls) == 1)
        assert scheduler.calls[0][0] == 2.0
        assert executor.calls == 0
        scheduler.run_last()
        assert executor.calls == 1
    finally:
        svc.stop()


def test_start_remote_service_invalid_method_warns_and_falls_back_auto(caplog):
    caplog.set_level(logging.INFO, logger="companion.remote")
    caplog.set_level(logging.INFO, logger="companion.shutdown")
    controller = RemoteController()
    svc = start_remote_service(controller, environ={
        remote.TOKEN_ENV: TOKEN,
        remote.HOST_ENV: "127.0.0.1",
        remote.PORT_ENV: "0",
        remote.ALLOW_REMOTE_SHUTDOWN_ENV: "1",
        shutdown.METHOD_ENV: "bogus",
    })
    assert svc is not None
    try:
        assert "无效" in caplog.text
        assert "回落 auto" in caplog.text
        # 无 XDG_SESSION_ID → auto 回落 sudo_systemctl
        assert "sudo_systemctl" in caplog.text
        assert TOKEN not in caplog.text
    finally:
        svc.stop()


def test_command_constants_and_error_code_registered():
    assert COMMAND_SHUTDOWN == "shutdown_device"
    assert COMMAND_SHUTDOWN in remote.SUPPORTED_COMMANDS
    assert remote._ERROR_TEXTS[403][0] == "forbidden"
    assert remote.SHUTDOWN_DELAY_SEC == 2.0
    # updatedAt 字段保持 ISO-8601 UTC（与既有契约一致）
    snapshot = RemoteController().status_snapshot()
    datetime.strptime(snapshot["updatedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
