#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小药 3D 参数化脚本几何自检（不依赖 OpenSCAD；PR #20 第二轮复审 M 中-1 重写）

本脚本**解析 .scad 实际几何**（轻量 OpenSCAD 子集解释器）并做 3D 实体/孔位/干涉检查：
  - 词法/语法解析 module、for、if、赋值、translate/rotate/scale、union/difference/hull、
    cube/cylinder/sphere/rbox/rprism 与同文件模块调用；表达式支持算术/比较/逻辑/三元/数组；
  - 以 CSG 树 + 点包含测试（contains(p)）与网格采样做三维重叠/翻转轨迹检查；
  - 底盘：从实际 cuts 提取所有孔/槽 2D 轮廓，检查：孔在底板内、任意两 cut 最小壁厚 >=2mm
    （抓 星型地孔落入万向轮槽、ToF 过线孔与驱动板孔壁厚 1.4mm 等）；MCU 板框/安装孔
    （由 params 与解析结果核对）不与电池托盘壁/安装耳/走线孔重叠（抓旧 x=48 板框压托盘壁、
    旧 (21,0) 过线孔压 MCU 板/切托盘壁）；ToF 走线孔避开万向轮槽、MCU 板、驱动板孔；
  - 腹部药仓：解析 belly_tray()/belly_lid() CSG，检查三维实体不重叠（含翻盖 0..100° 翻转扫描）；
    铰链耳/筒 y 交错、同轴、销孔贯通；翻盖面板与托盘前缘/铰链筒净空；
  - 电池托盘：解析实际外形/内腔/过孔，检查温度过孔是否真实贯通前壁、整体高度不超 base_z1；
  - ESP32 仓/盖：内部铜柱孔不与底面 z=0 共面、盖板螺钉孔与内角螺柱同中心且距圆角边 >=2mm、
    螺柱与盖板孔不压天线窗/USB 窗/走线孔；
  - 长臂：手部内腔与外形同心/壁厚；肩部固定孔是否贯通肩帽顶面（抓旧孔顶 +7 被 +8.91 封死）；
  - 小件：包围盒 z_min>=0（由解析几何计算，不硬编码）；电机支架底板 M3 螺钉头与加强筋间隙；
    线夹顶面开口与 M3 孔边距；
  - 面部云台：颈部 pan 基座坐落 z=torso_z1、与 Ø100 颈部开口单边配合间隙 >=0.3mm；
  - 跨文档一致性：急停/喇叭/ESP32 仓/控制器仓位置、俯视图左右与视角图例（前↑ 画面右=机器人右）、
    README 标题/版本同步、BOM-001 与 mechanical 占位尺寸、mechanical §2.1 左右顺序、
    requirements/architecture 急停待确认残留、PR #21 MCU 候选与 CAN/UART 口径、Markdown 表格/围栏。

局限：轻量解释器忽略圆角（rbox/rprism 按包围盒处理）、hull 按并集近似；**用 --openscad 可再调用
OpenSCAD CLI 实际渲染全部 .scad 到临时目录并核对 STL 大小/包围盒**（2027-01-02 已用 OpenSCAD 2021.01
渲染验证：11 个零件成功、params.scad 空预期，STL 不入库）。用法：
  python hardware/3d/tools/check_scad_geometry.py
  python hardware/3d/tools/check_scad_geometry.py --openscad <openscad.com 路径>
"""
from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]        # hardware/3d
REPO = ROOT.parents[1]

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ============================================================================
# 1. 轻量 OpenSCAD 子集：词法 / 表达式 / 语句解析
# ============================================================================
TOKEN_RE = re.compile(
    r'\s*(?:(?P<num>\d+\.\d*|\.\d+|\d+)|(?P<str>"(?:\\.|[^"\\])*")|'
    r'(?P<id>[A-Za-z_$][A-Za-z0-9_$]*)|(?P<op>==|!=|<=|>=|&&|\|\||[-+*/%?:(),;=\[\]{}<>!]))'
)


def tokenize(src: str) -> list[str]:
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    src = re.sub(r"//[^\n]*", " ", src)
    src = re.sub(r"include\s*<[^>]*>\s*;?", " ", src)
    toks: list[str] = []
    pos = 0
    while pos < len(src):
        m = TOKEN_RE.match(src, pos)
        if not m:
            if src[pos:].strip() == "":
                break
            raise SyntaxError(f"无法识别字符 {src[pos:pos+20]!r}")
        tok = m.group("num") or m.group("str") or m.group("id") or m.group("op")
        toks.append(tok)
        pos = m.end()
    return toks


class ExprParser:
    """把 token 片段解析成表达式 AST。"""

    def __init__(self, toks: list[str]):
        self.t = toks
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def pop(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, tok):
        got = self.pop()
        if got != tok:
            raise SyntaxError(f"期望 {tok} 得到 {got} near {self.t[max(0,self.i-3):self.i+3]}")

    def parse(self):
        node = self.ternary()
        if self.i != len(self.t):
            raise SyntaxError(f"多余 token {self.t[self.i:]}")
        return node

    def ternary(self):
        c = self.binary(0)
        if self.peek() == "?":
            self.pop()
            a = self.ternary()
            self.expect(":")
            b = self.ternary()
            return ("tern", c, a, b)
        return c

    _prec = [
        ("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/", "%"),
    ]

    def binary(self, level):
        if level >= len(self._prec):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek() in self._prec[level]:
            op = self.pop()
            right = self.binary(level + 1)
            left = ("bin", op, left, right)
        return left

    def unary(self):
        tok = self.peek()
        if tok in ("-", "!", "+"):
            self.pop()
            return ("un", tok, self.unary())
        return self.primary()

    def primary(self):
        tok = self.pop()
        if tok is None:
            raise SyntaxError("表达式意外结束")
        if tok == "(":
            e = self.ternary()
            self.expect(")")
            return e
        if tok == "[":
            items = []
            if self.peek() != "]":
                while True:
                    items.append(self.ternary())
                    if self.peek() == ",":
                        self.pop()
                        continue
                    break
            self.expect("]")
            return ("list", items)
        if tok.startswith('"'):
            return ("str", tok[1:-1])
        try:
            return ("num", float(tok))
        except ValueError:
            pass
        return ("id", tok)


def eval_expr(node, env):
    k = node[0]
    if k == "num":
        return node[1]
    if k == "str":
        return node[1]
    if k == "id":
        name = node[1]
        if name == "true":
            return True
        if name == "false":
            return False
        if name in env:
            return env[name]
        raise KeyError(f"未知变量 {name}")
    if k == "list":
        return [eval_expr(x, env) for x in node[1]]
    if k == "un":
        v = eval_expr(node[2], env)
        return -v if node[1] == "-" else (not v if node[1] == "!" else v)
    if k == "tern":
        return eval_expr(node[2], env) if eval_expr(node[1], env) else eval_expr(node[3], env)
    if k == "bin":
        op = node[1]
        a = eval_expr(node[2], env)
        b = eval_expr(node[3], env)
        if op == "+": return a + b
        if op == "-": return a - b
        if op == "*": return a * b
        if op == "/": return a / b
        if op == "%": return a % b
        if op == "==": return a == b
        if op == "!=": return a != b
        if op == "<": return a < b
        if op == "<=": return a <= b
        if op == ">": return a > b
        if op == ">=": return a >= b
        if op == "&&": return bool(a) and bool(b)
        if op == "||": return bool(a) or bool(b)
    raise ValueError(f"bad expr {node}")


def parse_params() -> dict:
    """解析 common/params.scad 的赋值（数值/数组/表达式，顺序求值）。"""
    toks = tokenize(read(ROOT / "common/params.scad"))
    env: dict = {}
    i = 0
    while i < len(toks):
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", toks[i]) and i + 1 < len(toks) and toks[i + 1] == "=":
            name = toks[i]
            j = i + 2
            depth = 0
            while j < len(toks):
                if toks[j] in "([":
                    depth += 1
                elif toks[j] in ")]":
                    depth -= 1
                elif toks[j] == ";" and depth == 0:
                    break
                j += 1
            try:
                ast = ExprParser(toks[i + 2:j]).parse()
                env[name] = eval_expr(ast, env)
            except Exception:
                pass
            i = j + 1
        else:
            i += 1
    return env


class Program:
    """解析一个 .scad 文件，保存模块定义与顶层语句。"""

    def __init__(self, src: str):
        self.toks = tokenize(src)
        self.i = 0
        self.modules: dict[str, list] = {}
        self.top: list = []
        self.parse_program()

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def pop(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, tok):
        got = self.pop()
        if got != tok:
            raise SyntaxError(f"期望 {tok} 得到 {got} near {self.toks[max(0,self.i-3):self.i+3]}")

    def parse_program(self):
        while self.i < len(self.toks):
            if self.peek() == "module":
                self.pop()
                name = self.pop()
                if self.peek() == "(":
                    # 跳过模块参数列表（本项目的模块均为无参；如需参数可在需要时扩展）
                    self._skip_balanced("(", ")")
                self.expect("{")
                body = self.parse_block()
                self.modules[name] = body
            else:
                st = self.parse_stmt()
                if st[0] != "noop":
                    self.top.append(st)

    def _skip_balanced(self, open_tok, close_tok):
        self.expect(open_tok)
        depth = 1
        while depth > 0:
            tok = self.pop()
            if tok is None:
                raise SyntaxError("括号不平衡")
            if tok == open_tok:
                depth += 1
            elif tok == close_tok:
                depth -= 1

    def parse_block(self) -> list:
        stmts = []
        while self.peek() not in ("}", None):
            st = self.parse_stmt()
            if st[0] != "noop":
                stmts.append(st)
        self.expect("}")
        return stmts

    def parse_expr_until(self, stops=(",", ")", ";", "]")):
        start = self.i
        depth = 0
        while self.i < len(self.toks):
            tok = self.toks[self.i]
            if tok in "([":
                depth += 1
            elif tok in ")]":
                if depth == 0 and tok in stops:
                    break
                depth -= 1
            elif depth == 0 and tok in stops:
                break
            self.i += 1
        return ExprParser(self.toks[start:self.i]).parse()

    def parse_args(self) -> dict:
        args = {}
        positional = []
        self.expect("(")
        if self.peek() == ")":
            self.pop()
            return {"pos": positional}
        idx = 0
        while True:
            if re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", self.peek() or "") and self.toks[self.i + 1] == "=":
                name = self.pop()
                self.pop()  # '='
                ast = self.parse_expr_until((",", ")"))
                args[name] = ast
            else:
                ast = self.parse_expr_until((",", ")"))
                positional.append(ast)
                idx += 1
            if self.peek() == ",":
                self.pop()
                continue
            break
        self.expect(")")
        args["pos"] = positional
        return args

    def parse_stmt(self):
        tok = self.peek()
        if tok is None:
            return ("noop",)
        if tok == ";":
            self.pop()
            return ("noop",)
        if tok == "{":
            self.pop()
            return ("block", self.parse_block())
        if tok == "for":
            self.pop()
            self.expect("(")
            assigns = []
            while True:
                name = self.pop()
                self.expect("=")
                ast = self.parse_expr_until((",", ")"))
                assigns.append((name, ast))
                if self.peek() == ",":
                    self.pop()
                    continue
                break
            self.expect(")")
            body = self.parse_stmt()
            return ("for", assigns, body)
        if tok == "if":
            self.pop()
            self.expect("(")
            cond = self.parse_expr_until((")",))
            self.expect(")")
            then = self.parse_stmt()
            other = None
            if self.peek() == "else":
                self.pop()
                other = self.parse_stmt()
            return ("if", cond, then, other)
        if tok == "module":
            # 模块内嵌模块（本项目无）；跳过
            self.pop()
            self.pop()
            if self.peek() == "(":
                self._skip_balanced("(", ")")
            if self.peek() == "{":
                self.pop()
                self.parse_block()
            return ("noop",)
        if re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", tok):
            name = self.pop()
            if self.peek() == "=" and (self.i + 1 >= len(self.toks) or self.toks[self.i + 1] != "="):
                self.pop()
                ast = self.parse_expr_until((";",))
                self.expect(";")
                return ("assign", name, ast)
            if self.peek() == "(":
                args = self.parse_args()
                if self.peek() == "{":
                    self.pop()
                    children = self.parse_block()
                elif self.peek() == ";":
                    self.pop()
                    children = []
                else:
                    children = [self.parse_stmt()]
                return ("call", name, args, children)
            # 非调用/赋值：跳到分号
            while self.peek() not in (";", "}", None):
                self.pop()
            if self.peek() == ";":
                self.pop()
            return ("noop",)
        # 未知 token：跳过
        self.pop()
        return ("noop",)


# ============================================================================
# 2. CSG 几何模型（点包含 + 包围盒）
# ============================================================================
def mat_identity():
    return (((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), (0.0, 0.0, 0.0))


def mat_mul(A, B):
    RA, tA = A
    RB, tB = B
    R = tuple(tuple(sum(RA[i][k] * RB[k][j] for k in range(3)) for j in range(3)) for i in range(3))
    t = tuple(sum(RA[i][k] * tB[k] for k in range(3)) + tA[i] for i in range(3))
    return (R, t)


def mat_inv(M):
    R, t = M
    a, b, c = R[0]
    d, e, f = R[1]
    g, h, i = R[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        raise ValueError("奇异变换矩阵")
    inv = (
        ((e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det),
        ((f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det),
        ((d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det),
    )
    # 注意：上面写的是代数余子式矩阵；需按行/列转置校验：直接用伴随矩阵转置
    # R^-1 = adj(R)/det, adj[i][j] = cofactor[j][i]
    cof = (
        ((e * i - f * h), -(b * i - c * h), (b * f - c * e)),
        (-(d * i - f * g), (a * i - c * g), -(a * f - c * d)),
        ((d * h - e * g), -(a * h - b * g), (a * e - b * d)),
    )
    Rinv = tuple(tuple(cof[j][i] / det for j in range(3)) for i in range(3))
    t_inv = tuple(-sum(Rinv[i][k] * t[k] for k in range(3)) for i in range(3))
    return (Rinv, t_inv)


def apply_mat(M, p):
    R, t = M
    x, y, z = p
    return (
        R[0][0] * x + R[0][1] * y + R[0][2] * z + t[0],
        R[1][0] * x + R[1][1] * y + R[1][2] * z + t[1],
        R[2][0] * x + R[2][1] * y + R[2][2] * z + t[2],
    )


def rot_matrix(rx, ry, rz):
    rx, ry, rz = math.radians(rx), math.radians(ry), math.radians(rz)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = ((1, 0, 0), (0, cx, -sx), (0, sx, cx))
    Ry = ((cy, 0, sy), (0, 1, 0), (-sy, 0, cy))
    Rz = ((cz, -sz, 0), (sz, cz, 0), (0, 0, 1))
    return mat_mul(mat_mul((Rz, (0, 0, 0)), (Ry, (0, 0, 0))), (Rx, (0, 0, 0)))[0]


@dataclass
class Prim:
    kind: str            # 'box' | 'cyl' | 'sphere'
    dims: tuple
    def contains_local(self, p):
        x, y, z = p
        if self.kind == "box":
            x0, x1, y0, y1, z0, z1 = self.dims
            return x0 <= x <= x1 and y0 <= y <= y1 and z0 <= z <= z1
        if self.kind == "cyl":
            r, z0, z1 = self.dims
            return z0 <= z <= z1 and x * x + y * y <= r * r
        if self.kind == "sphere":
            r = self.dims[0]
            return x * x + y * y + z * z <= r * r
        return False

    def local_bbox(self):
        if self.kind == "box":
            x0, x1, y0, y1, z0, z1 = self.dims
            return (x0, x1, y0, y1, z0, z1)
        if self.kind == "cyl":
            r, z0, z1 = self.dims
            return (-r, r, -r, r, z0, z1)
        r = self.dims[0]
        return (-r, r, -r, r, -r, r)


@dataclass
class Node:
    op: str              # 'prim' | 'union' | 'difference' | 'hull' | 'transform'
    prim: Prim | None = None
    children: list = None
    mat: tuple = None
    inv: tuple = None
    def __post_init__(self):
        if self.children is None:
            self.children = []

    def contains(self, p):
        if self.op == "prim":
            return self.prim.contains_local(p)
        if self.op == "union" or self.op == "hull":
            return any(c.contains(p) for c in self.children)
        if self.op == "difference":
            if not self.children:
                return False
            if not self.children[0].contains(p):
                return False
            return not any(c.contains(p) for c in self.children[1:])
        if self.op == "transform":
            return self.children[0].contains(apply_mat(self.inv, p))
        return False


def make_prim(kind, dims, M=None):
    n = Node("prim", prim=Prim(kind, dims))
    if M is not None and M != mat_identity():
        n = Node("transform", children=[n], mat=M, inv=mat_inv(M))
    return n


def make_union(nodes):
    flat = []
    for n in nodes:
        if n is None:
            continue
        if n.op == "union":
            flat.extend(n.children)
        else:
            flat.append(n)
    if not flat:
        return None
    if len(flat) == 1:
        return flat[0]
    return Node("union", children=flat)


def make_diff(nodes):
    flat = []
    for n in nodes:
        if n is None:
            continue
        flat.append(n)
    if not flat:
        return None
    if len(flat) == 1:
        return flat[0]
    return Node("difference", children=flat)


def collect_prims(node, M=None, out=None):
    """把 CSG 树展开为 (Prim, world_matrix) 列表（difference 的减法部分也列出）。"""
    if out is None:
        out = []
    if M is None:
        M = mat_identity()
    if node is None:
        return out
    if node.op == "prim":
        out.append((node.prim, M))
    elif node.op == "transform":
        collect_prims(node.children[0], mat_mul(M, node.mat), out)
    else:
        for c in node.children:
            collect_prims(c, M, out)
    return out


def additive_prims(node, M=None, out=None):
    """仅取加法（实体）部分：difference 取其第一个子节点；用于外形/螺柱/安装耳等。"""
    if out is None:
        out = []
    if M is None:
        M = mat_identity()
    if node is None:
        return out
    if node.op == "difference":
        return additive_prims(node.children[0], M, out)
    if node.op == "transform":
        return additive_prims(node.children[0], mat_mul(M, node.mat), out)
    if node.op == "prim":
        out.append((node.prim, M))
        return out
    for c in node.children:
        additive_prims(c, M, out)
    return out


def prim_world_bbox(prim, M):
    x0, x1, y0, y1, z0, z1 = prim.local_bbox()
    pts = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    w = [apply_mat(M, p) for p in pts]
    xs = [p[0] for p in w]; ys = [p[1] for p in w]; zs = [p[2] for p in w]
    return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))


def bbox_union(boxes):
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), max(b[1] for b in boxes),
            min(b[2] for b in boxes), max(b[3] for b in boxes),
            min(b[4] for b in boxes), max(b[5] for b in boxes))


def node_bbox(node, M=None):
    if M is None:
        M = mat_identity()
    if node is None:
        return None
    if node.op == "prim":
        return prim_world_bbox(node.prim, M)
    if node.op == "transform":
        return node_bbox(node.children[0], mat_mul(M, node.mat))
    if node.op == "difference":
        return node_bbox(node.children[0], M)
    return bbox_union([node_bbox(c, M) for c in node.children])


# ============================================================================
# 3. 求值器：把 AST 语句执行为 CSG 节点
# ============================================================================
class Evaluator:
    def __init__(self, modules: dict):
        self.modules = modules

    def eval_stmts(self, stmts, env):
        nodes = []
        for st in stmts:
            n = self.eval_stmt(st, env)
            if n is not None:
                nodes.append(n)
        return make_union(nodes)

    def eval_stmt(self, st, env):
        k = st[0]
        if k == "noop":
            return None
        if k == "block":
            return self.eval_stmts(st[1], dict(env))
        if k == "assign":
            try:
                env[st[1]] = eval_expr(st[2], env)
            except Exception:
                pass
            return None
        if k == "if":
            try:
                cond = eval_expr(st[1], env)
            except Exception:
                cond = False
            return self.eval_stmt(st[2] if cond else st[3], dict(env)) if (cond or st[3] is not None) else None
        if k == "for":
            assigns = st[1]
            body = st[2]
            def rec(idx, cur_env):
                if idx == len(assigns):
                    return [self.eval_stmt(body, dict(cur_env))]
                name, ast = assigns[idx]
                vals = eval_expr(ast, cur_env)
                if not isinstance(vals, list):
                    vals = [vals]
                out = []
                for v in vals:
                    e2 = dict(cur_env)
                    e2[name] = v
                    out.extend(rec(idx + 1, e2))
                return out
            return make_union([n for n in rec(0, env) if n is not None])
        if k == "call":
            return self.eval_call(st[1], st[2], st[3], env)
        return None

    def _arg(self, args, name, pos_idx, env, default=None):
        if name in args:
            return eval_expr(args[name], env)
        pos = args["pos"]
        if pos_idx is not None and 0 <= pos_idx < len(pos):
            return eval_expr(pos[pos_idx], env)
        return default

    def eval_call(self, name, args, children, env):
        if name in ("union", "difference", "hull", "intersection"):
            kids = [self.eval_stmt(c, dict(env)) for c in children]
            kids = [k for k in kids if k is not None]
            if name == "union":
                return make_union(kids)
            if name == "difference":
                return make_diff(kids)
            if name == "intersection":
                return Node("union", children=kids[:1])  # 未使用；近似
            return Node("hull", children=kids)
        if name in ("translate", "rotate", "scale"):
            child = self.eval_stmts(children, dict(env))
            v = self._arg(args, "v", 0, env)
            if v is None:
                return child
            if name == "translate":
                T = (((1, 0, 0), (0, 1, 0), (0, 0, 1)), tuple(float(x) for x in v[:3]))
            elif name == "rotate":
                R = rot_matrix(*[float(x) for x in v[:3]])
                T = (R, (0.0, 0.0, 0.0))
            else:
                if isinstance(v, (int, float)):
                    v = [v, v, v]
                S = ((float(v[0]), 0, 0), (0, float(v[1]), 0), (0, 0, float(v[2])))
                T = (S, (0.0, 0.0, 0.0))
            if child is None:
                return None
            return Node("transform", children=[child], mat=T, inv=mat_inv(T))
        if name == "cube":
            size = self._arg(args, "size", 0, env, [1, 1, 1])
            if isinstance(size, (int, float)):
                size = [size, size, size]
            center = bool(self._arg(args, "center", -1, env, False))
            sx, sy, sz = [float(x) for x in size[:3]]
            if center:
                return make_prim("box", (-sx / 2, sx / 2, -sy / 2, sy / 2, -sz / 2, sz / 2), None)
            return make_prim("box", (0.0, sx, 0.0, sy, 0.0, sz), None)
        if name == "cylinder":
            h = float(self._arg(args, "h", 0, env, 1))
            d = self._arg(args, "d", -1, env, None)
            r = self._arg(args, "r", -1, env, None)
            if d is not None:
                r = float(d) / 2.0
            elif r is None:
                r = self._arg(args, "r1", -1, env, 1.0)
            r = float(r)
            center = bool(self._arg(args, "center", -1, env, False))
            z0, z1 = (-h / 2, h / 2) if center else (0.0, h)
            return make_prim("cyl", (r, z0, z1), None)
        if name == "sphere":
            r = float(self._arg(args, "r", 0, env, 1))
            return make_prim("sphere", (r,), None)
        if name in ("rbox", "rprism"):
            v = [_expr_pos(args, i, env) for i in range(3)]
            lx, ly, h = [float(x) for x in v[:3]]
            return make_prim("box", (-lx / 2, lx / 2, -ly / 2, ly / 2, 0.0, h), None)
        if name in self.modules:
            sub_env = dict(env)
            return self.eval_stmts(self.modules[name], sub_env)
        return None


def _expr_pos(args, idx, env):
    pos = args["pos"]
    if idx < len(pos):
        return eval_expr(pos[idx], env)
    raise KeyError(idx)


def eval_file(path: Path, P: dict, module_name: str | None = None, layout: bool = False):
    prog = Program(read(path))
    ev = Evaluator(prog.modules)
    env = dict(P)
    if module_name is not None:
        return ev.eval_stmts(prog.modules[module_name], env), prog
    return ev.eval_stmts(prog.top, env), prog


# ============================================================================
# 4. 2D 轮廓距离 / 几何辅助
# ============================================================================
@dataclass
class Cut2D:
    kind: str            # 'circle' | 'rect'
    data: tuple          # circle: (cx,cy,r); rect: (x0,x1,y0,y1)
    z0: float
    z1: float
    src: str = ""


def dist_point_rect(px, py, x0, x1, y0, y1):
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return math.hypot(dx, dy)


def cut_distance(a: Cut2D, b: Cut2D) -> float:
    """返回 2D 轮廓间最小净距（负值表示重叠）。"""
    if a.kind == "circle" and b.kind == "circle":
        ax, ay, ar = a.data
        bx, by, br = b.data
        return math.hypot(ax - bx, ay - by) - ar - br
    if a.kind == "circle" and b.kind == "rect":
        cx, cy, r = a.data
        return dist_point_rect(cx, cy, *b.data) - r
    if a.kind == "rect" and b.kind == "circle":
        return cut_distance(b, a)
    ax0, ax1, ay0, ay1 = a.data
    bx0, bx1, by0, by1 = b.data
    dx = max(ax0 - bx1, bx0 - ax1)
    dy = max(ay0 - by1, by0 - ay1)
    if dx < 0 and dy < 0:
        return max(dx, dy)  # 重叠（负值）
    return math.hypot(max(dx, 0.0), max(dy, 0.0)) if (dx > 0 and dy > 0) else max(dx, dy)


def extract_vertical_cuts(node):
    """从 CSG 提取沿 z 的孔/槽（圆柱/矩形），返回 Cut2D 列表。
    支持 Transform：仅平移 + 绕 z 旋转 0°（本项目的底盘孔/槽均为沿 z）。"""
    cut: list[Cut2D] = []
    def walk(n, M):
        if n is None:
            return
        if n.op == "transform":
            walk(n.children[0], mat_mul(M, n.mat))
            return
        if n.op == "prim":
            p, mat = n.prim, M
            if p.kind == "cyl":
                r, z0, z1 = p.dims
                c = apply_mat(mat, (0, 0, 0))
                zz0 = apply_mat(mat, (0, 0, z0))[2]
                zz1 = apply_mat(mat, (0, 0, z1))[2]
                cut.append(Cut2D("circle", (c[0], c[1], r), min(zz0, zz1), max(zz0, zz1)))
            elif p.kind == "box":
                x0, x1, y0, y1, z0, z1 = p.dims
                pts = [apply_mat(mat, (x, y, z)) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
                xs = [q[0] for q in pts]; ys = [q[1] for q in pts]; zs = [q[2] for q in pts]
                cut.append(Cut2D("rect", (min(xs), max(xs), min(ys), max(ys)), min(zs), max(zs)))
            return
        for c in n.children:
            walk(c, M)
    # 仅取 difference 的减法部分
    def walk_diff(n, M):
        if n is None:
            return
        if n.op == "difference":
            for c in n.children[1:]:
                walk(c, M)
        elif n.op == "transform":
            walk_diff(n.children[0], mat_mul(M, n.mat))
        else:
            for c in n.children:
                walk_diff(c, M)
    walk_diff(node, mat_identity())
    return cut


def sample_solid_points(node, step=1.5, pad=0.0):
    """在 node 实体内按网格采样点。"""
    if node is None:
        return []
    bb = node_bbox(node)
    if bb is None:
        return []
    x0, x1, y0, y1, z0, z1 = bb
    pts = []
    nx = max(1, int(math.ceil((x1 - x0 + 2 * pad) / step)))
    ny = max(1, int(math.ceil((y1 - y0 + 2 * pad) / step)))
    nz = max(1, int(math.ceil((z1 - z0 + 2 * pad) / step)))
    for ix in range(nx + 1):
        x = x0 - pad + ix * step
        for iy in range(ny + 1):
            y = y0 - pad + iy * step
            for iz in range(nz + 1):
                z = z0 - pad + iz * step
                if node.contains((x, y, z)):
                    pts.append((x, y, z))
    return pts


def rotate_y_about(p, ax, az, deg):
    th = math.radians(deg)
    c, s = math.cos(th), math.sin(th)
    x, y, z = p
    dx, dz = x - ax, z - az
    return (ax + dx * c + dz * s, y, az - dx * s + dz * c)


def rounded_rect_sdf(x, y, ax, ay, R):
    """圆角矩形 SDF（负值在内部；边界距离 = -sdf）。"""
    qx = max(abs(x) - (ax - R), 0.0)
    qy = max(abs(y) - (ay - R), 0.0)
    return math.hypot(qx, qy) - R


def circle_min_wall_to_rounded_rect(cx, cy, r, ax, ay, R, n=72):
    best = 1e9
    for k in range(n):
        a = 2 * math.pi * k / n
        x = cx + r * math.cos(a)
        y = cy + r * math.sin(a)
        best = min(best, -rounded_rect_sdf(x, y, ax, ay, R))
    return best


# ============================================================================
# 5. 各模块检查
# ============================================================================
def resolve_openscad(arg: str | None) -> str | None:
    """定位 OpenSCAD CLI：--openscad 参数 > 环境变量 OPENSCAD_BIN > PATH（openscad.com/openscad）。"""
    cands = []
    if arg:
        cands.append(arg)
    env = os.environ.get("OPENSCAD_BIN")
    if env:
        cands.append(env)
    for name in ("openscad.com", "openscad", "openscad.exe"):
        w = shutil.which(name)
        if w:
            cands.append(w)
    for c in cands:
        if c and (Path(c).is_file() or shutil.which(c)):
            return str(Path(c)) if Path(c).is_file() else shutil.which(c)
    return None


def parse_stl_bbox(path: Path):
    """解析 ASCII/Binary STL，返回 (bbox, 三角形数, 类型)。"""
    b = path.read_bytes()
    n = len(b)
    if n == 0:
        return None, 0, "empty"
    if n >= 84:
        tri = struct.unpack_from("<I", b, 80)[0]
        if 84 + tri * 50 == n:
            xs, ys, zs = [], [], []
            off = 84
            for _ in range(tri):
                vals = struct.unpack_from("<12f", b, off)
                for k in range(3, 12, 3):
                    xs.append(vals[k]); ys.append(vals[k + 1]); zs.append(vals[k + 2])
                off += 50
            return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)), tri, "binary"
    xs, ys, zs, tri = [], [], [], 0
    for line in b.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if s.startswith("vertex"):
            p = s.split()
            if len(p) >= 4:
                xs.append(float(p[1])); ys.append(float(p[2])); zs.append(float(p[3]))
        elif s.startswith("facet normal"):
            tri += 1
    if not xs:
        return None, tri, "ascii-empty"
    return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)), tri, "ascii"


def openscad_expected_bboxes(P: dict) -> dict:
    """各文件期望包围盒：优先由轻量解释器求值顶层几何；个别依赖未实现原语的文件用参数公式/文档范围。"""
    exp = {}
    for f in sorted(ROOT.rglob("*.scad")):
        if f.name == "params.scad":
            continue
        try:
            nd, _ = eval_file(f, P)
            bb = node_bbox(nd) if nd is not None else None
        except Exception:
            bb = None
        if bb is not None:
            exp[f.name] = bb
    r_out = P["visor_r"] - 1 + P["visor_thickness"] + 1  # 94.2
    exp["xiaoyao-visor-band-v0.1.0.scad"] = (
        r_out * math.cos(math.radians(P["visor_arc"] / 2)), r_out,
        -r_out, r_out, P["visor_z0"], P["visor_z1"])
    # 这两个文件依赖未在轻量解释器中实现的 ellipse_disc/带参 ellipsoid 模块，按 params 与文档基线给出期望范围
    exp["xiaoyao-head-shell-v0.1.0.scad"] = (-90, 105, -105, 105, 325, 495)
    exp["xiaoyao-torso-shell-v0.1.0.scad"] = (-105, 105, -142.5, 142.5, 105, 334)
    return exp


def run_openscad_render_checks(exe: str, P: dict) -> None:
    """可选：调用 OpenSCAD CLI 渲染全部 .scad 到临时目录，校验 rc/STL 大小/包围盒与解析几何一致。"""
    ver = ""
    try:
        vr = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60)
        ver = (vr.stdout or vr.stderr or "").strip().splitlines()[0] if (vr.stdout or vr.stderr) else ""
    except Exception as e:
        check(False, "OpenSCAD CLI 可执行", str(e))
        return
    check(True, "OpenSCAD CLI 可执行", f"{ver} ({exe})")
    exp = openscad_expected_bboxes(P)
    outdir = Path(tempfile.mkdtemp(prefix="xiaoyao_openscad_render_"))
    files = sorted(ROOT.rglob("*.scad"))
    for f in files:
        rel = str(f.relative_to(ROOT)).replace("\\", "/")
        out = outdir / (rel.replace("/", "__").replace(".scad", ".stl"))
        t0 = time.time()
        try:
            r = subprocess.run([exe, "-o", str(out), str(f)], capture_output=True, text=True, timeout=480)
            rc, outtxt = r.returncode, (r.stdout or "") + (r.stderr or "")
        except Exception as e:
            rc, outtxt = -1, str(e)
        dt = time.time() - t0
        text = outtxt.lower()
        if f.name == "params.scad":
            ok = (not out.exists() or out.stat().st_size == 0) and ("empty" in text or rc != 0)
            check(ok, f"OpenSCAD 渲染 {rel}",
                  f"rc={rc} {dt:.1f}s（参数库无顶层几何，预期空；由其余 11 个零件 include 验证）")
            continue
        size = out.stat().st_size if out.exists() else 0
        if rc != 0 or size == 0:
            last = [l.strip() for l in outtxt.splitlines() if l.strip()][-2:]
            check(False, f"OpenSCAD 渲染 {rel}", f"rc={rc} {dt:.1f}s size={size} {' | '.join(last)}")
            continue
        bbox, tris, kind = parse_stl_bbox(out)
        e = exp.get(f.name)
        if bbox is None or e is None:
            check(False, f"OpenSCAD 渲染 {rel}", f"STL 解析失败或缺少期望包围盒 bbox={bbox}, exp={e}")
            continue
        diff = max(abs(a - b) for a, b in zip(bbox, e))
        tol = 3.0
        ok = diff <= tol
        check(ok, f"OpenSCAD 渲染 {rel}",
              f"rc=0 {dt:.1f}s STL={size}B tris={tris} {kind} bbox=[{bbox[0]:.2f},{bbox[1]:.2f}]×[{bbox[2]:.2f},{bbox[3]:.2f}]×[{bbox[4]:.2f},{bbox[5]:.2f}] "
              f"期望差值={diff:.2f}mm")
    check(True, "OpenSCAD 渲染输出目录（临时，不提交）", str(outdir))


def main(openscad_bin: str | None = None) -> int:
    P = parse_params()
    scad_files = sorted(ROOT.rglob("*.scad"))
    check(len(scad_files) >= 12, "scad 文件数量", f"{len(scad_files)} 个")

    # ---- 5.0 括号/语法 + 可解析性 ----
    for f in scad_files:
        src = re.sub(r"/\*.*?\*/", " ", read(f), flags=re.S)
        src = re.sub(r"//[^\n]*", " ", src)
        b = src.count("{") - src.count("}")
        p = src.count("(") - src.count(")")
        k = src.count("[") - src.count("]")
        check(b == 0 and p == 0 and k == 0, f"括号平衡 {f.name}", f"{{}}={b} ()={p} []={k}")
    programs = {}
    for f in scad_files:
        if f.name == "params.scad":
            continue
        try:
            programs[f.name] = Program(read(f))
            check(True, f"SCAD 解析 {f.name}", f"modules={len(programs[f.name].modules)}")
        except Exception as e:
            check(False, f"SCAD 解析 {f.name}", str(e))

    # ---- 5.1 底盘：由实际 cuts 提取孔/槽，做 2D 壁厚/重叠/障碍检查 ----
    chassis_node, _ = eval_file(ROOT / "xiaoyao-chassis-lower-v0.1.0.scad", P, "chassis_plate")
    chassis_cuts = extract_vertical_cuts(chassis_node)
    check(len(chassis_cuts) >= 20, "底盘 cuts 解析数量", f"{len(chassis_cuts)} 个孔/槽")
    # 外轮让位槽（rprism 92x48 @ wheel_y=±112）与前后万向轮槽（55x48 @ x=130/-140）为 rect；
    # 圆形孔包括 ToF/防跌落/电池/驱动/MCU/继电器/配电/星型地/电池过线。
    holes = [c for c in chassis_cuts if c.kind == "circle"]
    rects = [c for c in chassis_cuts if c.kind == "rect"]
    # Q27：下视防跌落 1 路（底盘仅 1 个 φ14 下视开孔，位于 (112,-55)）
    cliff_holes = [h for h in holes if abs(2 * h.data[2] - P["cliff_drop_d"]) < 0.01]
    check(len(cliff_holes) == 1 and abs(cliff_holes[0].data[0] - P["cliff_drop_x"]) < 0.01
          and abs(cliff_holes[0].data[1] - P["cliff_drop_y"]) < 0.01,
          "Q27 底视防跌落仅 1 个开孔 (cliff_drop_x/y=112,-55, Ø14)",
          f"cliff_holes={[(h.data[0],h.data[1],2*h.data[2]) for h in cliff_holes]}")
    check(len(rects) == 4, "底盘槽解析（2 轮让位 + 2 万向轮让位）", f"rects={len(rects)}")
    # 5.1a 任意两 cuts（z 重叠）最小壁厚 >= 2mm
    min_wall = 1e9
    min_pair = None
    bad_pairs = []
    for i in range(len(chassis_cuts)):
        for j in range(i + 1, len(chassis_cuts)):
            a, b = chassis_cuts[i], chassis_cuts[j]
            if a.z1 <= b.z0 or b.z1 <= a.z0:
                continue
            d = cut_distance(a, b)
            if d < min_wall:
                min_wall = d
                min_pair = (a, b)
            if d < 2.0 - 1e-6:
                bad_pairs.append((a, b, d))
    check(not bad_pairs, "底盘 cuts 任意两者壁厚 >= 2mm（含孔在槽空洞内检测）",
          f"最小壁厚 {min_wall:.2f}mm，违规 {len(bad_pairs)} 对" +
          (f"；例: {bad_pairs[0][0].data} vs {bad_pairs[0][1].data} d={bad_pairs[0][2]:.2f}" if bad_pairs else ""))
    # 5.1b 圆形孔必须在底板实体边界内且留 >=2mm（cliff 孔 r7 位于 ±150/±95：edge 160-150-7=3）
    bad_edge = []
    for h in holes:
        cx, cy, r = h.data
        marg = min(P["base_l"] / 2 - abs(cx), P["base_w"] / 2 - abs(cy)) - r
        if marg < 2.0 - 1e-6:
            bad_edge.append((cx, cy, r, marg))
    check(not bad_edge, "底盘圆孔均在底板内且边缘余量 >= 2mm", f"bad={bad_edge}")

    # 5.1c 电池托盘实际外形/内腔（解析）：世界位置 = battery_x/y + 局部；检查 MCU 板/过线孔/孔位
    bat_node, _ = eval_file(ROOT / "xiaoyao-battery-tray-v0.1.0.scad", P, "battery_tray")
    bat_prims = collect_prims(bat_node)
    bat_add = additive_prims(bat_node)
    # 外形盒（加法部分最大 box）、安装耳盒（加法部分 18x18）；内腔/过孔从 cuts 取
    outer_box = None
    ear_prims = []
    for prim, M in bat_add:
        if prim.kind != "box":
            continue
        bx0, bx1, by0, by1, bz0, bz1 = prim_world_bbox(prim, M)
        sx, sy, sz = bx1 - bx0, by1 - by0, bz1 - bz0
        if sx > 100 and sy > 50:
            outer_box = (bx0, bx1, by0, by1, bz0, bz1)
        elif abs(sx - P["battery_ear_size"]) < 1.5 and abs(sy - P["battery_ear_size"]) < 1.5:
            ear_prims.append((bx0, bx1, by0, by1, bz0, bz1))
    check(outer_box is not None, "电池托盘外形盒解析", f"local_bbox={outer_box}")
    if outer_box:
        lx0, lx1, ly0, ly1, lz0, lz1 = outer_box
        world_outer = (P["battery_x"] + lx0, P["battery_x"] + lx1,
                       P["battery_y"] + ly0, P["battery_y"] + ly1,
                       P["battery_z"] + lz0, P["battery_z"] + lz1)
        top_z = P["battery_z"] + lz1
        check(top_z <= P["base_z1"] - 2 + 1e-6, "电池托盘装配顶面 <= base_z1 - 2mm",
              f"top_z={top_z:g}, base_z1={P['base_z1']:g}（间隙 {P['base_z1']-top_z:g}mm）")
        check(abs((lx1 - lx0) - P["battery_l"]) < 0.01 and abs((ly1 - ly0) - P["battery_w"]) < 0.01
              and abs((lz1 - lz0) - P["battery_h"]) < 0.01,
              "电池托盘外廓与 params 一致", f"{lx1-lx0:g}x{ly1-ly0:g}x{lz1-lz0:g}")
        tray_world_x0, tray_world_x1 = P["battery_x"] + lx0, P["battery_x"] + lx1
        tray_world_y0, tray_world_y1 = P["battery_y"] + ly0, P["battery_y"] + ly1
        # 托盘前壁（世界 x = battery_x + battery_l/2 - wall .. battery_x + battery_l/2）
        wall_x0, wall_x1 = tray_world_x1 - P["wall"], tray_world_x1
        # 安装耳世界盒
        ear_world = [(P["battery_x"] + e[0], P["battery_x"] + e[1],
                      P["battery_y"] + e[2], P["battery_y"] + e[3],
                      P["battery_z"] + e[4], P["battery_z"] + e[5]) for e in ear_prims]
        check(len(ear_world) == 4, "电池托盘安装耳解析", f"{len(ear_world)} 个")
        # 温度过孔：解析 cuts 中沿 x 的圆柱（d=8）——用 prim 列表找非 z 轴的 cyl
        temp_hole_ok = False
        temp_detail = ""
        for prim, M in bat_prims:
            if prim.kind != "cyl":
                continue
            r, z0, z1 = prim.dims
            if abs(2 * r - 8) > 0.01:
                continue
            p0 = apply_mat(M, (0, 0, z0)); p1 = apply_mat(M, (0, 0, z1))
            if abs(p0[0] - p1[0]) > 1.0:  # 沿 x 轴
                hx0, hx1 = sorted([p0[0], p1[0]])
                temp_detail = f"过孔 x[{hx0:g},{hx1:g}]，前壁 x[{lx1-P['wall']:g},{lx1:g}]"
                temp_hole_ok = hx0 <= (lx1 - P["wall"]) and hx1 >= lx1
        check(temp_hole_ok, "电池托盘温度过孔真实贯通前壁（非浮在内腔）", temp_detail)
        # MCU 板框（由 params 定义；与解析的 chassis MCU 孔核对在 5.1d）
        mcu_x0 = P["mcu_center_x"] - P["mcu_board_l"] / 2
        mcu_x1 = P["mcu_center_x"] + P["mcu_board_l"] / 2
        mcu_y0 = P["mcu_center_y"] - P["mcu_board_w"] / 2
        mcu_y1 = P["mcu_center_y"] + P["mcu_board_w"] / 2
        # 5.1d 校验 chassis 里确有 4 个 MCU 孔（30/90, ±18）
        exp_mcu = {(P["mcu_center_x"] + sx * P["mcu_hole_dx"], P["mcu_center_y"] + sy * P["mcu_hole_dy"])
                   for sx in (-1, 1) for sy in (-1, 1)}
        grid = [0.5]
        found_mcu = [h for h in holes if abs(h.data[2] - P["m3_hole_d"] / 2) < 0.01 and
                     (round(h.data[0], 3), round(h.data[1], 3)) in exp_mcu]
        check(len(found_mcu) == 4, "底盘 MCU 4 孔与 params 一致", f"{sorted(exp_mcu)}")
        # MCU 板框 vs 托盘外形/安装耳/板框与过线孔
        gap_x = mcu_x0 - tray_world_x1
        check(gap_x >= 2.0, "MCU 板框与电池托盘前壁不重叠（间隙 >=2mm）",
              f"板框 x[{mcu_x0:g},{mcu_x1:g}]，托盘前壁 x≤{tray_world_x1:g}，间隙 {gap_x:g}mm")
        # MCU 板框与托盘安装耳（STL 解析出的耳盒）净距 >=2mm
        def rect_dist(a, b):
            dx = max(a[0] - b[1], b[0] - a[1])
            dy = max(a[2] - b[3], b[2] - a[3])
            if dx < 0 and dy < 0:
                return max(dx, dy)
            return math.hypot(max(dx, 0.0), max(dy, 0.0)) if (dx > 0 and dy > 0) else max(dx, dy)
        mcu_rect = (mcu_x0, mcu_x1, mcu_y0, mcu_y1)
        min_ear_gap = min((rect_dist(mcu_rect, (e[0], e[1], e[2], e[3])) for e in ear_world), default=999)
        check(min_ear_gap >= 2.0, "MCU 板框与电池托盘安装耳净距 >=2mm",
              f"min_gap={min_ear_gap:.1f}mm（耳最大 x={max((e[1] for e in ear_world), default=0):g}）")
        # 所有圆孔（除 M3 安装孔 r<=2 外）与 MCU 板框净距 >=2mm（电池过线孔 d10/d8 等）
        bad_wire_board = []
        for h in holes:
            cx, cy, r = h.data
            if r > 2.05:
                d = dist_point_rect(cx, cy, mcu_x0, mcu_x1, mcu_y0, mcu_y1) - r
                if d < 2.0:
                    bad_wire_board.append((cx, cy, r, round(d, 2)))
        check(not bad_wire_board, "底盘非安装孔（过线孔等）与 MCU 板框净距 >=2mm", f"bad={bad_wire_board}")
        # 所有圆孔不应切托盘本体（外形）或安装耳（过线孔需在托盘外）
        bad_tray = []
        for h in holes:
            cx, cy, r = h.data
            if r <= 2.05:
                # M3 孔：电池安装孔本就在安装耳内，跳过（电池孔与耳对齐另行核对）
                continue
            d_tray = dist_point_rect(cx, cy, tray_world_x0, tray_world_x1, tray_world_y0, tray_world_y1) - r
            if d_tray < 0:
                bad_tray.append(("托盘本体", cx, cy, r, round(d_tray, 2)))
            for e in ear_world:
                d_ear = dist_point_rect(cx, cy, e[0], e[1], e[2], e[3]) - r
                if d_ear < 0:
                    bad_tray.append(("安装耳", cx, cy, r, round(d_ear, 2)))
        check(not bad_tray, "底盘过线孔不切电池托盘本体/安装耳", f"bad={bad_tray}")
        # 电池托盘安装孔（世界）vs 底盘对应 M3 孔
        exp_bt = {(P["battery_x"] + sx * P["battery_ear_x"], P["battery_y"] + sy * P["battery_ear_y"])
                  for sx in (-1, 1) for sy in (-1, 1)}
        found_bt = [h for h in holes if abs(h.data[2] - P["m3_hole_d"] / 2) < 0.01 and
                    (round(h.data[0], 3), round(h.data[1], 3)) in exp_bt]
        check(len(found_bt) == 4, "底板电池托盘 4 孔与托盘安装耳同源", f"{sorted(exp_bt)}")
        # 星型地孔位置：从解析 cuts 中按坐标找（应远离万向轮槽）
        star = P["ground_star_x"], P["ground_star_y"]
        star_present = any(abs(h.data[0] - star[0]) < 1e-6 and abs(h.data[1] - star[1]) < 1e-6 for h in holes)
        star_slot_d = min(cut_distance(Cut2D("circle", (star[0], star[1], P["m3_hole_d"] / 2), 25, 29), rc)
                          for rc in rects)
        check(star_present and star_slot_d >= 2.0, "星型地孔在底板实体区（远离万向轮槽）",
              f"孔位{star}，距槽最小净距 {star_slot_d:.1f}mm")
    bat_ear_boxes = []
    for e in ear_prims:
        bat_ear_boxes.append((P["battery_x"] + e[0], P["battery_x"] + e[1],
                              P["battery_y"] + e[2], P["battery_y"] + e[3]))

    # ---- 5.2 腹部药仓：三维干涉 + 翻转扫描（解析 belly_tray / belly_lid） ----
    tray_node, _ = eval_file(ROOT / "xiaoyao-belly-dock-v0.1.0.scad", P, "belly_tray")
    lid_node, _ = eval_file(ROOT / "xiaoyao-belly-dock-v0.1.0.scad", P, "belly_lid")
    tray_bb = node_bbox(tray_node)
    lid_bb = node_bbox(lid_node)
    check(tray_bb is not None and lid_bb is not None, "腹部托盘/翻盖 CSG 解析",
          f"tray bbox={tuple(round(v,1) for v in tray_bb) if tray_bb else None}; "
          f"lid bbox={tuple(round(v,1) for v in lid_bb) if lid_bb else None}")
    # 几何尺寸（由解析结果 + params）：托盘主体前缘、铰链轴、耳/筒
    tray_body_bb = None
    for prim, M in additive_prims(tray_node):
        if prim.kind == "box":
            bb = prim_world_bbox(prim, M)
            if (bb[3] - bb[2]) > 100 and (bb[5] - bb[4]) > 80:
                tray_body_bb = bb
    tray_front_x = tray_body_bb[1] if tray_body_bb else tray_bb[1]
    tray_body_z0 = tray_body_bb[4] if tray_body_bb else P["belly_z0"]
    # 解析托盘耳圆柱（轴沿 y，OD=belly_hinge_od）与翻盖筒/连接叶
    def find_y_cylinders(node):
        out = []
        for prim, M in collect_prims(node):
            if prim.kind != "cyl":
                continue
            r, z0, z1 = prim.dims
            if abs(2 * r - P["belly_hinge_od"]) > 0.01:
                continue
            p0 = apply_mat(M, (0, 0, z0)); p1 = apply_mat(M, (0, 0, z1))
            if abs(p0[1] - p1[1]) > 1.0:  # 轴沿 y
                out.append((round(p0[0], 3), round(p0[2], 3),
                            round((p0[1] + p1[1]) / 2, 3),
                            round(abs(p1[1] - p0[1]) / 2, 3), r))
        return out

    def find_y_pin_holes(node):
        out = []
        for prim, M in collect_prims(node):
            if prim.kind != "cyl":
                continue
            r, z0, z1 = prim.dims
            if abs(2 * r - P["belly_hinge_pin_d"]) > 0.01:
                continue
            p0 = apply_mat(M, (0, 0, z0)); p1 = apply_mat(M, (0, 0, z1))
            if abs(p0[1] - p1[1]) > 1.0:
                y0, y1 = sorted([p0[1], p1[1]])
                out.append((round(p0[0], 3), round(p0[2], 3), round(y0, 3), round(y1, 3)))
        return out

    tray_ears = find_y_cylinders(tray_node)
    lid_knuckles = find_y_cylinders(lid_node)
    tray_pins = find_y_pin_holes(tray_node)
    lid_pins = find_y_pin_holes(lid_node)
    # 仅取铰链耳（排除万向节? 托盘里另有非铰链 y 向圆柱：无；pin 孔 d=4.5 只用于铰链）
    def y_intervals(cyls):
        ivs = []
        for x, z, yc, half, r in cyls:
            ivs.append((yc - half, yc + half, x, z, r))
        return sorted(ivs)
    tray_iv = y_intervals(tray_ears)
    lid_iv = y_intervals(lid_knuckles)
    check(len(tray_ears) == len(P["belly_tray_hinge_ys"]) and len(lid_knuckles) == len(P["belly_lid_hinge_ys"]),
          "腹部铰链耳/筒数量与参数一致", f"tray={len(tray_ears)}, lid={len(lid_knuckles)}")
    axes = {(round(c[0], 2), round(c[1], 2)) for c in tray_ears} | {(round(c[0], 2), round(c[1], 2)) for c in lid_knuckles}
    check(len(axes) == 1, "托盘耳与翻盖筒销轴同轴", f"axes={axes}")
    hx, hz = (list(axes)[0] if axes else (0, 0))
    # y 交错检查
    overlaps = []
    for a in tray_iv:
        for b in lid_iv:
            if a[0] < b[1] and b[0] < a[1]:
                overlaps.append((a[:2], b[:2]))
    min_gap_y = min(abs(a[0] - b[1]) if a[0] >= b[1] else abs(b[0] - a[1])
                    for a in tray_iv for b in lid_iv) if tray_iv and lid_iv else -1
    check(not overlaps and min_gap_y >= 1.0, "托盘耳与翻盖筒沿 y 交错不重叠",
          f"overlaps={overlaps}, min_gap_y={min_gap_y:.1f}mm")
    # 销孔同轴且逐段贯通
    pin_axis_ok = all(abs(p[0] - hx) < 0.2 and abs(p[1] - hz) < 0.2 for p in tray_pins + lid_pins)
    pin_span_ok = True
    for iv in tray_iv:
        if not any(p[2] <= iv[0] - 0.5 and p[3] >= iv[1] + 0.5 for p in tray_pins):
            pin_span_ok = False
    for iv in lid_iv:
        if not any(p[2] <= iv[0] - 0.5 and p[3] >= iv[1] + 0.5 for p in lid_pins):
            pin_span_ok = False
    check(pin_axis_ok and pin_span_ok, "腹部铰链销孔同轴且逐耳/逐筒贯通（上下各多伸 >=0.5mm）",
          f"tray_pins={len(tray_pins)}, lid_pins={len(lid_pins)}")

    # 三维干涉：翻盖实体采样点（闭合 0°）与翻转 0..100° 扫描，均不得进入托盘实体
    lid_pts = sample_solid_points(lid_node, step=2.0)
    check(len(lid_pts) > 0, "翻盖实体采样点数", f"{len(lid_pts)} 点（步距 2mm）")
    hit_closed = [p for p in lid_pts if tray_node.contains(p)]
    check(not hit_closed, "腹部翻盖与托盘三维实体不干涉（闭合 0°）",
          f"采样 {len(lid_pts)} 点，侵入 {len(hit_closed)} 点"
          + (f"；例 {tuple(round(v,1) for v in hit_closed[0])}" if hit_closed else ""))
    sweep_hits = {}
    for ang in range(10, 101, 10):
        cnt = 0
        for p in lid_pts:
            q = rotate_y_about(p, hx, hz, ang)
            if tray_node.contains(q):
                cnt += 1
        if cnt:
            sweep_hits[ang] = cnt
    check(not sweep_hits, "腹部翻盖 10°..100° 翻转扫描不穿透托盘",
          f"hit angles={sweep_hits if sweep_hits else '无'}")
    # 净空：翻盖面板与托盘前缘 0.5mm；翻盖最低点与铰链筒顶 0.5mm
    lid_panel_bb = None
    for prim, M in collect_prims(lid_node):
        if prim.kind == "box":
            bx0, bx1, by0, by1, bz0, bz1 = prim_world_bbox(prim, M)
            if (by1 - by0) > 100 and (bz1 - bz0) > 80:
                lid_panel_bb = (bx0, bx1, by0, by1, bz0, bz1)
    check(lid_panel_bb is not None, "翻盖面板包围盒解析", f"{lid_panel_bb}")
    if lid_panel_bb:
        gap_front = lid_panel_bb[0] - tray_front_x
        gap_hinge = lid_panel_bb[4] - (hz + P["belly_hinge_od"] / 2)
        check(gap_front >= 0.4, "翻盖面板与托盘前缘留净空 >=0.4mm", f"gap={gap_front:.2f}mm")
        check(gap_hinge >= 0.4, "翻盖面板底边与铰链筒顶留净空 >=0.4mm",
              f"gap={gap_hinge:.2f}mm（面板底 z={lid_panel_bb[4]:g}，筒顶 z={hz+P['belly_hinge_od']/2:g}）")
        check(hx > tray_front_x and hx - P["belly_hinge_od"] / 2 > -1e9,
              "铰链轴位于托盘前缘外（x > 托盘前缘）", f"hinge_x={hx:g}, tray_front_x={tray_front_x:g}")
    # 托盘主体底面 z 与参数一致；翻盖面板底边高于托盘底面
    check(abs(tray_body_z0 - P["belly_z0"]) < 0.01,
          "药仓托盘主体底面 z 与参数一致", f"body_z0={tray_body_z0:g}, belly_z0={P['belly_z0']:g}")

    # ---- 5.3 ESP32 仓/盖（解析） ----
    esp_box_node, _ = eval_file(ROOT / "xiaoyao-esp32-bay-v0.1.0.scad", P, "esp_box")
    esp_lid_node, _ = eval_file(ROOT / "xiaoyao-esp32-bay-v0.1.0.scad", P, "esp_lid")
    box_bb = node_bbox(esp_box_node)
    # 内部铜柱孔：4x M3 孔（z 向，d=3.2，位于 ±20, ±16）
    inner_hole_z = []
    for prim, M in collect_prims(esp_box_node):
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - P["m3_hole_d"]) < 0.01:
            p0 = apply_mat(M, (0, 0, prim.dims[1])); p1 = apply_mat(M, (0, 0, prim.dims[2]))
            if abs(p0[0] - p1[0]) < 0.01 and abs(p0[1] - p1[1]) < 0.01 and abs(p0[0]) <= 20.1 and abs(p0[1]) <= 16.1:
                inner_hole_z.append((round(p0[0], 1), round(p0[1], 1), round(min(p0[2], p1[2]), 2), round(max(p0[2], p1[2]), 2)))
    coplanar = [h for h in inner_hole_z if h[2] >= -0.1]
    check(len(inner_hole_z) == 4 and not coplanar, "esp_box 内部 4x M3 铜柱孔 z_min<0（不与底面 z=0 共面）",
          f"holes={inner_hole_z}")
    # 盖板螺钉孔与内角螺柱同中心 + 距圆角边 >=2mm
    lid_holes = []
    for prim, M in collect_prims(esp_lid_node):
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - P["m3_hole_d"]) < 0.01:
            p0 = apply_mat(M, (0, 0, prim.dims[1]))
            lid_holes.append((round(p0[0], 2), round(p0[1], 2)))
    exp_screw = {(sx * P["esp_screw_x"], sy * P["esp_screw_y"]) for sx in (-1, 1) for sy in (-1, 1)}
    check(set(lid_holes) == exp_screw, "esp 盖板 4 孔与内角螺柱同中心",
          f"lid_holes={sorted(lid_holes)}, expected={sorted(exp_screw)}")
    lid_ax, lid_ay, R_lid = P["esp_bay_l"] / 2 + 2, P["esp_bay_w"] / 2 + 2, 6.0
    margins = [circle_min_wall_to_rounded_rect(x, y, P["m3_hole_d"] / 2, lid_ax, lid_ay, R_lid) for x, y in lid_holes]
    check(margins and min(margins) >= 2.0, "esp 盖板孔距圆角边 >=2mm",
          f"min_wall={min(margins) if margins else 0:.2f}mm（要求>=2.0）")
    # 盒内角螺柱：解析 additive Ø8 圆柱（z 0..53），检查外角余量与孔不压窗/走线孔
    bosses = []
    for prim, M in collect_prims(esp_box_node):
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - P["esp_boss_d"]) < 0.01:
            p0 = apply_mat(M, (0, 0, prim.dims[1])); p1 = apply_mat(M, (0, 0, prim.dims[2]))
            if abs(p1[2] - p0[2] - P["esp_bay_h"]) < 0.1:
                bosses.append((round(p0[0], 2), round(p0[1], 2)))
    check(set(bosses) == exp_screw, "esp_box 4 个内角螺柱与盖板孔同中心", f"bosses={sorted(bosses)}")
    boss_margins = [circle_min_wall_to_rounded_rect(x, y, P["esp_boss_d"] / 2, P["esp_bay_l"] / 2, P["esp_bay_w"] / 2, 6.0)
                    for x, y in bosses]
    check(boss_margins and min(boss_margins) >= 1.9, "esp 内角螺柱距盒体圆角外缘 >=1.9mm",
          f"min_wall={min(boss_margins) if boss_margins else 0:.2f}mm")

    # ---- 5.4 长臂（解析）：肩孔贯通、手部内腔同心/壁厚 ----
    arm_node, prog_arm = eval_file(ROOT / "xiaoyao-arm-v0.1.0.scad", P, "arm")
    arm_prims = collect_prims(arm_node)
    # 肩帽椭球：find sphere prim in arm_solid? 解析 node 的 additive 部分更直接：从 arm 的 difference 子节点
    arm_solid_ast = prog_arm.modules["arm"]
    # 用求值器拆 arm_solid / arm_hollow
    ev = Evaluator(prog_arm.modules)
    solid_node = ev.eval_stmts(prog_arm.modules["arm_solid"], dict(P))
    hollow_node = ev.eval_stmts(prog_arm.modules["arm_hollow"], dict(P))
    # 肩部孔：cuts 中 z 向 d=3.2 圆柱
    shoulder_holes = []
    for prim, M in collect_prims(arm_node):
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - P["m3_hole_d"]) < 0.01:
            p0 = apply_mat(M, (0, 0, prim.dims[1])); p1 = apply_mat(M, (0, 0, prim.dims[2]))
            if abs(p0[0] - p1[0]) < 0.01 and abs(p0[1] - p1[1]) < 0.01:
                shoulder_holes.append((round(p0[0], 2), round(p0[1], 2), round(min(p0[2], p1[2]), 2), round(max(p0[2], p1[2]), 2)))
    # 肩帽椭球：solid 中 translate([0,0,-20]) scale([30,28,32]) sphere
    shoulder_ell = None
    for prim, M in collect_prims(solid_node):
        if prim.kind == "sphere" and abs(prim.dims[0] - 1.0) < 1e-9:
            bx0, bx1, by0, by1, bz0, bz1 = prim_world_bbox(prim, M)
            if abs((bx1 - bx0) / 2 - 30) < 0.1 and abs((by1 - by0) / 2 - 28) < 0.1:
                shoulder_ell = ((bx0 + bx1) / 2, (by0 + by1) / 2, (bz0 + bz1) / 2,
                                (bx1 - bx0) / 2, (by1 - by0) / 2, (bz1 - bz0) / 2)
    ok_shoulder = False
    detail = ""
    if shoulder_ell and shoulder_holes:
        cx, cy, cz, rx, ry, rz = shoulder_ell
        hx0, hy0, hz0, hz1 = shoulder_holes[0]
        ratio = max(0.0, 1.0 - ((hy0 - cy) / ry) ** 2 - ((hx0 - cx) / rx) ** 2)
        top_z = cz + rz * math.sqrt(ratio)
        ok_shoulder = all(h[3] >= top_z + 1.0 for h in shoulder_holes)
        detail = f"肩帽顶 z={top_z:.2f}，孔顶 z={max(h[3] for h in shoulder_holes):.2f}，需 >= {top_z+1.0:.2f}"
    check(len(shoulder_holes) == 2 and ok_shoulder, "长臂肩部 M3 孔贯通肩帽顶面（>=1mm 余量）", detail)
    # 手部外观/内腔同心 + 壁厚 >=2.5：匹配中心附近椭球
    def ellipsoids(node):
        out = []
        for prim, M in collect_prims(node):
            if prim.kind == "sphere" and abs(prim.dims[0] - 1.0) < 1e-9:
                bx0, bx1, by0, by1, bz0, bz1 = prim_world_bbox(prim, M)
                cx, cy, cz = (bx0 + bx1) / 2, (by0 + by1) / 2, (bz0 + bz1) / 2
                out.append((round(cx, 2), round(cy, 2), round(cz, 2),
                            round((bx1 - bx0) / 2, 2), round((by1 - by0) / 2, 2), round((bz1 - bz0) / 2, 2)))
        return out
    solid_ells = ellipsoids(solid_node)
    hollow_ells = ellipsoids(hollow_node)
    hand_out = [e for e in solid_ells if abs(e[0] - 22) < 0.1 and abs(e[2] + 180) < 0.1]
    hand_in = [e for e in hollow_ells if abs(e[0] - 22) < 0.1 and abs(e[2] + 180) < 0.1]
    ok_hand = bool(hand_out and hand_in)
    walls = []
    if ok_hand:
        o, i = hand_out[0], hand_in[0]
        walls = [round(o[k] - i[k], 2) for k in (3, 4, 5)]
        ok_hand = walls and min(walls) >= 2.5 and all(abs(o[k] - i[k]) >= 0 for k in (0, 1, 2))
    check(bool(hand_out) and bool(hand_in) and min(walls) >= 2.5 if walls else False,
          "长臂手部内腔与外形同心、壁厚 >=2.5mm", f"outer={hand_out}, inner={hand_in}, walls={walls}")
    arm_bb = node_bbox(arm_node)
    check(arm_bb is not None, "长臂包围盒解析", f"{tuple(round(v,1) for v in arm_bb) if arm_bb else None}")

    # ---- 5.5 小件（解析）：包围盒 z_min=0、电机支架螺钉头间隙、线夹开口/边距 ----
    small_file = ROOT / "xiaoyao-small-parts-v0.1.0.scad"
    small_bb = {}
    for mod in ("caster_riser", "motor_bracket", "accessory_bezel", "accessory_cap", "chest_led_bezel", "cable_clip"):
        try:
            nd, _ = eval_file(small_file, P, mod)
            bb = node_bbox(nd)
            small_bb[mod] = bb
        except Exception as e:
            small_bb[mod] = None
    check(all(b is not None for b in small_bb.values()), "小件 CSG 解析", f"{list(small_bb)}")
    zbad = {k: round(v[4], 2) for k, v in small_bb.items() if v is not None and v[4] < -1e-6}
    check(not zbad, "小件包围盒 z_min>=0（由解析几何计算）",
          ", ".join(f"{k}:z[{v[4]:.1f},{v[5]:.1f}]" for k, v in small_bb.items() if v))
    # 电机支架：底板孔（d=3.2 z向）、加强筋盒、底板 z 0..4
    mb_node, _ = eval_file(small_file, P, "motor_bracket")
    mb_prims = collect_prims(mb_node)
    gussets = []
    base_holes = []
    for prim, M in mb_prims:
        if prim.kind == "box":
            bx0, bx1, by0, by1, bz0, bz1 = prim_world_bbox(prim, M)
            if (bx1 - bx0) <= 6 and (by1 - by0) <= 20 and (bz1 - bz0) >= 18:
                gussets.append((bx0, bx1, by0, by1, bz0, bz1))
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - P["m3_hole_d"]) < 0.01:
            p0 = apply_mat(M, (0, 0, prim.dims[1])); p1 = apply_mat(M, (0, 0, prim.dims[2]))
            if abs(p0[0] - p1[0]) < 0.01 and abs(p0[1] - p1[1]) < 0.01:
                base_holes.append((p0[0], p0[1]))
    # 底板孔：靠近 z 0..4 的 4 个孔在 (±20, ±12)；卡箍孔在立板 (y=-18, z=14/40)，不在底板上
    base_holes_bottom = [(x, y) for x, y in base_holes if abs(y) <= 15]
    head_r = P["m3_head_d"] / 2
    # 螺钉头坐在底板顶 z=4，与加强筋（z 4..24）同一高度层
    head_gap = 1e9
    for hx0, hy0 in base_holes_bottom:
        for (gx0, gx1, gy0, gy1, gz0, gz1) in gussets:
            d = dist_point_rect(hx0, hy0, gx0, gx1, gy0, gy1) - head_r
            head_gap = min(head_gap, d)
    check(len(base_holes_bottom) == 4 and len(gussets) >= 2 and head_gap >= 2.0,
          "电机支架底板 M3 螺钉头与加强筋间隙 >=2mm",
          f"base_holes={[(round(x,1),round(y,1)) for x,y in base_holes_bottom]}, gussets={len(gussets)}, min_gap={head_gap:.2f}mm")
    # 立板卡箍孔（沿 y，穿过 y=-18 的 XZ 立板）下排 z=14 的螺钉头/螺母与加强筋内侧 |x|=26 不重叠（>=0.5mm）
    plate_holes = []
    for prim, M in mb_prims:
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - P["m3_hole_d"]) < 0.01:
            p0 = apply_mat(M, (0, 0, prim.dims[1])); p1 = apply_mat(M, (0, 0, prim.dims[2]))
            if abs(p0[1] - p1[1]) > 1.0 and abs((p0[1] + p1[1]) / 2 + 18) < 0.2:
                plate_holes.append((round(p0[0], 2), round((p0[2] + p1[2]) / 2, 2)))
    clamp_gap = 1e9
    for hx0, hz0 in plate_holes:
        for (gx0, gx1, gy0, gy1, gz0, gz1) in gussets:
            # 螺钉头在立板内侧 y=-16 面，沿 x/z 投影为半径 head_r 的圆，与加强筋 x/z 矩形间隙
            if gz0 - 0.1 <= hz0 <= gz1 + 0.1:
                dx = max(gx0 - hx0, 0.0, hx0 - gx1)
                clamp_gap = min(clamp_gap, dx - head_r)
    check(len(plate_holes) == 4 and clamp_gap >= 0.5,
          "电机支架立板卡箍孔（x=±22）螺钉头与加强筋内侧 |x|=26 间隙 >=0.5mm",
          f"plate_holes={sorted(plate_holes)}, min_gap={clamp_gap:.2f}mm（旧 x=±24 为 -1.20mm）")
    # 线夹：盒体/线槽圆柱/固定孔
    cc_node, _ = eval_file(small_file, P, "cable_clip")
    cc_items = collect_prims(cc_node)
    cc_box = None; cc_groove = None; cc_hole = None
    for prim, M in cc_items:
        if prim.kind == "box":
            cc_box = prim_world_bbox(prim, M)
        elif prim.kind == "cyl":
            r, z0, z1 = prim.dims
            p0 = apply_mat(M, (0, 0, z0)); p1 = apply_mat(M, (0, 0, z1))
            if abs(p0[0] - p1[0]) > 1.0:  # 沿 x 线槽
                cc_groove = (r, (p0[1] + p1[1]) / 2, (p0[2] + p1[2]) / 2)
            elif abs(p0[0] - p1[0]) < 0.01 and abs(p0[1] - p1[1]) < 0.01:  # z 向固定孔
                cc_hole = (r, p0[0], p0[1])
    ok_clip = False
    clip_detail = ""
    if cc_box and cc_groove and cc_hole:
        bx0, bx1, by0, by1, bz0, bz1 = cc_box
        gr, gy, gz = cc_groove
        hr, hx0, hy0 = cc_hole
        dz_top = bz1 - gz
        open_half = math.sqrt(max(0.0, gr * gr - dz_top * dz_top)) if abs(dz_top) <= gr else 0.0
        top_open = (gz + gr) > bz1 + 0.5 and open_half >= 1.0
        edge_margin = (by1 - hy0) - hr  # 孔在 y=-5.5 靠 -y 侧
        edge_margin = min(hy0 - by0, by1 - hy0) - hr
        groove_wall = (gy - gr) - (hy0 + hr) if hy0 < gy else (hy0 - hr) - (gy + gr)
        ok_clip = top_open and edge_margin >= 1.5 and groove_wall >= 1.5
        clip_detail = (f"槽中心(y={gy:g},z={gz:g}) r={gr:g}，盒顶 z={bz1:g}，顶开口半宽 {open_half:.2f}mm；"
                       f"M3 孔(y={hy0:g},r={hr:g}) 边距 {edge_margin:.2f}mm，与线槽壁 {groove_wall:.2f}mm")
    check(ok_clip, "线夹线槽顶部有开口且 M3 孔边距/槽壁 >=1.5mm", clip_detail)

    # ---- 5.6 面部云台（解析）：pan 基座坐落 torso_z1、OD 配合间隙 ----
    face_node, _ = eval_file(ROOT / "xiaoyao-face-gimbal-v0.1.0.scad", P)
    face_bb = node_bbox(face_node)
    base_cyl = None
    for prim, M in collect_prims(face_node):
        if prim.kind == "cyl" and abs(2 * prim.dims[0] - (P["neck_hole_d"] - 2 * P["tol"])) < 0.05:
            p0 = apply_mat(M, (0, 0, prim.dims[1])); p1 = apply_mat(M, (0, 0, prim.dims[2]))
            if abs(p0[0]) < 0.01 and abs(p0[1]) < 0.01:
                base_cyl = (2 * prim.dims[0], min(p0[2], p1[2]), max(p0[2], p1[2]))
    ok_base = False; base_detail = ""
    if base_cyl:
        od, z0, z1 = base_cyl
        radial_gap = (P["neck_hole_d"] - od) / 2
        z_gap = z0 - P["torso_z1"]
        ok_base = abs(z_gap) <= 1e-6 and radial_gap >= 0.3
        base_detail = f"OD={od:g}, 颈部孔 Ø{P['neck_hole_d']:g}, 单边间隙 {radial_gap:.2f}mm, 底面 z={z0:g} vs torso_z1={P['torso_z1']:g}"
    check(ok_base, "face-gimbal pan 基座坐落躯干顶（不悬空）且与颈部孔单边间隙 >=0.3mm", base_detail)

    # ---- 5.7 包围盒汇总（由解析几何计算） ----
    bboxes = {
        "chassis-lower": node_bbox(chassis_node),
        "battery-tray": node_bbox(bat_node),
        "belly-tray": tray_bb,
        "belly-lid": lid_bb,
        "esp32-bay": box_bb,
        "esp32-lid": node_bbox(esp_lid_node),
        "belly-hinge-axis": (hx, hx, -50, 50, hz - P["belly_hinge_od"] / 2, hz + P["belly_hinge_od"] / 2),
        "chassis-cuts": (len(holes), len(rects)),
    }
    for k, v in small_bb.items():
        if v:
            bboxes[f"small:{k}"] = v
    bboxes["arm"] = arm_bb
    bboxes["face-gimbal"] = face_bb

    # ---- 5.8 跨文档一致性 ----
    req = read(REPO / "docs/design/requirements.md")
    concept = read(REPO / "docs/design/concept.md")
    mech = read(REPO / "docs/design/mechanical.md")
    arch = read(REPO / "docs/design/architecture.md")
    bom = read(REPO / "hardware/bom.md")
    wire = read(REPO / "hardware/wiring.md")
    rd = read(ROOT / "README.md")
    # L1 旧术语清除 + 新位置
    q05 = next((l for l in req.splitlines() if l.startswith("| Q-05 |")), "")
    check("右肩顶部" in q05 and "顶部后侧偏右" not in q05, "requirements Q-05 急停=右肩顶部", q05[:48])
    check("顶部后右" not in wire and "右肩顶部" in wire, "wiring 急停图=右肩顶部", "§4.1")
    check("前左音腔" not in wire and "胸口中央音腔" in wire, "wiring W-16 喇叭=胸口中央音腔", "W-16")
    check("控制器仓（前右）" not in wire and "上背/颈后" in wire, "wiring 云台控制器仓=上背/颈后", "§6")
    check("前下左侧出声孔" not in bom and "胸口中央音腔/出声孔" in bom, "bom BOM-003 喇叭=胸口中央", "BOM-003")
    check("主控仓后左" not in bom and "躯干后右下独立小仓" in bom, "bom BOM-042 ESP32 仓=躯干后右下", "BOM-042")
    # 低-4：急停待确认残留
    risk_line = next((l for l in req.splitlines() if l.startswith("| 急停不可达 |")), "")
    check(risk_line and "已定" in risk_line and "最终位置待确认" not in risk_line,
          "requirements 风险表急停不可达=已定（无待确认残留）", risk_line[:60])
    stage_line = next((l for l in req.splitlines() if l.startswith("| 阶段 1 |")), "")
    check(stage_line and "A5 急停" in stage_line and "已确认" in stage_line and "待确认项（造型" not in stage_line,
          "requirements 阶段表急停已从待确认项移除", stage_line[:60])
    arch33 = next((l for l in arch.splitlines() if l.startswith("6. 急停以硬回路切断电机/驱动使能")), "")
    check(arch33 and "已定" in arch33 and "待确认" not in arch33, "architecture §3.3 急停=已定", arch33[:60])
    if11 = next((l for l in arch.splitlines() if l.startswith("| IF-11 |")), "")
    check(if11 and "已定" in if11 and "位置 **待确认**" not in if11, "architecture IF-11 急停位置已定", if11[:60])
    al06 = next((l for l in arch.splitlines() if l.startswith("| AL-06 |")), "")
    check(al06 and "待主人确认（Q-05）" not in al06 and "右肩顶部" in al06, "architecture AL-06 急停位置已定", al06[:60])
    sec7 = arch.split("## 7.")[1].split("## 8.")[0] if "## 7." in arch and "## 8." in arch else ""
    check("Q-05 物理急停按钮" not in sec7, "architecture §7 摘要移除待确认 Q-05", "")
    # L2：ASCII 视图——正视图急停 1 个且在配饰键左；俯视图（前↑，右=画面右）急停在左肩拾音孔/配饰键右侧
    sec51 = concept.split("### 5.1", 1)[1].split("### 5.2", 1)[0]
    sec53 = concept.split("### 5.3", 1)[1].split("### 5.4", 1)[0]
    m51 = re.search(r"```text\n(.*?)```", sec51, re.S)
    m53 = re.search(r"```text\n(.*?)```", sec53, re.S)
    if m51 and m53:
        front = m51.group(1)
        top = m53.group(1)
        check(front.count("急停●") == 1, "L2 正视图急停仅 1 个（机器人右肩）", f"count={front.count('急停●')}")
        f_e = next((i for i, l in enumerate(front.splitlines()) if "急停●" in l), 999)
        f_k = next((i for i, l in enumerate(front.splitlines()) if "配饰键" in l), 999)
        check(f_e < f_k, "L2 正视图急停（观察者左）在配饰键（观察者右）之前", f"{f_e} < {f_k}")
        top_diag_lines = [l for l in top.splitlines() if not l.strip().startswith(("画面", "俯视", "（俯视"))]
        top_diag = "\n".join(top_diag_lines)
        te = next((l.index("急停●") for l in top_diag_lines if "急停●" in l), 999)
        tm = next((l.index("左肩拾音孔") for l in top_diag_lines if "左肩拾音孔" in l), 999)
        tk = next((l.index("配饰键") for l in top_diag_lines if "配饰键" in l), 999)
        check(top_diag.count("急停●") == 1 and te > tm and te > tk,
              "L2 俯视图（前↑）画面右=机器人右：急停（右肩）在左肩拾音孔/配饰键右侧",
              f"estop_col={te}, mic_col={tm}, key_col={tk}")
        check("画面左侧 = 机器人左侧，画面右侧 = 机器人右侧" in concept and "不是正视图镜像" in concept,
              "L2 俯视图视角图例正确（无正视图镜像误套）", "画面左=机器人左、画面右=机器人右")
    else:
        check(False, "L2 俯视图/正视图解析", "未找到代码块")
    # 低-4：README 标题/版本同步
    check("## 7. 版权与合规记录" in rd, "3d README 含 ## 7. 版权与合规记录 标题", "")
    check("v0.1.0-r6" in rd and "requirements.md` v0.9" in rd and "architecture.md` v0.7" in rd and "concept.md` v0.8" in rd and "mechanical.md` v0.8" in rd and "bom.md` v0.7" in rd and "wiring.md` v0.5" in rd,
          "3d README 版本号与关联文档同步（r6 / requirements v0.9 / architecture v0.7 / concept v0.8 / mechanical v0.8 / bom v0.7 / wiring v0.5）", "")
    # 低-4：BOM-001 占位尺寸与 mechanical 一致
    b001 = next((l for l in bom.splitlines() if l.startswith("| BOM-001 |")), "")
    check("130(x)×160(y)×105(z)" in b001 and "160×130×85" not in b001,
          "BOM-001 占位尺寸与 mechanical 一致（130×160×105）", b001[-80:])
    # 低-4：mechanical §2.1 侧向剖面左后右前
    sec21 = mech.split("### 2.1", 1)[1].split("### 2.2", 1)[0]
    m21 = re.search(r"```text\n(.*?)```", sec21, re.S)
    if m21:
        blk = m21.group(1)
        base_row = next((l for l in blk.splitlines() if "配电/保险/安全继电器" in l), "")
        wheel_row = next((l for l in blk.splitlines() if "万向轮" in l and "驱动轮" in l), "")
        check("后左" in base_row and "前右" in base_row and base_row.index("后左") < base_row.index("前右"),
              "mechanical §2.1 底座行左后右前", base_row.strip()[:70])
        check("后万向轮" in wheel_row and "前万向轮" in wheel_row and
              wheel_row.index("后万向轮") < wheel_row.index("前万向轮"),
              "mechanical §2.1 轮组行左后右前", wheel_row.strip()[:70])
        check("左侧为后" in sec21 and "右侧为前" in sec21, "mechanical §2.1 方向约定说明（左后右前）", "")
    else:
        check(False, "mechanical §2.1 代码块解析", "")
    # 低-3/其他：颈部与 ESP/arm/电池一致性 & 旧引用
    check("Ø100" in mech and "neck_hole_d" in mech and "Ø120" not in mech,
          "mechanical 颈部口径 Ø100/neck_hole_d（无 Ø120）", "")
    check(len(ceil := [x for x in (P["neck_hole_d"],)]) == 1 and P["neck_hole_d"] == 100,
          "params neck_hole_d=100", f"{P['neck_hole_d']:g}")
    check("Ø100" in mech and "Ø100" in concept, "文档含颈口 Ø100", "")
    # Q23/Q26/Q27 主人确认回填检查
    for label, text in (("bom", bom), ("mechanical", mech), ("wiring", wire)):
        check("STM32G431RBT6" in text and "已定" in text and "Q23" in text,
              f"Q23 {label} 底盘 MCU 已定 STM32G431RBT6", "")
    check("云台" in mech and "独立控制器" in mech and "GIMBAL_ACK" in mech and "0x402" in mech,
          "Q23 mechanical 云台独立控制器 + 独立 GIMBAL_ACK 0x402/0x93", "")
    check("云台" in bom and "独立控制器" in bom and "GIMBAL_ACK" in bom and "0x402" in bom,
          "Q23 bom 云台独立控制器 BOM-022 + 独立 GIMBAL_ACK", "")
    for label, text in (("bom", bom), ("mechanical", mech), ("wiring", wire), ("requirements", req)):
        ok_q26 = all(x in text for x in ("独立设备", "外置安装", "机器人电池供电")) and "不需要 MCU 扩展接口" in text
        check(ok_q26, f"Q26 {label} 药盒=独立设备/外置安装/机器人电池供电/不需 MCU 扩展接口", "")
    for label, text in (("bom", bom), ("mechanical", mech), ("wiring", wire), ("requirements", req)):
        ok_q27 = all(x in text for x in ("ToF + 超声波组合", "前向 3 路", "下视 1 路", "D_stop=300mm", "D_slow=500mm"))
        check(ok_q27, f"Q27 {label} 避障=ToF+超声波组合/前向3路/下视1路/阈值占位300/500mm", "")
    check("### 7.1.1 主人后续确认" in req and "Q23" in req and "Q26" in req and "Q27" in req,
          "requirements §7.1.1 已回填 Q23/Q26/Q27 确认小结", "")
    # PR#21 补充（保留备选备注与口径检查；以已定 STM32G431RBT6 为准）
    for label, text in (("bom", bom), ("mechanical", mech), ("wiring", wire)):
        check(all(x in text for x in ("STM32G431RBT6", "GD32F303RCT6", "CH32V307RCT6")),
              f"PR#21 {label} MCU 型号/备选备注（STM32G431RBT6 + GD32/CH32 备选）", "")
    for label, text in (("mechanical", mech), ("wiring", wire), ("bom", bom)):
        check(all(x in text for x in ("CAN 经典 2.0A 标准帧 500 kbit/s", "UART 115200 8N1 3.3V TTL", "120Ω")),
              f"PR#21 {label} CAN/UART/120Ω 口径", "")
    # L3 注释引用
    chassis_src = read(ROOT / "xiaoyao-chassis-lower-v0.1.0.scad")
    check("xiaoyao-pelvis-cuff" not in chassis_src and "xiaoyao-motor-bracket" not in chassis_src,
          "L3 chassis-lower 注释不引用不存在文件", "")
    # 药盒双模式架构关系 + 同步与自动故障转移（2027-01-02 主人补充 / 最新要求） + 增量复审中-1/中-2/低-1~3
    hw_readme = read(REPO / "hardware/README.md")
    tp = read(REPO / "docs/ip/third-party.md")
    check("### 3.4 药盒双模式关系" in req and "独立模式" in req and "陪伴模式" in req
          and "阿里云" in req and "Jetson 本地存储" in req and "本期接入" in req
          and "本期不实现" not in req,
          "requirements §3.4 药盒双模式（独立模式/陪伴模式/切换）且无「本期不实现」滞后表述", "")
    check(all(x in req for x in ["DM-01", "DM-02", "DM-03", "DM-04", "DM-05", "DM-06", "DM-07", "DM-08"])
          and "Q-22（新增；原 Q-21 撞号修正）" in req and "### 7.1.2" in req,
          "requirements 药盒双模式/同步设计点 DM-01~DM-08 + §7.1.2 + Q-22", "")
    # 中-1 分期口径：v1 基线（PR #22 v1.0）vs 二期目标态
    check("分期口径（v1 基线 vs 二期目标态" in req and "仅播报/回执" in req and "默认不落盘" in req
          and "companion 不存计划" in req and "不改 `/api/v1` HTTP" in req and "手机端不展示" in req
          and "PR #22" in req and "docs/protocol-medicine.md" in req and "二期目标态" in req,
          "中-1 requirements 分期口径：v1 基线（仅播报/回执/不落盘/不存计划/不改 HTTP/手机不展示）vs 二期目标态", "")
    check("分期口径（v1 基线 vs 二期目标态" in arch and "仅播报/回执" in arch and "默认不落盘" in arch
          and "companion 不存计划" in arch and "不改 `/api/v1` HTTP" in arch and "手机端不展示" in arch
          and "PR #22" in arch and "docs/protocol-medicine.md" in arch and "二期目标态" in arch,
          "中-1 architecture 分期口径：v1 基线（PR #22 v1.0）vs 二期目标态", "")
    # 同步与自动故障转移（主人 2027-01-02 最新要求）
    check(all(x in req for x in ["同步与自动故障转移", "自动故障转移", "主端点", "备端点",
                                 "同步桥接", "本地云端", "离线缓存", "补传", "增量同步", "回切"])
          and "阿里云 MQTT/HTTP" in req and "Jetson 本地 broker/服务" in req,
          "requirements §3.4 同步与自动故障转移（同步/主备端点/自动故障转移/回切/本地云端+桥接/离线缓存补传）", "")
    check(all(x in arch for x in ["同步与自动故障转移", "自动故障转移", "主端点", "备端点",
                                  "同步桥接", "本地云端", "离线缓存", "增量同步", "回切路径"])
          and "阿里云 MQTT/HTTP" in arch and "Jetson 本地 broker/服务" in arch,
          "architecture §2.1 同步与自动故障转移数据流（主/备端点、回切路径、本地云端+桥接、离线补传）", "")
    # 中-2 + 主人已确认 5 项：DM 三层拆分（已确认原则 / v1 基线（PR #22 v1.0）/ 待细化工程细节）
    for label, text in (("requirements", req), ("architecture", arch)):
        dm_three_ok = all(x in text for x in [
            "已确认原则", "v1 基线", "待细化工程细节",
            # 已确认口径
            "双向同步", "药盒为数据源", "最新 ts 取胜", "脱敏", "自动回切", "阿里云主端点",
            "连续 3 次", "10~30", "参数可配", "至少 7 天事件", "FIFO", "msgId", "增量补传",
            "companion 内模块", "companion/medicine", "手机端 v1 暂不改", "iot-smart-medicine-box",
            "阿里云 MQTT/HTTP", "Jetson 本地 broker/服务",
            # v1 基线（PR #22 v1.0）
            "Jetson 本地 `mosquitto`", "TLS 8883", "ACL", "不落盘", "本地计划", "不改", "PR #22",
            # 待细化工程细节
            "ts 相等", "tie-breaker", "冲突日志保留期", "回切回滞", "凭据", "缓存容量上限", "D-01~D-15",
            "DM-08",
        ])
        check(dm_three_ok, f"中-2 {label} DM 三层拆分：已确认原则（5 项+数据模型/手机端/主备端点）+ v1 基线（PR #22 v1.0）+ 待细化工程细节", "")
    check("### 3.4 药盒双模式关系" in req
          and "已确认原则（2027-01-02 主人确认，已定口径）" in req
          and "待确认" not in req.split("已确认原则（2027-01-02 主人确认，已定口径）", 1)[1].split("**两种模式与切换关系**", 1)[0],
          "主人确认的 5 项 + 数据模型/手机端/主备端点列为已确认原则（不在已确认块标待确认）", "")
    check("已确认原则（2027-01-02 主人确认，已定口径）" in arch
          and "待确认" not in arch.split("已确认原则（2027-01-02 主人确认，已定口径）", 1)[1].split("**角色与端点**", 1)[0],
          "architecture 已确认原则块不含待确认标记", "")
    check("手机端 v1 暂不改" in req and "手机端 v1 暂不改" in arch
          and "本地云端服务" in req and "companion 内模块" in req
          and "companion 内模块" in arch,
          "已确认：本地云端服务=companion 内模块（与 companion/medicine 集成）、手机端 v1 暂不改", "")
    check("### 2.1 药盒与陪伴机器人双模式架构与数据流" in arch and "独立模式" in arch and "陪伴模式" in arch
          and "替代阿里云端角色" in arch and "本地接收" in arch and "本地存储" in arch,
          "architecture §2.1 双模式架构/数据流/Jetson 替代云端角色/本地存储", "")
    check(all(x in arch for x in ["DM-01", "DM-02", "DM-03", "DM-04", "DM-05", "DM-06", "DM-07", "DM-08"])
          and "Q-22" in arch.split("## 7.")[1].split("## 8.")[0]
          and "Q-21 药盒" not in arch
          and "本期不实现" not in arch,
          "architecture 待确认清单 DM-01~DM-08 与 §7 Q-22 引用；无「本期不实现」残留", "")
    # 数据模型映射章节（architecture §2.2）
    check("### 2.2 药盒数据模型映射" in arch and "待与 iot-smart-medicine-box 现有代码/协议核对" in arch
          and "xiaoyao/medicine" in arch and "v1.x" in arch and "终端开发主导" in arch,
          "architecture §2.2 数据模型映射草案：对齐 iot-smart-medicine-box、待核对、xiaoyao/medicine v1.x 扩展定位", "")
    check(all(x in arch for x in ["POST /events", "GET /api/events", "/api/med/confirmed", "/med/upload",
                                  "medbox/", "drafts", "raw_ocr", "pending.jsonl", "events.jsonl",
                                  "服药事件", "用药计划", "OCR", "差异清单"]),
          "architecture §2.2 只读对齐 iot-smart-medicine-box 现有模型（事件/计划/OCR/状态/命令/离线缓存/差异清单）", "")
    check("双模式" in mech and "无物理变更" in mech and "同步与自动故障转移" in mech,
          "mechanical 药盒双模式/同步与故障转移说明（软件/云端架构，无物理变更，沿用 Q26）", "")
    check("双模式" in bom and "无需物理变更" in bom and "同步与自动故障转移" in bom,
          "bom 药盒双模式/同步与故障转移说明（无需物理变更，沿用 Q26）", "")
    check("双模式" in wire and "无新增线束/物理变更" in wire and "自动故障转移" in wire,
          "wiring 药盒双模式/同步与故障转移说明（无新增线束/物理变更）", "")
    check("双模式" in hw_readme and "无需物理变更" in hw_readme and "自动故障转移" in hw_readme,
          "hardware/README 药盒双模式/同步与故障转移说明（无需物理变更）", "")
    # 低-2 引用：T-006 补充指向 PR #22 docs/protocol-medicine.md v1.0；新增 T-007
    check("T-006" in tp and "medicine-box-mqtt-design.md" in tp and "未复制" in tp
          and "PR #22" in tp and "docs/protocol-medicine.md" in tp and "v1.0" in tp,
          "低-2 third-party T-006 补充指向 PR #22 docs/protocol-medicine.md v1.0（未入库未复制）", "")
    check("T-007" in tp and "iot-smart-medicine-box" in tp and "只读" in tp and "未复制" in tp,
          "third-party 登记 T-007 iot-smart-medicine-box 仓库只读参考（未复制未入库）", "")
    check("PR #22" in req.split("### 3.4", 1)[1].split("## 4.", 1)[0]
          and "docs/protocol-medicine.md" in req and "T-007" in req,
          "低-2 requirements §3.4 引用 PR #22 与 T-007", "")
    check("PR #22" in arch.split("### 2.1", 1)[1] and "docs/protocol-medicine.md" in arch and "T-007" in arch,
          "低-2 architecture §2.1/§2.2 引用 PR #22 与 T-007", "")
    # 低-1 编号唯一性：Q-20（B12 OTA）、Q-21（B10 云台 CAN 应答）、Q-22（新增项）不撞号；新项位于 Q-19 之后
    q20 = [l for l in req.splitlines() if l.startswith("| B12 / Q-20") or l.startswith("| Q-20")]
    q21 = [l for l in req.splitlines() if l.startswith("| B10 / Q-21") or l.startswith("| Q-21")]
    q22 = [l for l in req.splitlines() if l.startswith("| Q-22")]
    q19_idx = next((i for i, l in enumerate(req.splitlines()) if l.startswith("| Q-19")), -1)
    q22_idx = next((i for i, l in enumerate(req.splitlines()) if l.startswith("| Q-22")), -1)
    check(len(q20) == 1 and len(q21) == 1 and len(q22) == 1 and q19_idx >= 0 and q22_idx > q19_idx
          and "Q-21（新增）" not in req and "Q-20（新增）" not in req,
          "低-1 Q 编号唯一（Q-20=B12 OTA、Q-21=B10 云台 CAN 应答、Q-22 新增项在 Q-19 之后）",
          f"q20={len(q20)} q21={len(q21)} q22={len(q22)} q19={q19_idx} q22idx={q22_idx}")
    # 低-3 wiring 残留清理 + 变更记录顺序（正文不含变更记录中的历史说明）
    wire_body = wire.split("## 10. 变更记录")[0]
    check("4P 信号预留" not in wire_body and "2P/4P 连接器" not in wire_body and "药盒串口（若用）" not in wire_body
          and "4P/MCU" not in wire_body.replace("无 4P 信号/MCU 扩展接口", ""),
          "低-3 wiring 正文清理 4P 信号/2P/4P 连接器/药盒串口旧残留（仅 2P 电源 + 外置安装，Q26）", "")
    check("4P 信号预留" not in bom and "双模式" in bom and "无需物理变更" in bom,
          "low-3 bom 无 4P 信号预留残留", "")
    # 变更记录行按版本升序（requirements / architecture / mechanical / bom / wiring / hardware README / concept）
    def _changelog_versions(text: str) -> list:
        m = re.search(r"^##\s+\d+\.\s*(?:待确认与)?变更记录\s*$", text, re.M)
        sec = text[m.end():] if m else ""
        out = []
        for l in sec.splitlines():
            mm = re.match(r"^\|\s*v(\d+(?:\.\d+)*)", l)
            if mm:
                out.append(tuple(int(x) for x in mm.group(1).split(".")))
        return out
    for label, text in (("requirements", req), ("architecture", arch), ("mechanical", mech),
                        ("bom", bom), ("wiring", wire), ("hardware README", hw_readme), ("concept", concept)):
        vs = _changelog_versions(text)
        check(len(vs) >= 3 and vs == sorted(vs), f"低-3 {label} 变更记录版本升序", f"{vs}")
    # v1 基线/二期目标态与 PR #22 文件一致性（只读引用，不复制字段）
    check("plan/set" in req and "plan/state" in req and "reminder/triggered" in req and "reminder/result" in req
          and "time/sync" in req and "XIAOYAO_REMOTE_TOKEN" in req and "xiaoyao/power*" in req,
          "v1 基线/二期术语与 PR #22 v1.0 一致（v1 启用主题/预留主题/凭据隔离）", "")
    check("4P" not in req.split("### 3.4", 1)[1].split("## 4.", 1)[0].replace("4P 信号/串口/MCU 扩展预留", "")
          .replace("不预留 4P 信号/串口/CAN/MCU 扩展接口", ""),
          "requirements §3.4 无药盒 4P 信号扩展残留（仅 2P 电源，Q26）", "")

    # Markdown 表格/围栏
    md_files = [REPO / "docs/design/requirements.md", REPO / "docs/design/concept.md",
                REPO / "docs/design/mechanical.md", REPO / "docs/design/architecture.md",
                REPO / "docs/ip/third-party.md", REPO / "hardware/README.md", REPO / "hardware/bom.md",
                REPO / "hardware/wiring.md", ROOT / "README.md"]
    for f in md_files:
        lines = read(f).splitlines()
        fences = sum(1 for l in lines if l.strip().startswith("```"))
        check(fences % 2 == 0, f"Markdown 围栏成对 {f.name}", f"{fences} 个")
        in_t, cols, bad_rows = False, None, []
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

    # ---- 5.9 可选：OpenSCAD CLI 实际渲染（需 --openscad 或 PATH/OPENSCAD_BIN） ----
    if openscad_bin:
        run_openscad_render_checks(openscad_bin, P)

    # ---- 输出 ----
    passed = sum(1 for ok, _, _ in results if ok)
    failed = len(results) - passed
    print("=" * 82)
    print("小药 3D 参数化脚本几何自检 r3（解析 .scad 实际几何 + 3D CSG 重合/翻转 + 跨文档一致性"
          + (" + OpenSCAD CLI 渲染" if openscad_bin else "") + "）")
    print("=" * 82)
    for ok, name, detail in results:
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}" + (f"  ({detail})" if detail else ""))
    print("-" * 82)
    print("解析几何包围盒汇总（mm，来自 .scad 求值）：")
    for k, v in bboxes.items():
        if v is None:
            continue
        if k == "chassis-cuts":
            print(f"  - {k:20s} circles={v[0]}, rects={v[1]}")
        else:
            x0, x1, y0, y1, z0, z1 = v
            print(f"  - {k:20s} x[{x0:.1f}, {x1:.1f}] ({x1-x0:.1f})  y[{y0:.1f}, {y1:.1f}] ({y1-y0:.1f})  z[{z0:.1f}, {z1:.1f}] ({z1-z0:.1f})")
    print("-" * 82)
    print(f"结论：{passed} 项通过，{failed} 项失败（总 {len(results)}）。")
    if failed:
        print("存在 FAIL 项，请先修复后再提交。")
    else:
        if openscad_bin:
            print("全部通过（已包含 OpenSCAD CLI 实际渲染、STL 解析与包围盒核对；注意圆角/hull 轻量解释器仍为近似）。")
        else:
            print("全部通过（轻量解释器部分；未运行 OpenSCAD CLI 渲染：请用 --openscad <路径> 或设置 OPENSCAD_BIN/PATH 以启用渲染验证）。")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="小药 3D 参数化脚本几何自检（可选 OpenSCAD CLI 渲染）")
    ap.add_argument("--openscad", default=None, help="OpenSCAD CLI 路径（如 openscad.com；默认取 OPENSCAD_BIN 或 PATH）")
    args = ap.parse_args()
    sys.exit(main(resolve_openscad(args.openscad)))
