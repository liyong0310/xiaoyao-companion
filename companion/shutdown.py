"""远程关机执行器：方法选择、绝对路径命令构造与子进程执行（仅标准库）。

契约 v1.3：
- 方法由 XIAOYAO_SHUTDOWN_METHOD 选择：auto | polkit | sudo_systemctl | sudo_shutdown，
  非法值告警并回落 auto；
- auto：排除 SSH 会话（SSH_CONNECTION/SSH_TTY/SSH_CLIENT 非空）后，
  XDG_SESSION_ID 非空、用户总线（XDG_RUNTIME_DIR/bus，未设置时回落
  /run/user/<uid>/bus）存在，且 loginctl show-session 确认 Remote=no 且
  Active=yes（本地活动会话）时才选 polkit
  （systemctl --no-ask-password poweroff，经 logind D-Bus 受 polkit 约束）；
  无法判定时保守选 sudo_systemctl；判定在构造执行器（启动）时执行一次，不每请求探测；
- 所有命令一律使用绝对路径列表 + shell=False + 超时，不做 shell 拼接、不保存密码；
- 执行器与 runner 均可注入，离线单测绝不真正执行关机命令。
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Callable

logger = logging.getLogger(__name__)

METHOD_ENV = "XIAOYAO_SHUTDOWN_METHOD"

METHOD_AUTO = "auto"
METHOD_POLKIT = "polkit"
METHOD_SUDO_SYSTEMCTL = "sudo_systemctl"
METHOD_SUDO_SHUTDOWN = "sudo_shutdown"
VALID_METHODS = frozenset(
    {METHOD_AUTO, METHOD_POLKIT, METHOD_SUDO_SYSTEMCTL, METHOD_SUDO_SHUTDOWN}
)

# 板端绝对路径（以 `readlink -f "$(command -v ...)"` 为准）
DEFAULT_SYSTEMCTL_PATH = "/usr/bin/systemctl"
DEFAULT_SHUTDOWN_PATH = "/usr/sbin/shutdown"
DEFAULT_SUDO_PATH = "/usr/bin/sudo"

# 执行超时（秒）：防止无 TTY 子进程在 polkit 认证/sudo 等待上挂起
SHUTDOWN_TIMEOUT_SEC = 10.0
# loginctl 会话探测超时（秒）：只读探测，失败/超时保守回落 sudo_systemctl
LOGINCTL_PROBE_TIMEOUT_SEC = 2.0
# SSH 会话环境变量：存在任一非空即排除 polkit（polkit 对 SSH 会话通常判 inactive）
SSH_SESSION_ENV_KEYS = ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT")
# 日志中 stderr 摘要最大长度
MAX_STDERR_SUMMARY = 200


def parse_shutdown_method(raw) -> str:
    """解析 XIAOYAO_SHUTDOWN_METHOD；空值默认 auto，非法值告警并回落 auto。"""
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return METHOD_AUTO
    if text not in VALID_METHODS:
        logger.warning(
            "%s 配置无效（应为 auto|polkit|sudo_systemctl|sudo_shutdown），回落 auto",
            METHOD_ENV,
        )
        return METHOD_AUTO
    return text


def is_ssh_session(environ=None) -> bool:
    """SSH 环境变量任一非空即视为 SSH 会话（polkit 通常将 SSH 判为 inactive）。"""
    env = os.environ if environ is None else environ
    for key in SSH_SESSION_ENV_KEYS:
        value = env.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


def probe_logind_session_active(
    session_id: str,
    *,
    runner: Callable | None = None,
    loginctl_path: str | None = None,
    timeout_sec: float = LOGINCTL_PROBE_TIMEOUT_SEC,
) -> bool | None:
    """用只读 loginctl 查询会话属性，确认 Remote=no 且 Active=yes。

    返回 True=确认为本地活动会话；False=明确非本地活动会话；
    None=无法判定（loginctl 缺失/失败/超时/输出不可解析），调用方须保守处理。
    """
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    if loginctl_path is None:
        which = shutil.which("loginctl")
        loginctl_path = which if which else None
    if not loginctl_path:
        return None
    argv = [
        loginctl_path,
        "show-session",
        session_id.strip(),
        "-p",
        "Remote",
        "-p",
        "Active",
    ]
    run = subprocess.run if runner is None else runner
    try:
        result = run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    values: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip().lower()
    remote = values.get("Remote")
    active = values.get("Active")
    if remote is None or active is None:
        return None
    return remote == "no" and active == "yes"


def user_systemd_session_available(
    environ=None,
    *,
    uid: int | None = None,
    bus_exists: Callable[[str], bool] | None = None,
    session_probe: Callable[[str], bool | None] | None = None,
) -> bool:
    """判断是否可安全走 polkit：非 SSH + XDG_SESSION_ID 非空 + 用户总线存在
    + 会话探测确认本地活动会话（Remote=no/Active=yes）；无法判定时返回 False。
    """
    env = os.environ if environ is None else environ
    if is_ssh_session(env):
        return False
    session_id = env.get("XDG_SESSION_ID")
    if not isinstance(session_id, str) or not session_id.strip():
        return False

    runtime_dir = env.get("XDG_RUNTIME_DIR")
    runtime_dir = runtime_dir.strip() if isinstance(runtime_dir, str) else ""
    if not runtime_dir:
        if uid is None:
            getuid = getattr(os, "getuid", None)
            if getuid is None:
                return False
            uid = getuid()
        runtime_dir = f"/run/user/{uid}"
    # 手动拼接 POSIX 路径，避免在非 POSIX 测试平台上产生反斜杠
    bus_path = runtime_dir.rstrip("/") + "/bus"

    exists = os.path.exists if bus_exists is None else bus_exists
    try:
        if not exists(bus_path):
            return False
    except OSError:
        return False

    probe = (
        session_probe
        if session_probe is not None
        else (lambda sid: probe_logind_session_active(sid))
    )
    try:
        # 仅明确确认为本地活动会话（True）才走 polkit；False/None 保守回落
        return probe(session_id.strip()) is True
    except Exception:
        return False


def resolve_shutdown_method(
    environ=None,
    *,
    uid: int | None = None,
    bus_exists: Callable[[str], bool] | None = None,
    session_probe: Callable[[str], bool | None] | None = None,
) -> str:
    """按环境变量与会话探测结果选定关机方式。"""
    env = os.environ if environ is None else environ
    method = parse_shutdown_method(env.get(METHOD_ENV))
    if method != METHOD_AUTO:
        return method
    if user_systemd_session_available(
        env, uid=uid, bus_exists=bus_exists, session_probe=session_probe
    ):
        return METHOD_POLKIT
    return METHOD_SUDO_SYSTEMCTL


def build_shutdown_command(
    method: str,
    *,
    systemctl_path: str = DEFAULT_SYSTEMCTL_PATH,
    shutdown_path: str = DEFAULT_SHUTDOWN_PATH,
    sudo_path: str = DEFAULT_SUDO_PATH,
) -> list[str]:
    """构造绝对路径命令列表（不经过 shell，不做字符串拼接）。"""
    if method == METHOD_POLKIT:
        # 非 root 经 logind D-Bus PowerOff，受 polkit 约束；不使用 --user
        return [systemctl_path, "--no-ask-password", "poweroff"]
    if method == METHOD_SUDO_SYSTEMCTL:
        return [sudo_path, "-n", systemctl_path, "poweroff"]
    if method == METHOD_SUDO_SHUTDOWN:
        return [sudo_path, "-n", shutdown_path, "-h", "now"]
    raise ValueError(f"不支持的关机方式: {method}")


def run_shutdown_command(
    command: list[str],
    *,
    runner: Callable | None = None,
    timeout_sec: float = SHUTDOWN_TIMEOUT_SEC,
) -> bool:
    """执行关机命令；成功返回 True，失败记录日志（退出码/stderr 摘要）并返回 False。"""
    argv = list(command)
    if not argv:
        logger.error("关机命令为空")
        return False
    run = subprocess.run if runner is None else runner
    try:
        result = run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except FileNotFoundError:
        logger.error("关机命令不存在: %s", argv[0])
        return False
    except subprocess.TimeoutExpired:
        logger.error("关机命令执行超时（%.0f 秒）: %s", timeout_sec, " ".join(argv))
        return False
    except OSError as exc:
        logger.error("执行关机命令失败（%s）: %s", argv[0], exc)
        return False

    if result.returncode == 0:
        logger.info("已提交系统关机命令（方式入口: %s）", argv[0])
        return True

    stderr = (result.stderr or "").strip().replace("\r", " ").replace("\n", " ")
    if len(stderr) > MAX_STDERR_SUMMARY:
        stderr = stderr[:MAX_STDERR_SUMMARY] + "…"
    logger.error(
        "关机命令返回非 0（exit=%s，命令: %s）: %s",
        result.returncode,
        " ".join(argv),
        stderr or "-",
    )
    return False


def make_shutdown_executor(
    environ=None,
    *,
    uid: int | None = None,
    bus_exists: Callable[[str], bool] | None = None,
    session_probe: Callable[[str], bool | None] | None = None,
    runner: Callable | None = None,
    systemctl_path: str = DEFAULT_SYSTEMCTL_PATH,
    shutdown_path: str = DEFAULT_SHUTDOWN_PATH,
    sudo_path: str = DEFAULT_SUDO_PATH,
    timeout_sec: float = SHUTDOWN_TIMEOUT_SEC,
) -> Callable[[], bool]:
    """解析环境变量选定方式并返回无参执行器（启动时判定一次，不每请求探测）。"""
    env = os.environ if environ is None else environ
    method = resolve_shutdown_method(
        env, uid=uid, bus_exists=bus_exists, session_probe=session_probe
    )
    argv = build_shutdown_command(
        method,
        systemctl_path=systemctl_path,
        shutdown_path=shutdown_path,
        sudo_path=sudo_path,
    )
    logger.info(
        "远程关机执行方式: %s（命令: %s；auto 判定依据: 非 SSH、XDG_SESSION_ID 非空、"
        "用户总线存在且 loginctl Remote=no/Active=yes 才选 polkit，其余含无法判定选 "
        "sudo_systemctl）",
        method,
        " ".join(argv),
    )

    def executor() -> bool:
        return run_shutdown_command(argv, runner=runner, timeout_sec=timeout_sec)

    return executor
