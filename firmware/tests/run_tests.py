#!/usr/bin/env python3
"""小药固件 —— 宿主机单元测试运行脚本（不依赖真实硬件/MCU）。

策略：
  1. 优先使用宿主机 C 编译器（gcc / cc / clang）直接编译并运行原生测试；
  2. 若没有可用的宿主机编译器（例如只装了 Android NDK 自带 clang、没有 Windows 头文件），
     则用 clang 交叉编译到 wasm32（-ffreestanding -nostdlib）并用 Node.js 运行同一套 C 测试；
  3. 两者都不可用时给出说明并以非 0 退出；可用 python tests/verify_vectors.py 独立校验文档帧向量。

用法：
  python firmware/tests/run_tests.py            # 自动选择
  python firmware/tests/run_tests.py --native   # 只用原生编译器
  python firmware/tests/run_tests.py --wasm     # 只用 wasm + Node
  python firmware/tests/run_tests.py --keep     # 保留 tests/build/ 产物（默认运行后清理；build/ 已被忽略）
"""
from __future__ import annotations

import argparse
import glob
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE.parent / "core"
CORE_SRC = [
    CORE / "crc16.c",
    CORE / "protocol.c",
    CORE / "safety.c",
    CORE / "gimbal.c",
    CORE / "ota.c",
]
TEST_SRC = [
    HERE / "test_protocol.c",
    HERE / "test_safety.c",
    HERE / "test_gimbal_ota.c",
    HERE / "test_runner.c",
]
CFLAGS = ["-std=c99", "-Wall", "-Wextra", "-Werror", "-O2"]
WASM_EXPORTS = [
    "xf_run_tests",
    "xf_test_total",
    "xf_test_failed",
    "xf_test_failed_text",
    "xf_test_failed_text_len",
]


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    # 固定 UTF-8，避免 Windows 默认代码页导致中文输出/失败信息乱码
    return subprocess.run(cmd, text=True, encoding="utf-8", errors="replace", capture_output=True, **kwargs)


def native_compiler_works(cc: list[str]) -> bool:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "probe.c"
        exe = Path(td) / ("probe.exe" if os.name == "nt" else "probe")
        src.write_text("#include <stdio.h>\nint main(void){printf(\"ok\\n\");return 0;}\n", encoding="utf-8")
        try:
            cp = run([*cc, "-std=c99", str(src), "-o", str(exe)])
            if cp.returncode != 0:
                return False
            cp = run([str(exe)])
            return cp.returncode == 0 and "ok" in cp.stdout
        except OSError:
            return False


def try_native() -> int | None:
    candidates: list[list[str]] = []
    env_cc = os.environ.get("XF_CC") or os.environ.get("CC")
    if env_cc:
        # 保留环境变量中的编译选项（如 "ccache gcc" / "clang --target=..."），不再只取第 0 段
        parts = shlex.split(env_cc, posix=(os.name != "nt"))
        if parts:
            candidates.append(parts)
    for name in ("gcc", "cc", "clang"):
        p = shutil.which(name)
        if p:
            candidates.append([p])
    for cc_cmd in candidates:
        if cc_cmd and (Path(cc_cmd[0]).exists() or shutil.which(cc_cmd[0])):
            if native_compiler_works(cc_cmd):
                return run_native(cc_cmd)
    return None


def run_native(cc_cmd: list[str]) -> int:
    build = HERE / "build"
    build.mkdir(exist_ok=True)
    exe = build / ("xf_tests.exe" if os.name == "nt" else "xf_tests")
    cmd = [*cc_cmd, *CFLAGS, f"-I{CORE}", f"-I{HERE}", *map(str, CORE_SRC + TEST_SRC), "-o", str(exe)]
    cp = run(cmd)
    if cp.returncode != 0:
        print("原生编译失败：", " ".join(cmd), file=sys.stderr)
        print(cp.stdout)
        print(cp.stderr, file=sys.stderr)
        return 2
    cp = run([str(exe)])
    sys.stdout.write(cp.stdout)
    if cp.stderr:
        sys.stderr.write(cp.stderr)
    return cp.returncode


def find_clang() -> str | None:
    cands: list[str] = []
    for env in ("XF_CLANG", "CLANG"):
        v = os.environ.get(env)
        if v:
            cands.append(v)
    for name in ("clang", "clang.exe"):
        p = shutil.which(name)
        if p:
            cands.append(p)
    # Android NDK 自带 clang（常见于只装了 Android SDK 的 Windows 机器）
    roots = []
    for env in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT"):
        if os.environ.get(env):
            roots.append(Path(os.environ[env]))
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(env):
            roots.append(Path(os.environ[env]) / "ndk")
    home = Path.home()
    roots.append(home / "AppData" / "Local" / "Android" / "Sdk" / "ndk")
    roots.append(home / "Library" / "Android" / "sdk" / "ndk")
    roots.append(home / "Android" / "Sdk" / "ndk")
    for root in roots:
        if not root.exists():
            continue
        for ndk in sorted(root.glob("*"), reverse=True):
            for pat in (
                "toolchains/llvm/prebuilt/*/bin/clang.exe",
                "toolchains/llvm/prebuilt/*/bin/clang",
            ):
                for hit in glob.glob(str(ndk / pat)):
                    cands.append(hit)
    for c in cands:
        if c and Path(c).exists():
            return c
    return None


def run_wasm(clang: str | None) -> int | None:
    node = shutil.which("node")
    if clang is None or node is None:
        return None
    build = HERE / "build"
    build.mkdir(exist_ok=True)
    out = build / "xf_tests.wasm"
    cmd = [
        clang,
        "--target=wasm32",
        "-ffreestanding",
        "-nostdlib",
        "-fno-builtin",
        *CFLAGS,
        "-DXF_WASM",
        f"-I{CORE}",
        f"-I{HERE}",
        *map(str, CORE_SRC + TEST_SRC),
        "-Wl,--no-entry",
        "-Wl,--export-memory",
        *[f"-Wl,--export={e}" for e in WASM_EXPORTS],
        "-o",
        str(out),
    ]
    cp = run(cmd)
    if cp.returncode != 0:
        print("wasm 编译失败：", " ".join(cmd), file=sys.stderr)
        print(cp.stdout)
        print(cp.stderr, file=sys.stderr)
        return 2
    harness = HERE / "run_wasm_tests.mjs"
    cp = run([node, str(harness), str(out)])
    sys.stdout.write(cp.stdout)
    if cp.stderr:
        sys.stderr.write(cp.stderr)
    return cp.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="小药固件宿主机单元测试")
    ap.add_argument("--native", action="store_true", help="只用宿主机 C 编译器")
    ap.add_argument("--wasm", action="store_true", help="只用 clang(wasm32) + Node.js")
    ap.add_argument("--keep", action="store_true", help="保留 tests/build/ 产物（默认运行后清理）")
    args = ap.parse_args()

    rc = 3
    mode_note = ""
    try:
        if args.wasm:
            clang = find_clang()
            result = run_wasm(clang)
            if result is None:
                print("未找到可用的 clang 或 Node.js，无法运行 wasm 测试。", file=sys.stderr)
                return 3
            rc = result
            mode_note = f"[run_tests] 运行方式：clang(wasm32) + Node.js（clang={clang}）"
        elif args.native:
            result = try_native()
            if result is None:
                print("未找到可用的宿主机 C 编译器（gcc/cc/clang）。", file=sys.stderr)
                return 3
            rc = result
            mode_note = "[run_tests] 运行方式：原生 C 编译"
        else:
            result = try_native()
            if result is not None:
                rc = result
                mode_note = "[run_tests] 运行方式：原生 C 编译"
            else:
                clang = find_clang()
                result = run_wasm(clang)
                if result is not None:
                    rc = result
                    mode_note = f"[run_tests] 运行方式：clang(wasm32) + Node.js（本机无可用原生 C 编译器；clang={clang}）"
                else:
                    print("未找到可用的 C 编译器（gcc/cc/clang）与 Node.js；请安装 gcc 或 clang 后重试。", file=sys.stderr)
                    print("可运行的独立校验：python firmware/tests/verify_vectors.py", file=sys.stderr)
                    return 3
    finally:
        if not args.keep:
            build = HERE / "build"
            if build.exists():
                shutil.rmtree(build, ignore_errors=True)
    if mode_note:
        print(mode_note)
    return rc


if __name__ == "__main__":
    sys.exit(main())
