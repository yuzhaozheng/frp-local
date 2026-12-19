"""命令行入口。"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional

from .constants import APP_NAME, APP_VERSION, BASE_DIR, DEFAULT_PANEL_PORT
from .http_server import FrpHTTPServer, Handler
from .manager import Manager
from .utils import as_int, log_line

def port_in_use(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except Exception:
        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    parser.add_argument("--port", type=int, default=0, help=f"面板端口（默认 {DEFAULT_PANEL_PORT}）")
    parser.add_argument("--frp-dir", default="", help="覆盖 frp 运行目录（frpc.exe 所在目录）")
    parser.add_argument("--data-dir", default="", help="覆盖数据目录（默认 ./data）")
    parser.add_argument("--access-key", default="", help="首次初始化访问密钥（仅当 data/access_key.json 不存在时生效）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--autostart", action="store_true", help="登录自启动模式（等待旧进程出现后再拉起隧道）")
    parser.add_argument("--version", action="store_true", help="显示版本")
    args = parser.parse_args(argv)

    if args.version:
        try:
            sys.stdout.write(f"{APP_NAME} {APP_VERSION}\n")
        except Exception:
            pass
        return 0

    env_data_dir = os.environ.get("FRP_MANAGER_DATA_DIR")
    data_dir = Path(args.data_dir or env_data_dir or (BASE_DIR / "data"))
    try:
        manager = Manager(data_dir=data_dir, frp_dir=(args.frp_dir or None), autostart_mode=args.autostart, access_key=(args.access_key or None))
    except Exception as exc:
        log_line(f"初始化失败: {exc!r}")
        try:
            sys.stderr.write(f"初始化失败：{exc}\n")
        except Exception:
            pass
        return 1

    host = args.host
    configured_port = as_int(manager.settings.get("panel_port"), DEFAULT_PANEL_PORT) or DEFAULT_PANEL_PORT
    port = args.port or configured_port
    url_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = f"http://{url_host}:{port}/"

    if port_in_use(url_host, port):
        log_line(f"端口 {port} 已被占用，视为面板已在运行：{url}")
        if not args.no_browser and not args.autostart:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        try:
            sys.stdout.write(f"{APP_NAME} 已在运行：{url}\n")
        except Exception:
            pass
        return 0

    try:
        server = FrpHTTPServer((host, port), Handler, manager)
    except OSError as exc:
        log_line(f"绑定 {host}:{port} 失败: {exc}")
        try:
            sys.stderr.write(f"无法监听 {host}:{port}：{exc}\n")
        except Exception:
            pass
        return 1

    log_line(f"{APP_NAME} {APP_VERSION} 启动：{url}")
    try:
        sys.stdout.write(f"{APP_NAME} 已启动：{url}\n按 Ctrl+C 退出\n")
        sys.stdout.flush()
    except Exception:
        pass

    if not args.no_browser and not args.autostart:
        threading.Timer(0.5, lambda: _safe_open(url)).start()

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown()
        server.server_close()
        log_line("面板已退出")
    return 0


def _safe_open(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass
