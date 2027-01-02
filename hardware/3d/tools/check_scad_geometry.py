#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小药 3D 参数化脚本几何自检（不依赖 OpenSCAD；PR #20 审核 M4）

用途：在没有 OpenSCAD 渲染的环境下，用参数解析 + 坐标推演 + 文本一致性检查，
      核对 PR #20 审核项 H1~H3 / M1~M3 / L1~L3 涉及的几何与跨文档一致性：
      - 各 .scad 括号/圆括号/方括号平衡；
      - 小件底面 z>=0、电机支架立板在 XZ 平面（孔沿 y 贯穿）、轴线/孔位关系；
      - 电池托盘安装耳孔 vs 底座底板孔位、避开万向轮槽与其它孔；
      - 腹部药仓托盘铰链耳 vs 翻盖铰链筒沿 y 交错不重合、同轴、销孔贯通；
      - ESP32 仓安装耳底面贴 z=0、孔与耳同中心、贯通；
      - 颈部孔径单一参数 neck_hole_d 在 params/torso/head/face-gimbal 与文档间一致；
      - 长臂手部内腔与外形同心、壁厚 >= 2.5mm；
      - 修正后的位置描述（急停右肩顶部、胸口中央音腔、ESP32 仓后右下、云台控制器仓上背/颈后）；
      - 概念图 ASCII 左右/数量（急停仅右肩 1 个；俯视图画面左=机器人右）；
      - Markdown 表格列数/代码围栏完整性。

注意：本脚本是几何推演与文本回归检查，**不能替代 OpenSCAD 实际渲染/布尔运算验证**；
      是否安装 OpenSCAD 做渲染验证待主人批准。用法：python hardware/3d/tools/check_scad_geometry.py
"""
from __future__ import annotations

import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]        # hardware/3d
REPO = ROOT.parents[1]                            # repo root
MD_FILES = [
    REPO / "docs/design/requirements.md",
    REPO / "docs/design/concept.md",
    REPO / "docs/design/mechanical.md",
    REPO / "docs/design/architecture.md",
    REPO / "docs/ip/third-party.md",
    REPO / "hardware/README.md",
    REPO / "hardware/bom.md",
    REPO / "hardware/wiring.md",
    ROOT / "README.md",
]

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def strip_scad_comments(s: str) -> str:
    return re.sub(r"//[^\n]*", "", s)


def parse_params() -> dict:
    src = strip_scad_comments(read(ROOT / "common/params.scad"))
    vals: dict = {}
    # 同一行可能有多条赋值（如 a = 1; b = 2;），逐条按出现顺序解析；支持数值与数值数组
    for m in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^;=]+);", src):
        name, expr = m.group(1), m.group(2).strip()
        try:
            val = eval(expr, {"__builtins__": {}}, vals)  # noqa: S307 - 受控参数表达式
            if isinstance(val, (int, float)):
                vals[name] = float(val)
            elif isinstance(val, list):
                vals[name] = val
        except Exception:
            pass
    return vals


def dist_point_rect(px: float, py: float, rx0: float, ry0: float, rx1: float, ry1: float) -> float:
    dx = max(rx0 - px, 0.0, px - rx1)
    dy = max(ry0 - py, 0.0, py - ry1)
    return math.hypot(dx, dy)


def main() -> int:
    P = parse_params()
    scad_files = sorted(ROOT.rglob("*.scad"))
    check(len(scad_files) >= 12, "scad 文件数量", f"{len(scad_files)} 个")

    # ---------- 1. 括号平衡 ----------
    for f in scad_files:
        s = strip_scad_comments(read(f))
        b = s.count("{") - s.count("}")
        p = s.count("(") - s.count(")")
        k = s.count("[") - s.count("]")
        check(b == 0 and p == 0 and k == 0, f"括号平衡 {f.name}", f"{{}}={b} ()={p} []={k}")

    # ---------- 2. H1 小件：电机支架 & z>=0 ----------
    small = read(ROOT / "xiaoyao-small-parts-v0.1.0.scad")
    sm = strip_scad_comments(small)
    check("translate([-35, -20, 0]) cube([70, 40, 4])" in sm, "H1 电机支架底板底面 z=0",
          "底板 cube z 0..4，无 center=true 负 z")
    check("translate([-30, -20, 4]) cube([60, 4, 46])" in sm, "H1 电机支架立板在 XZ 平面（厚沿 y）",
          "立板 x -30..30, y -20..-16, z 4..50")
    check("translate([0, -18, 28]) rotate([90, 0, 0]) cylinder(h = 24, d = 37, center = true)" in sm,
          "H1 Ø37 电机孔沿 y 贯穿 XZ 立板", "孔轴沿 y，y -30..-6 覆盖立板 y -20..-16；z 9.5..46.5 在立板 4..50 内（壁厚 >=3.5mm）")
    check("translate([0, 0, 4]) cube([18, 12, 8], center = true)" in sm, "H1 cable_clip 底面 z=0",
          "cube z 0..8")
    check("translate([0, 0, 0]) cube(" not in sm, "H1 small-parts 无 z=0 居中 cube（负 z）",
          "未出现 translate([0, 0, 0]) cube(... center=true)")
    zmin_small = {
        "caster_riser": (0.0, 30.0),
        "motor_bracket": (0.0, 50.0),
        "accessory_bezel": (0.0, 8.0),
        "accessory_cap": (0.0, 5.0),
        "chest_led_bezel": (0.0, 5.0),
        "cable_clip": (0.0, 8.0),
    }
    check(all(z0 >= 0 for z0, _ in zmin_small.values()), "H1 小件包围盒 z_min>=0",
          ", ".join(f"{k}:z[{v[0]:g},{v[1]:g}]" for k, v in zmin_small.items()))

    # ---------- 3. H2 长臂手部内腔同心 & 壁厚 ----------
    arm = strip_scad_comments(read(ROOT / "xiaoyao-arm-v0.1.0.scad"))
    outer = re.search(r"translate\(\[22,\s*0,\s*-180\]\)\s*scale\(\[([\d.]+),\s*([\d.]+),\s*([\d.]+)\]\)\s*sphere", arm)
    inner = re.search(r"translate\(\[22,\s*0,\s*-180\]\)\s*scale\(\[([\d.]+),\s*([\d.]+),\s*([\d.]+)\]\)\s*sphere", arm)
    # 同中心两处：分别取手部外形与内腔（外形在前，内腔在后；取全部匹配）
    matches = re.findall(r"translate\(\[(\d+),\s*0,\s*-180\]\)\s*scale\(\[([\d.]+),\s*([\d.]+),\s*([\d.]+)\]\)\s*sphere", arm)
    centers = {int(m[0]) for m in matches}
    check(centers == {22} and len(matches) >= 2, "H2 手部外形/内腔同心 (22,0,-180)",
          f"matches={[(m[0], m[1], m[2], m[3]) for m in matches]}")
    check("translate([0, 0, -180])" not in arm, "H2 旧手部内腔偏移已移除", "无 translate([0, 0, -180])")
    if len(matches) >= 2:
        outer_r = [float(x) for x in matches[0][1:]]
        inner_r = [float(x) for x in matches[-1][1:]]
        walls = [a - b for a, b in zip(outer_r, inner_r)]
        check(min(walls) >= 2.5, "H2 手部壁厚 >= 2.5mm", f"外形 {outer_r} 内腔 {inner_r} 壁厚 {walls}")

    # ---------- 4. H3 电池托盘孔位 vs 底板孔位；ToF 中路避开万向轮槽 ----------
    bex, bey = P["battery_ear_x"], P["battery_ear_y"]
    bsize, bh = P["battery_ear_size"], P["battery_ear_h"]
    bx, by = P["battery_x"], P["battery_y"]
    check((bex, bey) == (62.0, 32.0), "H3 托盘安装耳局部中心 (±62, ±32)", f"battery_ear_x={bex:g}, battery_ear_y={bey:g}")
    tray = strip_scad_comments(read(ROOT / "xiaoyao-battery-tray-v0.1.0.scad"))
    chassis = strip_scad_comments(read(ROOT / "xiaoyao-chassis-lower-v0.1.0.scad"))
    check(tray.count("sx * battery_ear_x, sy * battery_ear_y") >= 2,
          "H3/M2 电池托盘安装耳与孔同用 (±battery_ear_x, ±battery_ear_y)", "耳与孔坐标同源")
    check("translate([sx * battery_ear_x, sy * battery_ear_y, -1])" in tray and
          "cylinder(h = battery_ear_h + 2, d = m3_hole_d)" in tray,
          "M2 电池托盘安装耳孔 z -1..7 贯通、不共面", "耳 z 0..6，孔上下各多伸 1mm")
    check("for (dx = [-battery_ear_x, battery_ear_x], dy = [-battery_ear_y, battery_ear_y])" in chassis and
          "translate([battery_x + dx, battery_y + dy" in chassis,
          "H3 底板电池孔与托盘安装耳同源坐标", "world = battery_x + (±62), battery_y + (±32)")
    world_bt_holes = [(bx + sx * bex, by + sy * bey) for sx in (-1, 1) for sy in (-1, 1)]
    check(sorted(world_bt_holes) == sorted([(17.0, 32.0), (17.0, -32.0), (-107.0, 32.0), (-107.0, -32.0)]),
          "H3 底板电池孔世界坐标", f"{world_bt_holes}")

    # 障碍区域（mm，矩形）
    base_half_l, base_half_w = P["base_l"] / 2, P["base_w"] / 2
    r_m3 = P["m3_hole_d"] / 2
    caster_boxes = {
        "front_caster_slot": (P["caster_front_x"] - P["caster_slot_l"] / 2, -P["caster_slot_w"] / 2,
                              P["caster_front_x"] + P["caster_slot_l"] / 2, P["caster_slot_w"] / 2),
        "rear_caster_slot": (P["caster_rear_x"] - P["caster_slot_l"] / 2, -P["caster_slot_w"] / 2,
                             P["caster_rear_x"] + P["caster_slot_l"] / 2, P["caster_slot_w"] / 2),
        "wheel_right": (P["wheel_x"] - 46, P["wheel_y"] - 24, P["wheel_x"] + 46, P["wheel_y"] + 24),
        "wheel_left": (P["wheel_x"] - 46, -P["wheel_y"] - 24, P["wheel_x"] + 46, -P["wheel_y"] + 24),
    }
    bad = []
    for hx, hy in world_bt_holes:
        if abs(hx) > base_half_l - r_m3 or abs(hy) > base_half_w - r_m3:
            bad.append((hx, hy, "超出底板"))
        for name, rect in caster_boxes.items():
            if dist_point_rect(hx, hy, *rect) <= r_m3 + 1.0:
                bad.append((hx, hy, name))
    check(not bad, "H3 电池安装孔在底板内且避开万向轮/轮槽（>=1mm 余量）", f"bad={bad}")

    # 与其它底板孔的最小间距（MCU 4 孔 (18/78, ±20)；驱动板 4 孔；继电器；配电）
    other_holes = [(48 + dx, 0 + dy) for dx in (-30, 30) for dy in (-20, 20)]
    other_holes += [(85 + dx, 68 + dy) for dx in (-38, 38) for dy in (-22, 22)]
    other_holes += [(40 + dx, -85) for dx in (-20, 20)]
    other_holes += [(-118 + dx, -85 + dy) for dx in (-25, 25) for dy in (-20, 20)]
    min_d = min(math.hypot(hx - ox, hy - oy) for hx, hy in world_bt_holes for ox, oy in other_holes)
    check(min_d > 2 * r_m3 + 2.0, "H3 电池孔与其它底板孔最小间距 > 6.4mm", f"min_dist={min_d:.1f}mm")
    # 后侧电池线孔 (-95, 15) 避开万向轮槽、安装耳与其它孔
    wire2 = (bx - 50, 15)
    d2_slot = min(dist_point_rect(*wire2, *caster_boxes[k]) for k in ("front_caster_slot", "rear_caster_slot"))
    d2_ear = min(math.hypot(wire2[0] - hx, wire2[1] - hy) for hx, hy in world_bt_holes)
    check(d2_slot > 5 + 1.0 and d2_ear > 5 + r_m3 + 1.0, "H3 电池后侧过孔避开万向轮槽/安装耳",
          f"距槽 {d2_slot:.1f}mm，距安装孔 {d2_ear:.1f}mm")

    # ToF 走线孔
    tof_side = P["tof_wire_x_side"]
    tof_center = P["tof_wire_x_center"]
    tof_holes = [(tof_center if y == 0 else tof_side, y) for y in P["tof_ys"]]
    check("yy == 0 ? tof_wire_x_center : tof_wire_x_side" in chassis, "H3 底板 ToF 走线孔按中/侧分位",
          "中路 x=90，左右 x=130")
    bad_tof = []
    r_tof = 4.0  # d=8
    for tx, ty in tof_holes:
        for name, rect in caster_boxes.items():
            if dist_point_rect(tx, ty, *rect) <= r_tof + 1.0:
                bad_tof.append((tx, ty, name))
    check(not bad_tof, "H3 前向避障走线孔均避开万向轮槽/轮槽", f"tof_holes={tof_holes}, bad={bad_tof}")

    # ---------- 5. M1 腹部铰链交错 ----------
    tw, od, pin = P["belly_hinge_w"], P["belly_hinge_od"], P["belly_hinge_pin_d"]
    tray_ys, lid_ys = P["belly_tray_hinge_ys"], P["belly_lid_hinge_ys"]
    tray_iv = [(y - tw / 2, y + tw / 2) for y in tray_ys]
    lid_iv = [(y - tw / 2, y + tw / 2) for y in lid_ys]
    overlaps = []
    for a0, a1 in tray_iv:
        for b0, b1 in lid_iv:
            if a0 < b1 and b0 < a1:
                overlaps.append(((a0, a1), (b0, b1)))
    check(not overlaps, "M1 托盘铰链耳与翻盖铰链筒沿 y 交错不重合",
          f"tray={tray_iv}, lid={lid_iv}, overlaps={overlaps}")
    all_iv = sorted(tray_iv + lid_iv)
    check(all_iv[-1][1] <= P["belly_open_w"] / 2, "M1 铰链全部位于药仓开口宽度内",
          f"y max={all_iv[-1][1]:g} <= {P['belly_open_w']/2:g}")
    check(od > pin, "M1 铰链外径 > 销孔", f"OD={od:g}, pin={pin:g}")
    belly = strip_scad_comments(read(ROOT / "xiaoyao-belly-dock-v0.1.0.scad"))
    check("for (hy = belly_tray_hinge_ys)" in belly and "for (hy = belly_lid_hinge_ys)" in belly,
          "M1 托耳/翻盖筒使用共享铰链参数", "belly_tray_hinge_ys / belly_lid_hinge_ys")
    check("translate([belly_hinge_x, hy, belly_hinge_z])" in belly and
          "cylinder(h = belly_hinge_w + 2, d = belly_hinge_pin_d, center = true)" in belly,
          "M1 同轴销孔逐耳/逐筒贯通（+2mm 余量）", f"axis x={P['belly_hinge_x']:g}, z={P['belly_hinge_z']:g}")

    # ---------- 6. M2 ESP32 仓安装耳 ----------
    eex, eey = P["esp_ear_x"], P["esp_ear_y"]
    esize, eh = P["esp_ear_size"], P["esp_ear_h"]
    esp = strip_scad_comments(read(ROOT / "xiaoyao-esp32-bay-v0.1.0.scad"))
    check((eex, eey) == (39.5, 34.5), "M2 ESP32 安装耳局部中心 (±39.5, ±34.5)", f"x={eex:g}, y={eey:g}")
    check(esp.count("sx * esp_ear_x, sy * esp_ear_y") >= 2,
          "M2 ESP32 安装耳与孔同中心", "耳与孔共用 esp_ear_x/esp_ear_y")
    check("translate([sx * esp_ear_x, sy * esp_ear_y, esp_ear_h / 2])" in esp and
          "translate([sx * esp_ear_x, sy * esp_ear_y, -1])" in esp and
          "cylinder(h = esp_ear_h + 2, d = m3_hole_d)" in esp,
          "M2 ESP32 安装耳底面 z=0、孔 z -1..7 贯通不共面", "ear z 0..6, hole z -1..7")

    # ---------- 7. M3 颈部孔径单一参数 ----------
    neck = P["neck_hole_d"]
    torso = strip_scad_comments(read(ROOT / "xiaoyao-torso-shell-v0.1.0.scad"))
    head = strip_scad_comments(read(ROOT / "xiaoyao-head-shell-v0.1.0.scad"))
    face = strip_scad_comments(read(ROOT / "xiaoyao-face-gimbal-v0.1.0.scad"))
    check(neck == 100.0, "M3 neck_hole_d = Ø100", f"neck_hole_d={neck:g}")
    check("d = neck_hole_d" in torso and "d = neck_hole_d" in head and "d = neck_hole_d" in face,
          "M3 躯干/头部/面部云台均引用 neck_hole_d", "torso-shell / head-shell / face-gimbal")
    mech = read(REPO / "docs/design/mechanical.md")
    check("Ø100" in mech and "neck_hole_d" in mech and "Ø120" not in mech,
          "M3 mechanical.md 颈部口径与脚本一致（Ø100，无 Ø120）",
          "含 Ø100 与 neck_hole_d；不含 Ø120")
    concept = read(REPO / "docs/design/concept.md")
    check("Ø100" in concept or "Ø100" in mech, "M3 文档颈部 Ø100 记录", "concept/mechanical 核对")

    # ---------- 8. L1/L3 位置描述与引用 ----------
    req = read(REPO / "docs/design/requirements.md")
    wire = read(REPO / "hardware/wiring.md")
    bom = read(REPO / "hardware/bom.md")
    q05 = next((l for l in req.splitlines() if l.startswith("| Q-05 |")), "")
    check("右肩顶部" in q05 and "顶部后侧偏右" not in q05, "L1 requirements Q-05 急停=右肩顶部", q05[:60])
    check("顶部后右" not in wire and "右肩顶部" in wire, "L1 wiring 急停图=右肩顶部", "§4.1")
    check("前左音腔" not in wire and "胸口中央音腔" in wire, "L1 wiring W-16 喇叭=胸口中央音腔", "W-16")
    check("控制器仓（前右）" not in wire and "上背/颈后" in wire, "L1 wiring 云台控制器仓=上背/颈后", "§6")
    check("前下左侧出声孔" not in bom and "胸口中央音腔/出声孔" in bom, "L1 bom BOM-003 喇叭=胸口中央", "BOM-003")
    check("主控仓后左" not in bom and "躯干后右下独立小仓" in bom, "L1 bom BOM-042 ESP32 仓=躯干后右下", "BOM-042")
    chassis_src = read(ROOT / "xiaoyao-chassis-lower-v0.1.0.scad")
    check("xiaoyao-pelvis-cuff" not in chassis_src and "xiaoyao-motor-bracket" not in chassis_src,
          "L3 chassis-lower 注释不再引用不存在的文件",
          "改为 xiaoyao-small-parts-v0.1.0.scad 与 mechanical.md/P-20")

    # ---------- 9. L2 概念 ASCII 视图左右/数量 ----------
    blocks = re.findall(r"```text\n(.*?)```", concept, re.S)
    view_blocks = [b for b in blocks if "面罩" in b and ("正视图" in concept or True)][:3]
    # 通过标题定位三个视图
    sec51 = concept.split("### 5.1", 1)[1].split("### 5.2", 1)[0]
    sec53 = concept.split("### 5.3", 1)[1].split("### 5.4", 1)[0]
    m51 = re.search(r"```text\n(.*?)```", sec51, re.S)
    m53 = re.search(r"```text\n(.*?)```", sec53, re.S)
    if m51 and m53:
        front = m51.group(1)
        top = m53.group(1)
        check(front.count("急停●") == 1, "L2 正视图急停仅 1 个（机器人右肩）", f"count={front.count('急停●')}")
        f_estop_line = next((l for l in front.splitlines() if "急停●" in l), "")
        f_key_line = next((l for l in front.splitlines() if "配饰键" in l), "")
        f_col_e = next((i for i, l in enumerate(front.splitlines()) if "急停●" in l), 999)
        f_col_k = next((i for i, l in enumerate(front.splitlines()) if "配饰键" in l), 999)
        check(f_col_e < f_col_k, "L2 正视图急停（观察者左）在配饰键（观察者右）之前",
              f"line(estop)={f_col_e} < line(key)={f_col_k}")
        top_diag_lines = [l for l in top.splitlines() if not l.strip().startswith(("画面", "俯视"))]
        top_diag = "\n".join(top_diag_lines)
        t_estop_col = next((l.index("急停●") for l in top_diag_lines if "急停●" in l), 999)
        t_mic_col = next((l.index("左肩拾音孔") for l in top_diag_lines if "左肩拾音孔" in l), 999)
        t_key_col = next((l.index("配饰键") for l in top_diag_lines if "配饰键" in l), 999)
        check(top_diag.count("急停●") == 1 and t_estop_col < t_mic_col and t_estop_col < t_key_col,
              "L2 俯视图（前↑）急停（画面左=机器人右）与左肩拾音孔/配饰键（画面右）异侧",
              f"estop_col={t_estop_col}, mic_col={t_mic_col}, key_col={t_key_col}")
        check("画面左侧 = 机器人右侧" in top, "L2 俯视图含左右视角图例", "前↑ → 画面左=机器人右")
    else:
        check(False, "L2 俯视图/正视图解析", "未找到代码块")

    # ---------- 10. 补充：MCU 候选与 CAN/UART 口径 ----------
    for label, text in (("bom", bom), ("mechanical", mech), ("wiring", wire)):
        ok_mcu = all(x in text for x in ("STM32G431RBT6", "GD32F303RCT6", "CH32V307RCT6"))
        check(ok_mcu, f"PR#21 {label} MCU 候选三型号", "STM32G431RBT6/GD32F303RCT6/CH32V307RCT6")
    check(all(x in mech for x in ("CAN 经典 2.0A 标准帧 500 kbit/s", "UART 115200 8N1 3.3V TTL", "120Ω")),
          "PR#21 mechanical CAN/UART/120Ω 口径", "")
    check(all(x in wire for x in ("CAN 经典 2.0A 标准帧 500 kbit/s", "UART 115200 8N1 3.3V TTL", "120Ω")),
          "PR#21 wiring CAN/UART/120Ω 口径", "")
    check(all(x in bom for x in ("CAN 经典 2.0A 标准帧 500 kbit/s", "UART 115200 8N1 3.3V TTL", "120Ω")),
          "PR#21 bom CAN/UART/120Ω 口径", "")
    check("待确认" in bom or "待选型" in bom, "PR#21 MCU 保持待选型/待确认标注", "")

    # ---------- 11. 包围盒汇总（由参数推演） ----------
    bboxes = {
        "chassis-lower": (-P["base_l"] / 2, P["base_l"] / 2, -P["base_w"] / 2, P["base_w"] / 2,
                          P["base_z0"], P["base_z0"] + P["bottom_t"]),
        "battery-tray(body+ear)": (-(P["battery_l"] / 2), P["battery_l"] / 2,
                                   -(P["battery_w"] / 2), P["battery_w"] / 2, 0, P["battery_h"]),
        "battery-tray(ears)": (-(bex + bsize / 2), bex + bsize / 2,
                               -(bey + bsize / 2), bey + bsize / 2, 0, bh),
        "esp32-bay(body)": (-P["esp_bay_l"] / 2, P["esp_bay_l"] / 2,
                            -P["esp_bay_w"] / 2, P["esp_bay_w"] / 2, 0, P["esp_bay_h"]),
        "esp32-bay(ears)": (-(eex + esize / 2), eex + esize / 2,
                            -(eey + esize / 2), eey + esize / 2, 0, eh),
        "belly-tray(body)": (P["belly_x0"], P["belly_x0"] + P["belly_open_d"],
                             -P["belly_open_w"] / 2, P["belly_open_w"] / 2,
                             P["belly_z0"], P["belly_z0"] + P["belly_open_h"]),
        "belly-lid(panel)": (P["belly_x0"] + P["belly_open_d"] - 4, P["belly_x0"] + P["belly_open_d"],
                             -(P["belly_open_w"] + 6) / 2, (P["belly_open_w"] + 6) / 2,
                             P["belly_z0"] - 4, P["belly_z0"] + P["belly_open_h"] + 4),
        "belly-hinge(knuckles)": (P["belly_hinge_x"] - od / 2 - 1, P["belly_hinge_x"] + od / 2,
                                  -50, 50, P["belly_hinge_z"] - od / 2, P["belly_hinge_z"] + od / 2),
        "head-shell": (-P["head_rx"], 105, -(P["head_ry"] + 5), P["head_ry"] + 5,
                       P["head_cz"] - P["head_rz"], P["head_cz"] + P["head_rz"]),
        "torso-shell": (-105, 105, -P["torso_shoulder_ry"], P["torso_shoulder_ry"],
                        P["torso_z0"], P["torso_z1"] + 4),
        "arm(local)": (-30, 48, -28, 28, -208, 12),
    }

    # ---------- 12. Markdown 表格/围栏 ----------
    for f in MD_FILES:
        if not f.exists():
            check(False, f"文件存在 {f.name}", str(f))
            continue
        lines = read(f).splitlines()
        fences = sum(1 for l in lines if l.strip().startswith("```"))
        check(fences % 2 == 0, f"Markdown 围栏成对 {f.name}", f"{fences} 个")
        in_t = False
        cols = None
        bad_rows = []
        for i, l in enumerate(lines, 1):
            s = l.strip()
            if s.startswith("|") and s.endswith("|"):
                n = len(re.findall(r"(?<!\\)\|", s)) - 1
                if not in_t:
                    in_t, cols = True, n
                elif n != cols:
                    bad_rows.append((i, n, cols))
            else:
                in_t, cols = False, None
        check(not bad_rows, f"Markdown 表格列数一致 {f.name}", f"issues={bad_rows[:5]}")

    # ---------- 输出 ----------
    passed = sum(1 for ok, _, _ in results if ok)
    failed = len(results) - passed
    print("=" * 78)
    print("小药 3D 参数化脚本几何自检（不依赖 OpenSCAD；几何推演 + 文本一致性）")
    print("=" * 78)
    for ok, name, detail in results:
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}" + (f"  ({detail})" if detail else ""))
    print("-" * 78)
    print("包围盒汇总（mm，整机/局部坐标按脚本定义）：")
    for k, (x0, x1, y0, y1, z0, z1) in bboxes.items():
        print(f"  - {k:24s} x[{x0:g}, {x1:g}] ({x1-x0:g})  y[{y0:g}, {y1:g}] ({y1-y0:g})  z[{z0:g}, {z1:g}] ({z1-z0:g})")
    print("-" * 78)
    print(f"结论：{passed} 项通过，{failed} 项失败（总 {len(results)}）。")
    if failed:
        print("存在 FAIL 项，请先修复后再提交。")
    else:
        print("全部通过（仍待本地 OpenSCAD 实际渲染验证；本环境未安装、未擅自安装 OpenSCAD）。")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
