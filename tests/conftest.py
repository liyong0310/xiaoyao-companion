"""确保直接运行 `pytest` 时可导入仓库根目录下的 companion 包。"""
from __future__ import annotations

import pathlib
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
