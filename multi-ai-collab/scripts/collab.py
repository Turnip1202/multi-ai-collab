#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""collab 命令行入口（包结构版）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from collab_lib import *
    from collab_lib.cli import main
except ModuleNotFoundError as exc:
    print("错误: 未找到 collab_lib/ 包。请把技能目录下的 scripts/collab.py 与 scripts/collab_lib/ 整体复制到当前目录。", file=sys.stderr)
    print(f"详情: {exc}", file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    sys.exit(main())
