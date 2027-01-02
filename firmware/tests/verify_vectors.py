#!/usr/bin/env python3
"""小药固件 —— 契约示例帧 / CRC 独立校验（纯 Python，不依赖编译器）。

校验内容：
  1. CRC-16/CCITT-FALSE 与 CRC-32/ISO-HDLC 标准校验向量；
  2. firmware/docs/interfaces.md 中所有 UART 示例帧（AA 55 ...，最短合法帧 8 字节）：
         VER == 0x02、CMD/LEN 合法、LEN 与载荷长度一致、CRC-16 高字节在前且实算匹配；
  3. firmware/docs/interfaces.md 中 CAN 示例表格行（严格按列解析 ID / DLC / Data）与命令表一致；
  4. firmware/tests/test_protocol.c 中的 UART 示例帧向量与契约文档完全一致（当前 36 条，含全部短帧）。

用法：
  python firmware/tests/verify_vectors.py
退出码 0 表示全部通过。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FW = HERE.parent
DOC = FW / "docs" / "interfaces.md"
TEST_PROTOCOL = HERE / "test_protocol.c"


def crc16_ccitt_false(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def crc32_iso_hdlc(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xEDB88320
            else:
                crc >>= 1
    return crc ^ 0xFFFFFFFF


# 命令表：UART CMD -> (名称, CAN ID, CAN 最小长度, CAN 最大长度)
CMD_TABLE = {
    0x01: ("HEARTBEAT", 0x100, 4, 4),
    0x02: ("SET_VELOCITY", 0x101, 6, 6),
    0x03: ("BRAKE", 0x102, 0, 0),
    0x04: ("ESTOP", 0x103, 1, 1),
    0x05: ("CLEAR_ESTOP", 0x104, 1, 1),
    0x06: ("QUERY_STATUS", 0x105, 0, 0),
    0x07: ("SET_CONFIG", 0x106, 5, 5),
    0x08: ("ARM", 0x107, 1, 1),
    0x09: ("GET_CONFIG", 0x108, 1, 1),
    0x0A: ("OTA_BEGIN", 0x110, 8, 8),
    0x0B: ("OTA_DATA", 0x111, 5, 8),
    0x0C: ("OTA_END", 0x112, 4, 4),
    0x0D: ("OTA_ABORT", 0x113, 1, 1),
    0x0E: ("QUERY_VERSION", 0x114, 0, 0),
    0x81: ("TELEMETRY_1", 0x200, 8, 8),
    0x82: ("TELEMETRY_2", 0x201, 8, 8),
    0x83: ("EVENT", 0x202, 8, 8),
    0x84: ("HEARTBEAT_TELEM", 0x203, 8, 8),
    0x85: ("ACK", 0x204, 4, 4),
    0x86: ("CONFIG_VALUE", 0x205, 6, 6),
    0x8A: ("OTA_STATUS", 0x210, 8, 8),
    0x8B: ("VERSION_INFO", 0x211, 8, 8),
    0x11: ("GIMBAL_SET_ANGLE", 0x300, 7, 7),
    0x12: ("GIMBAL_HOME", 0x301, 0, 0),
    0x13: ("GIMBAL_STOP", 0x302, 0, 0),
    0x1A: ("GIMBAL_OTA_BEGIN", 0x310, 8, 8),
    0x1B: ("GIMBAL_OTA_DATA", 0x311, 5, 8),
    0x1C: ("GIMBAL_OTA_END", 0x312, 4, 4),
    0x1D: ("GIMBAL_OTA_ABORT", 0x313, 1, 1),
    0x1E: ("GIMBAL_QUERY_VERSION", 0x314, 0, 0),
    0x91: ("GIMBAL_TELEMETRY", 0x400, 8, 8),
    0x92: ("GIMBAL_EVENT", 0x401, 8, 8),
    0x93: ("GIMBAL_ACK", 0x402, 4, 4),
    0x9A: ("GIMBAL_OTA_STATUS", 0x410, 8, 8),
    0x9B: ("GIMBAL_VERSION_INFO", 0x411, 8, 8),
}
CAN_ID_TO_CMD = {v[1]: k for k, v in CMD_TABLE.items()}

# 与契约 3.7 / 4.7 / 10 节一致的 CAN 示例（ID, DLC, Data 十六进制串）
CAN_EXAMPLES = [
    ("HEARTBEAT", 0x100, 4, "40 E2 01 00"),
    ("SET_VELOCITY", 0x101, 6, "C8 00 00 00 00 00"),
    ("BRAKE", 0x102, 0, ""),
    ("ESTOP", 0x103, 1, "00"),
    ("CLEAR_ESTOP", 0x104, 1, "A5"),
    ("GET_CONFIG", 0x108, 1, "01"),
    ("ARM", 0x107, 1, "A5"),
    ("OTA_BEGIN", 0x110, 8, "00 00 04 00 78 56 34 12"),
    ("OTA_DATA", 0x111, 8, "00 00 00 00 DE AD BE EF"),
    ("OTA_END", 0x112, 4, "00 00 02 00"),
    ("OTA_ABORT", 0x113, 1, "00"),
    ("TELEMETRY_1", 0x200, 8, "01 C8 00 00 00 03 00 00"),
    ("TELEMETRY_2", 0x201, 8, "C2 01 CC 01 E0 2E 00 00"),
    ("EVENT_STALL", 0x202, 8, "03 01 34 12 40 42 0F 00"),
    ("HEARTBEAT_TELEM", 0x203, 8, "40 E2 01 00 01 00 00 00"),
    ("ACK", 0x204, 4, "08 00 00 00"),
    ("CONFIG_VALUE", 0x205, 6, "01 00 C8 00 00 00"),
    ("OTA_STATUS", 0x210, 8, "01 19 00 00 00 00 01 00"),
    ("VERSION_INFO", 0x211, 8, "01 02 00 02 00 FF 00 00"),
    ("EVENT_ACTION_LIMIT", 0x202, 8, "0F 01 B8 0B 88 13 00 00"),
    ("GIMBAL_SET_ANGLE", 0x300, 7, "64 00 C8 00 58 02 00"),
    ("GIMBAL_HOME", 0x301, 0, ""),
    ("GIMBAL_STOP", 0x302, 0, ""),
    ("GIMBAL_TELEMETRY", 0x400, 8, "64 00 C8 00 03 00 1E 00"),
    ("GIMBAL_ACK", 0x402, 4, "12 00 00 00"),
    ("GIMBAL_ACK_ESTOP", 0x402, 4, "04 00 00 00"),
    ("GIMBAL_QUERY_VERSION", 0x314, 0, ""),
    ("GIMBAL_VERSION_INFO", 0x411, 8, "02 02 00 02 00 FF 00 00"),
    ("GIMBAL_OTA_BEGIN", 0x310, 8, "00 00 04 00 78 56 34 12"),
    ("GIMBAL_OTA_DATA", 0x311, 8, "00 00 00 00 5A A5 00 FF"),
    ("GIMBAL_OTA_END", 0x312, 4, "00 00 02 00"),
    ("GIMBAL_OTA_ABORT", 0x313, 1, "00"),
    ("GIMBAL_OTA_STATUS", 0x410, 8, "01 19 00 00 00 00 01 00"),
]

# 最短合法 UART 帧：SOF(2)+VER+CMD+SEQ+LEN(4)+CRC16(2) = 8 字节，即 AA 55 后还有 6 字节。
# （修复前误写为 {10,} 且 len<10 跳过，导致 LEN=0..3 的全部关键短帧被静默漏检。）
UART_RE = re.compile(r"\bAA 55(?:\s+[0-9A-Fa-f]{2}){6,}\b")
HEX_RE = re.compile(r"\b[0-9A-Fa-f]{2}\b")
MIN_UART_FRAME_BYTES = 8
EXPECTED_UART_VECTORS = 36


def parse_hex(text: str) -> bytes:
    return bytes(int(x, 16) for x in HEX_RE.findall(text))


def main() -> int:
    errors: list[str] = []

    # 1. CRC 标准向量
    if crc16_ccitt_false(b"123456789") != 0x29B1:
        errors.append("CRC-16/CCITT-FALSE 标准向量不匹配")
    if crc32_iso_hdlc(b"123456789") != 0xCBF43926:
        errors.append("CRC-32/ISO-HDLC 标准向量不匹配")

    if not DOC.exists():
        print(f"找不到契约文档：{DOC}", file=sys.stderr)
        return 2
    doc_text = DOC.read_text(encoding="utf-8")

    # 2. 提取并校验所有 UART 示例帧（含 LEN=0..3 的短帧）
    doc_frames: list[str] = []
    frame_info: list[tuple[int, int]] = []
    for lineno, line in enumerate(doc_text.splitlines(), 1):
        for m in UART_RE.finditer(line):
            raw = m.group(0)
            data = parse_hex(raw)
            doc_frames.append(" ".join(f"{b:02X}" for b in data))
            if len(data) < MIN_UART_FRAME_BYTES:
                errors.append(f"第 {lineno} 行 UART 帧过短（{len(data)}B）：{raw}")
                continue
            if data[0] != 0xAA or data[1] != 0x55:
                errors.append(f"第 {lineno} 行 SOF 错误：{raw}")
                continue
            ver, cmd, seq, plen = data[2], data[3], data[4], data[5]
            if ver != 0x02:
                errors.append(f"第 {lineno} 行 VER 应为 0x02，实际 0x{ver:02X}：{raw}")
            if cmd not in CMD_TABLE:
                errors.append(f"第 {lineno} 行未知 CMD 0x{cmd:02X}：{raw}")
            else:
                min_len, max_len = CMD_TABLE[cmd][2], CMD_TABLE[cmd][3]
                if cmd in (0x0B, 0x1B):  # OTA_DATA UART 上限 64
                    max_len = 64
                if not (min_len <= plen <= max_len):
                    errors.append(
                        f"第 {lineno} 行 CMD 0x{cmd:02X} LEN={plen} 超出允许范围 {min_len}..{max_len}：{raw}"
                    )
            if plen > 64:
                errors.append(f"第 {lineno} 行 LEN={plen} 超限：{raw}")
            if len(data) != 8 + plen:
                errors.append(f"第 {lineno} 行长度不符 LEN={plen}，实际 {len(data)} 字节：{raw}")
                continue
            calc = crc16_ccitt_false(data[2 : 6 + plen])
            wire = (data[6 + plen] << 8) | data[7 + plen]
            if calc != wire:
                errors.append(
                    f"第 {lineno} 行 CRC 不符：计算 0x{calc:04X}，文档 0x{wire:04X}：{raw}"
                )
            frame_info.append((lineno, cmd))

    doc_unique = set(doc_frames)
    if len(doc_unique) < EXPECTED_UART_VECTORS:
        errors.append(
            f"契约文档唯一 UART 示例帧不足 {EXPECTED_UART_VECTORS} 条（实际 {len(doc_unique)} 条）"
        )

    # 3. 校验 CAN 示例表格（严格按列解析：ID 单元格 / DLC 单元格 / Data 单元格）
    doc_lines = doc_text.splitlines()
    found_can_rows: list[tuple[int, int, str]] = []
    id_cell_re = re.compile(r"^`?(0x[0-9A-Fa-f]+)`?$")
    data_cell_re = re.compile(r"^`?([0-9A-Fa-f ]*)`?$")
    for lineno, line in enumerate(doc_lines, 1):
        s = line.strip()
        if not s.startswith("|") or not s.endswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        for idx in range(len(cells) - 2):
            m_id = id_cell_re.match(cells[idx])
            if not m_id:
                continue
            if not re.fullmatch(r"\d+", cells[idx + 1]):
                continue
            dlc = int(cells[idx + 1])
            if dlc > 8:
                continue
            data_cell = cells[idx + 2]
            if "无数据" in data_cell:
                data_hex = ""
            else:
                m_data = data_cell_re.match(data_cell)
                if not m_data:
                    continue
                data_hex = " ".join(m_data.group(1).split()).upper()
            if data_hex == "" and dlc != 0 and "无数据" not in data_cell:
                continue
            can_id = int(m_id.group(1), 16)
            cmd = CAN_ID_TO_CMD.get(can_id)
            if cmd is None:
                errors.append(f"第 {lineno} 行 CAN 示例 ID 0x{can_id:X} 不在命令表")
                continue
            cname, _, min_len, max_len = CMD_TABLE[cmd]
            if not (min_len <= dlc <= max_len):
                errors.append(
                    f"第 {lineno} 行 CAN 示例 0x{can_id:X} DLC={dlc} 超出 {cname} 允许范围 {min_len}..{max_len}"
                )
            payload = parse_hex(data_hex) if data_hex else b""
            if len(payload) != dlc:
                errors.append(
                    f"第 {lineno} 行 CAN 示例 0x{can_id:X} Data 长度 {len(payload)} != DLC {dlc}"
                )
            found_can_rows.append((can_id, dlc, data_hex))

    for name, can_id, dlc, data_hex in CAN_EXAMPLES:
        expected_hex = " ".join(data_hex.split()).upper()
        if not any(r[0] == can_id and r[1] == dlc and r[2] == expected_hex for r in found_can_rows):
            errors.append(
                f"契约文档缺少严格匹配的 CAN 示例 {name}（0x{can_id:X} / DLC {dlc} / `{expected_hex}`）"
            )
    if len(found_can_rows) < len(CAN_EXAMPLES):
        errors.append(f"契约文档严格解析到的 CAN 示例行不足（{len(found_can_rows)} < {len(CAN_EXAMPLES)}）")

    # 4. 交叉校验 C 测试文件中的 UART 向量与文档一致（必须含全部短帧）
    c_frames: set[str] = set()
    if TEST_PROTOCOL.exists():
        c_text = TEST_PROTOCOL.read_text(encoding="utf-8")
        for m in UART_RE.finditer(c_text):
            data = parse_hex(m.group(0))
            c_frames.add(" ".join(f"{b:02X}" for b in data))
        if len(c_frames) < EXPECTED_UART_VECTORS:
            errors.append(f"test_protocol.c 解析到的 UART 向量不足 {EXPECTED_UART_VECTORS} 条（实际 {len(c_frames)} 条）")
        doc_set = set(doc_frames)
        for f in sorted(c_frames - doc_set):
            errors.append(f"test_protocol.c 帧未出现在契约文档：{f}")
        for f in sorted(doc_set - c_frames):
            errors.append(f"契约文档帧未出现在 test_protocol.c：{f}")
    else:
        errors.append(f"找不到 {TEST_PROTOCOL}")

    if errors:
        print(f"FAIL: 共 {len(errors)} 项校验失败", file=sys.stderr)
        for e in errors:
            print("  - " + e, file=sys.stderr)
        return 1

    short_frames = [f for f in c_frames if len(parse_hex(f)) < 12]
    print(f"CRC-16/CCITT-FALSE 向量 0x29B1 ✓，CRC-32/ISO-HDLC 向量 0xCBF43926 ✓")
    print(
        f"UART 示例帧：文档出现 {len(doc_frames)} 处 / 唯一 {len(doc_unique)} 条"
        f"（含短帧 <12B：{len(short_frames)} 条）：VER=0x02 / CMD-LEN / CRC-16 全部实算通过 ✓"
    )
    print(f"CAN 示例严格表格解析 {len(found_can_rows)} 行：ID / DLC / Data 与命令表一致，期望 {len(CAN_EXAMPLES)} 条全部命中 ✓")
    print(f"test_protocol.c 与契约文档帧向量一致（{len(c_frames)} 条，最短 {min(len(parse_hex(f)) for f in c_frames)} 字节）✓")
    print("ALL VECTORS VERIFIED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
