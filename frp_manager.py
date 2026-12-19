#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRP 隧道控制台入口。

实现已拆分到 `frp_panel` 包；本文件保留原有命令行入口与测试/脚本兼容导出。
"""

from __future__ import annotations

from frp_panel import *  # noqa: F401,F403
from frp_panel.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
