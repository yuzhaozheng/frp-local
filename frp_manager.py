#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRP 隧道控制台 —— 本机 frpc 进程/配置管理与观测工具。

只依赖 Python 标准库；SSH 服务器观测为可选功能（安装 paramiko 后启用）。
启动后在浏览器打开 http://127.0.0.1:18765
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import datetime as _dt
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

APP_NAME = "FRP 隧道控制台"
APP_VERSION = "1.5.0"
BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
DEFAULT_PANEL_PORT = 18765
DEFAULT_SERVER_ADDR = "203.0.113.10"
DEFAULT_SERVER_PORT = 7000
DEFAULT_FRP_DIR_POSIX = str(BASE_DIR / "frp_runtime")
STARTUP_FILE_NAME = "FRP-Tunnel-Manager.vbs"

# 本机 Docker 前置条件
DOCKER_STATUS_CACHE_SECONDS = 10.0
DOCKER_PROBE_TIMEOUT = 4.0
DOCKER_START_TIMEOUT = 150.0
DOCKER_POLL_INTERVAL = 1.0

# 访问控制
SESSION_COOKIE_NAME = "frp_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
PBKDF2_ITERATIONS = 200_000
ACCESS_KEY_MIN_LENGTH = 6
ACCESS_KEY_MAX_LENGTH = 128
LOGIN_MAX_FAILURES = 8
LOGIN_FAILURE_WINDOW = 300
# frpc 日志里的连接错误只有在最近这段时间内才算“当前异常”，超过后视为历史错误已恢复
LOG_ERROR_FRESH_SECONDS = 60

try:  # Python 3.11+
    import tomllib as _tomllib  # type: ignore
except Exception:  # pragma: no cover - 兼容旧版 Python
    _tomllib = None

try:  # 可选依赖：仅服务器观测需要
    import paramiko as _paramiko  # type: ignore
except Exception:  # pragma: no cover
    _paramiko = None


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

_LOG_LOCK = threading.Lock()
_LOG_FILE: Optional[Path] = None


def log_line(message: str) -> None:
    """写入管理面板自己的日志文件；兼容 pythonw（没有 stderr）。"""
    global _LOG_FILE
    try:
        if _LOG_FILE is None:
            return
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOG_LOCK:
            with open(_LOG_FILE, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(f"{stamp} {message}\n")
    except Exception:
        pass


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y", "是")


def as_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if value is None or value == "":
        return default
    try:
        return int(str(value).strip())
    except Exception:
        return default


def normalize_path(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(path))
    except Exception:
        return path


def same_path(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return normalize_path(a) == normalize_path(b)


def parse_list(value: Any) -> List[str]:
    """把数组或逗号/换行分隔的字符串整理成去重列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[\n,，;；]+", value)
    elif isinstance(value, (list, tuple)):
        raw = [str(x) for x in value]
    else:
        raw = [str(value)]
    out: List[str] = []
    for item in raw:
        item = item.strip()
        if item and item not in out:
            out.append(item)
    return out


# ---------------------------------------------------------------------------
# 极简 TOML 读取（仅用于没有 tomllib 的旧 Python / 导入既有 frpc 配置）
# ---------------------------------------------------------------------------

def _strip_toml_comment(line: str) -> str:
    in_str = False
    quote = ""
    escaped = False
    for idx, ch in enumerate(line):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                in_str = False
        else:
            if ch in ('"', "'"):
                in_str = True
                quote = ch
            elif ch == "#":
                return line[:idx]
    return line


def _split_toml_items(inner: str) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    in_str = False
    quote = ""
    escaped = False
    depth = 0
    for ch in inner:
        if in_str:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                in_str = False
            continue
        if ch in ('"', "'"):
            in_str = True
            quote = ch
            buf.append(ch)
        elif ch in "[{":
            depth += 1
            buf.append(ch)
        elif ch in "]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_toml_value(raw: str) -> Any:
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [_parse_toml_value(p) for p in _split_toml_items(inner)]
    if raw.startswith('"') and raw.endswith('"'):
        try:
            return json.loads(raw)
        except Exception:
            return raw[1:-1]
    if raw.startswith("'") and raw.endswith("'"):
        return raw[1:-1]
    if raw == "true":
        return True
    if raw == "false":
        return False
    try:
        return int(raw.replace("_", ""))
    except Exception:
        pass
    try:
        return float(raw.replace("_", ""))
    except Exception:
        return raw


def _set_dotted(target: Dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    cur = target
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    if parts:
        cur[parts[-1]] = value


def toml_loads(text: str) -> Dict[str, Any]:
    if _tomllib is not None:
        try:
            return _tomllib.loads(text)
        except Exception:
            pass  # 退回容错解析

    root: Dict[str, Any] = {}
    current: Dict[str, Any] = root
    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line.startswith("[[") and line.endswith("]]"):
            section = line[2:-2].strip()
            target = root
            parts = [p.strip() for p in section.split(".") if p.strip()]
            for part in parts[:-1]:
                nxt = target.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    target[part] = nxt
                target = nxt
            arr = target.get(parts[-1]) if parts else None
            if not isinstance(arr, list):
                arr = []
                if parts:
                    target[parts[-1]] = arr
            current = {}
            arr.append(current)
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            cur = root
            for part in [p.strip() for p in section.split(".") if p.strip()]:
                nxt = cur.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    cur[part] = nxt
                cur = nxt
            current = cur
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        _set_dotted(current, key.strip(), _parse_toml_value(value.strip()))
    return root


def toml_quote(value: str) -> str:
    # JSON 字符串转义是 TOML basic string 的合法子集
    return json.dumps(str(value), ensure_ascii=False)


# ---------------------------------------------------------------------------
# 默认设置 & 隧道规范化
# ---------------------------------------------------------------------------

def default_settings() -> Dict[str, Any]:
    env_frp_dir = os.environ.get("FRP_MANAGER_FRP_DIR")
    if env_frp_dir:
        frp_dir = env_frp_dir
    elif os.name == "nt":
        frp_dir = str(Path.home() / "frp_0.61.0_windows_amd64")
    else:
        frp_dir = DEFAULT_FRP_DIR_POSIX
    return {
        "frp_dir": frp_dir,
        "frpc_bin": "frpc.exe" if os.name == "nt" else "frpc",
        "server_addr": DEFAULT_SERVER_ADDR,
        "server_port": DEFAULT_SERVER_PORT,
        "auth_method": "token",
        "auth_token": "",
        "tls_enable": True,
        "public_host": DEFAULT_SERVER_ADDR,
        "vhost_http_port": DEFAULT_SERVER_PORT,
        "vhost_https_port": 0,
        "log_level": "info",
        "log_max_days": 3,
        "ssh_host": "",
        "ssh_port": 22,
        "ssh_user": "root",
        "ssh_key": "",
        "ssh_password_enc": "",
        "frps_service": "frps",
        "frps_config": "/opt/frp/frps.toml",
        "panel_port": DEFAULT_PANEL_PORT,
        "server_cache_seconds": 12,
    }


SETTINGS_EDITABLE = {
    "frp_dir", "frpc_bin", "server_addr", "server_port", "auth_method",
    "tls_enable", "public_host", "vhost_http_port", "vhost_https_port",
    "log_level", "log_max_days", "ssh_host", "ssh_port", "ssh_user",
    "ssh_key", "frps_service", "frps_config", "panel_port",
    "server_cache_seconds",
}

TUNNEL_TYPES = ("tcp", "udp", "http")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$")


def normalize_tunnel(data: Dict[str, Any], existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = dict(existing or {})
    base.update(data or {})
    tunnel_type = str(base.get("type", "tcp")).strip().lower()
    local_port = as_int(base.get("local_port"))
    remote_port = as_int(base.get("remote_port"))
    return {
        "id": base.get("id") or uuid.uuid4().hex[:10],
        "name": str(base.get("name", "")).strip(),
        "type": tunnel_type,
        "local_ip": str(base.get("local_ip") or "127.0.0.1").strip(),
        "local_port": local_port if local_port is not None else 0,
        "remote_port": remote_port if tunnel_type in ("tcp", "udp") else None,
        "custom_domains": parse_list(base.get("custom_domains")),
        "host_header_rewrite": str(base.get("host_header_rewrite") or "").strip(),
        "locations": parse_list(base.get("locations")),
        "auto_start": as_bool(base.get("auto_start"), False),
        "note": str(base.get("note") or "").strip()[:200],
        "created_at": base.get("created_at") or now_iso(),
        "updated_at": now_iso(),
    }


def validate_tunnel(tunnel: Dict[str, Any], tunnels: List[Dict[str, Any]], settings: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    name = tunnel.get("name", "")
    if not name:
        errors.append("请填写隧道名称")
    elif not NAME_RE.match(name):
        errors.append("隧道名称只能包含字母、数字、点、下划线和短横线，且以字母或数字开头（最长 64 位）")

    for other in tunnels:
        if other.get("id") == tunnel.get("id"):
            continue
        if other.get("name") == name:
            errors.append(f"隧道名称「{name}」已存在")

    ttype = tunnel.get("type")
    if ttype not in TUNNEL_TYPES:
        errors.append("隧道类型仅支持 tcp / udp / http")

    local_ip = tunnel.get("local_ip", "")
    if not local_ip or any(ch.isspace() for ch in local_ip) or "/" in local_ip or ":" in local_ip:
        errors.append("本机地址请填写 IPv4 或主机名（例如 127.0.0.1），不要带端口")
    local_port = tunnel.get("local_port")
    if not isinstance(local_port, int) or not (1 <= local_port <= 65535):
        errors.append("本机端口必须是 1–65535 之间的整数")

    if ttype in ("tcp", "udp"):
        remote_port = tunnel.get("remote_port")
        if not isinstance(remote_port, int) or not (1 <= remote_port <= 65535):
            errors.append("服务器入口端口必须是 1–65535 之间的整数")
        else:
            reserved = set()
            for key in ("server_port", "vhost_http_port"):
                val = as_int(settings.get(key))
                if val:
                    reserved.add(val)
            if remote_port in reserved:
                errors.append(f"服务器入口端口 {remote_port} 已被 frps 占用，请换一个端口")
            for other in tunnels:
                if other.get("id") == tunnel.get("id"):
                    continue
                if other.get("type") in ("tcp", "udp") and as_int(other.get("remote_port")) == remote_port:
                    errors.append(f"服务器入口端口 {remote_port} 已被隧道「{other.get('name')}」占用")
                    break
    elif ttype == "http":
        domains = tunnel.get("custom_domains") or []
        if not domains:
            errors.append("HTTP 隧道需要填写至少一个访问域名（可以是服务器 IP，例如 203.0.113.10）")
        for domain in domains:
            if "://" in domain or "/" in domain or ":" in domain or not HOST_RE.match(domain):
                errors.append(f"域名格式不正确：{domain}（只填主机名或 IP，不要带 http:// 或端口）")
        for other in tunnels:
            if other.get("id") == tunnel.get("id") or other.get("type") != "http":
                continue
            shared = set(domains) & set(other.get("custom_domains") or [])
            if shared and not (tunnel.get("locations") or other.get("locations")):
                errors.append(
                    f"域名 {', '.join(sorted(shared))} 已被 HTTP 隧道「{other.get('name')}」使用；"
                    "如需共用域名，请为两条隧道分别设置路径前缀"
                )
                break
        for loc in tunnel.get("locations") or []:
            if not loc.startswith("/"):
                errors.append(f"路径前缀必须以 / 开头：{loc}")
    return errors


def normalize_project(data: Dict[str, Any], existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = dict(existing or {})
    base.update(data or {})
    raw_port = base.get("port")
    if raw_port in (None, ""):
        port: Any = None
    else:
        parsed = as_int(raw_port)
        port = parsed if parsed is not None else raw_port
    return {
        "id": base.get("id") or uuid.uuid4().hex[:10],
        "name": str(base.get("name") or "").strip(),
        "work_dir": str(base.get("work_dir") or "").strip(),
        "command": str(base.get("command") or "").strip(),
        "port": port,
        "requires_docker": as_bool(base.get("requires_docker"), False),
        "auto_start": as_bool(base.get("auto_start"), False),
        "note": str(base.get("note") or "").strip()[:200],
        "created_at": base.get("created_at") or now_iso(),
        "updated_at": now_iso(),
    }


def validate_project(project: Dict[str, Any], projects: List[Dict[str, Any]]) -> List[str]:
    errors: List[str] = []
    name = project.get("name") or ""
    if not name:
        errors.append("请填写项目名称")
    elif len(name) > 64:
        errors.append("项目名称不能超过 64 个字符")
    elif any(ord(ch) < 32 for ch in name):
        errors.append("项目名称不能包含控制字符")
    for other in projects:
        if other.get("id") == project.get("id"):
            continue
        if str(other.get("name") or "").strip() == name:
            errors.append(f"项目名称「{name}」已存在")
            break

    command = project.get("command") or ""
    if not command:
        errors.append("请填写启动命令")
    elif len(command) > 500:
        errors.append("启动命令不能超过 500 个字符")
    elif "\n" in command or "\r" in command:
        errors.append("启动命令只能填写一行")

    work_dir = project.get("work_dir") or ""
    if not work_dir:
        errors.append("请填写工作目录")
    elif len(work_dir) > 500:
        errors.append("工作目录不能超过 500 个字符")
    elif "\n" in work_dir or "\r" in work_dir:
        errors.append("工作目录只能填写一行")

    port = project.get("port")
    if port is not None:
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            errors.append("端口必须是 1–65535 之间的整数（留空表示不检测端口）")
        else:
            for other in projects:
                if other.get("id") == project.get("id"):
                    continue
                if as_int(other.get("port")) == port:
                    errors.append(f"端口 {port} 已被项目「{other.get('name')}」使用")
                    break
    return errors


def public_endpoint(tunnel: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    host = str(settings.get("public_host") or settings.get("server_addr") or "").strip()
    ttype = tunnel.get("type")
    if ttype in ("tcp", "udp"):
        port = as_int(tunnel.get("remote_port"), 0) or 0
        url = f"{ttype}://{host}:{port}" if host else ""
        return {"host": host, "port": port, "url": url, "display": f"{host}:{port}"}
    domains = tunnel.get("custom_domains") or []
    domain = domains[0] if domains else host
    port = as_int(settings.get("vhost_http_port"), 80) or 80
    suffix = "" if port == 80 else f":{port}"
    url = f"http://{domain}{suffix}" if domain else ""
    return {"host": domain, "port": port, "url": url, "display": f"http://{domain}{suffix}"}


# ---------------------------------------------------------------------------
# Windows DPAPI（用于加密保存 SSH 密码）
# ---------------------------------------------------------------------------

def _dpapi_crypt(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI only available on Windows")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise RuntimeError("DPAPI operation failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def protect_secret(secret: str) -> str:
    if not secret:
        return ""
    raw = secret.encode("utf-8")
    if os.name == "nt":
        try:
            return "dpapi:" + base64.b64encode(_dpapi_crypt(raw, True)).decode("ascii")
        except Exception as exc:
            log_line(f"DPAPI protect failed: {exc}")
    return "plain:" + base64.b64encode(raw).decode("ascii")


def unprotect_secret(token: str) -> str:
    if not token:
        return ""
    try:
        if token.startswith("dpapi:"):
            return _dpapi_crypt(base64.b64decode(token[6:]), False).decode("utf-8")
        if token.startswith("plain:"):
            return base64.b64decode(token[6:]).decode("utf-8")
    except Exception as exc:
        log_line(f"unprotect_secret failed: {exc}")
    return ""


# ---------------------------------------------------------------------------
# 进程扫描 & 启停
# ---------------------------------------------------------------------------

def _extract_config_arg(cmdline: str) -> str:
    if not cmdline:
        return ""
    match = re.search(r'(?:^|\s)(?:-c|--config)(?:=|\s+)(?:"([^"]+)"|\'([^\']+)\'|(\S+))', cmdline)
    if not match:
        return ""
    return next((g for g in match.groups() if g), "")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, encoding="oem", errors="replace", timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return str(pid) in (out.stdout or "")
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except Exception:
        return False
    # Linux 上已退出但尚未被父进程回收的进程是僵尸进程（Z），视为不存活
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat.rfind(")")
        if rparen != -1:
            fields = stat[rparen + 2:].split()
            if fields and fields[0] == "Z":
                return False
    except Exception:
        pass
    return True


def _kill_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.time() + 2.0
        while time.time() < deadline and _pid_alive(pid):
            time.sleep(0.1)
        if _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _kill_process_tree(pid: int) -> None:
    """结束进程及其子进程（Windows 用 taskkill /T，POSIX 杀整个进程组）。"""
    if os.name == "nt":
        _kill_pid(pid)
        return
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        return
    except Exception:
        pgid = None
    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except Exception:
            pgid = None
    if pgid is None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
    deadline = time.time() + 2.0
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if _pid_alive(pid):
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except Exception:
                pass
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass


def _tail_text(path: Path, max_bytes: int = 65536) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            data = fh.read()
        return data.decode("utf-8", errors="replace")
    except Exception:
        return ""


_LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.(\d+))?")


def _parse_log_timestamp(line: str) -> Optional[float]:
    """解析 frpc / Go 日志行首的时间戳（本机时区），失败返回 None。"""
    match = _LOG_TS_RE.match((line or "").strip())
    if not match:
        return None
    try:
        ts = _dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
        if match.group(2):
            ts += float("0." + match.group(2)[:6])
        return ts
    except Exception:
        return None


def _atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """原子写文件：临时文件名唯一，Windows 下遇到文件占用时短暂重试。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
    last_exc: Optional[BaseException] = None
    try:
        tmp.write_text(text, encoding=encoding)
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_exc = exc
                if attempt < 5:
                    time.sleep(0.12 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 访问控制：访问密钥、会话、登录限速
# ---------------------------------------------------------------------------

class AccessKeyStore:
    """访问密钥只保存 PBKDF2-HMAC-SHA256 哈希与随机盐（data/access_key.json）。"""

    def __init__(self, data_dir: Path, initial_key: Optional[str] = None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "access_key.json"
        self.initial_file = self.data_dir / "access_key_initial.txt"
        self.lock = threading.RLock()
        self.record: Optional[Dict[str, Any]] = self._load()
        if self.record is None:
            env_key = (os.environ.get("FRP_MANAGER_ACCESS_KEY") or "").strip()
            supplied = (initial_key or "").strip()
            generated = not supplied and not env_key
            key = supplied or env_key or secrets.token_urlsafe(9)
            self._write(key)
            if generated:
                try:
                    self.initial_file.write_text(key + "\n", encoding="utf-8")
                except Exception:
                    pass
                log_line(f"已生成初始访问密钥：{key}（同时保存在 {self.initial_file}，登录后可在设置中修改）")
            else:
                log_line("已初始化访问密钥（仅保存 PBKDF2 哈希）")

    @staticmethod
    def _derive(key: str, salt_bytes: bytes, iterations: int) -> str:
        return hashlib.pbkdf2_hmac("sha256", key.encode("utf-8"), salt_bytes, int(iterations)).hex()

    def _load(self) -> Optional[Dict[str, Any]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except Exception as exc:
            log_line(f"access_key.json 读取失败，将重新生成访问密钥：{exc}")
            return None
        try:
            data = json.loads(raw)
            if data.get("algorithm") != "pbkdf2_sha256":
                return None
            salt = bytes.fromhex(str(data.get("salt") or ""))
            iterations = int(data.get("iterations") or 0)
            hash_hex = str(data.get("hash") or "")
            if not salt or iterations < 10_000 or len(hash_hex) != 64:
                return None
            return {
                "version": 1,
                "algorithm": "pbkdf2_sha256",
                "iterations": iterations,
                "salt": salt.hex(),
                "hash": hash_hex,
                "updated_at": str(data.get("updated_at") or ""),
            }
        except Exception as exc:
            log_line(f"access_key.json 内容无效，将重新生成访问密钥：{exc}")
            return None

    def _write(self, key: str, salt_bytes: Optional[bytes] = None, iterations: int = PBKDF2_ITERATIONS) -> None:
        salt = salt_bytes or secrets.token_bytes(16)
        record = {
            "version": 1,
            "algorithm": "pbkdf2_sha256",
            "iterations": int(iterations),
            "salt": salt.hex(),
            "hash": self._derive(key, salt, iterations),
            "updated_at": now_iso(),
        }
        _atomic_write_text(self.path, json.dumps(record, ensure_ascii=False, indent=2))
        self.record = record

    def verify(self, key: str) -> bool:
        with self.lock:
            rec = self.record
            if not rec or not key:
                return False
            calc = self._derive(key, bytes.fromhex(rec["salt"]), int(rec["iterations"]))
            return hmac.compare_digest(calc, rec["hash"])

    def update(self, new_key: str) -> Tuple[bool, str]:
        key = str(new_key or "").strip()
        if len(key) < ACCESS_KEY_MIN_LENGTH:
            return False, f"访问密钥至少需要 {ACCESS_KEY_MIN_LENGTH} 位"
        if len(key) > ACCESS_KEY_MAX_LENGTH:
            return False, f"访问密钥不能超过 {ACCESS_KEY_MAX_LENGTH} 位"
        if any(ch in key for ch in "\r\n\t"):
            return False, "访问密钥不能包含换行或制表符"
        with self.lock:
            self._write(key)
            try:
                if self.initial_file.exists():
                    self.initial_file.unlink()
            except Exception:
                pass
        log_line("访问密钥已更新")
        return True, "访问密钥已更新"


class SessionStore:
    """登录会话保存在内存中：面板重启后需要重新输入访问密钥。"""

    def __init__(self, ttl: int = SESSION_TTL_SECONDS):
        self.ttl = int(ttl)
        self._sessions: Dict[str, float] = {}
        self._lock = threading.RLock()

    def _prune(self, now: Optional[float] = None) -> None:
        now = now if now is not None else time.time()
        expired = [tok for tok, exp in self._sessions.items() if exp <= now]
        for tok in expired:
            self._sessions.pop(tok, None)

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._prune(now)
            # 限制会话总数，避免被刷爆内存
            if len(self._sessions) >= 64:
                oldest = sorted(self._sessions.items(), key=lambda kv: kv[1])[: len(self._sessions) - 63]
                for tok, _ in oldest:
                    self._sessions.pop(tok, None)
            self._sessions[token] = now + self.ttl
        return token

    def valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        now = time.time()
        with self._lock:
            exp = self._sessions.get(token)
            if exp is None:
                return False
            if exp <= now:
                self._sessions.pop(token, None)
                return False
            return True

    def revoke(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)

    def revoke_others(self, keep: Optional[str] = None) -> None:
        with self._lock:
            self._sessions = {tok: exp for tok, exp in self._sessions.items() if tok == keep}


class LoginLimiter:
    """同一来源连续输错访问密钥时短暂锁定，降低公网暴露时的暴力尝试风险。"""

    def __init__(self, max_failures: int = LOGIN_MAX_FAILURES, window: int = LOGIN_FAILURE_WINDOW):
        self.max_failures = int(max_failures)
        self.window = int(window)
        self._failures: Dict[str, List[float]] = {}
        self._lock = threading.RLock()

    def _prune(self, ip: str, now: float) -> List[float]:
        items = [t for t in self._failures.get(ip, []) if now - t < self.window]
        if items:
            self._failures[ip] = items
        else:
            self._failures.pop(ip, None)
        return items

    def retry_after(self, ip: str) -> int:
        now = time.time()
        with self._lock:
            items = self._prune(ip, now)
            if len(items) < self.max_failures:
                return 0
            return max(1, int(self.window - (now - items[0])))

    def fail(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            items = self._prune(ip, now)
            items.append(now)
            self._failures[ip] = items

    def success(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


# ---------------------------------------------------------------------------
# 核心管理器
# ---------------------------------------------------------------------------

class Manager:
    def __init__(self, data_dir: Path, frp_dir: Optional[str] = None, autostart_mode: bool = False, run_supervisor: bool = True, access_key: Optional[str] = None):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.config_path = self.data_dir / "config.json"
        self.projects_path = self.data_dir / "projects.json"
        self.project_pids_path = self.data_dir / "project_pids.json"
        self.config_dir = self.data_dir / "configs"
        self.log_dir = self.data_dir / "logs"
        self.project_log_dir = self.log_dir / "projects"
        self.manager_log = self.data_dir / "manager.log"
        for folder in (self.data_dir, self.config_dir, self.log_dir, self.project_log_dir):
            folder.mkdir(parents=True, exist_ok=True)
        global _LOG_FILE
        _LOG_FILE = self.manager_log

        # 访问控制：access_key.json 独立于 config.json，重置面板配置不会丢失访问密钥
        self.access_keys = AccessKeyStore(self.data_dir, initial_key=access_key)
        self.sessions = SessionStore()
        self.login_limiter = LoginLimiter()

        self.lock = threading.RLock()
        self.autostart_mode = autostart_mode
        self.suppress_auto: set = set()
        self._attempts: Dict[str, Tuple[float, int]] = {}
        self._proxy_cache: Dict[str, Tuple[float, set]] = {}
        self._popen: Dict[str, subprocess.Popen] = {}
        self._server_cache: Dict[str, Any] = {"timestamp": 0.0, "data": None}
        self._docker_cache: Dict[str, Any] = {"timestamp": 0.0, "data": None}
        self._docker_status_lock = threading.Lock()
        self._docker_start_lock = threading.Lock()
        self._docker_starting = False
        self._process_cache: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
        self._stop_event = threading.Event()
        self.started_at = time.time()
        self._project_popen: Dict[str, subprocess.Popen] = {}
        self._project_attempts: Dict[str, Tuple[float, int]] = {}
        self.suppress_project_auto: set = set()

        self._cfg = self._load_config(frp_dir_override=frp_dir)
        self.settings: Dict[str, Any] = self._cfg["settings"]
        self.tunnels: List[Dict[str, Any]] = self._cfg["tunnels"]
        self.projects: List[Dict[str, Any]] = self._load_projects()
        self._project_pids: Dict[str, Dict[str, Any]] = self._load_project_pids()

        self._supervisor: Optional[threading.Thread] = None
        if run_supervisor:
            self._supervisor = threading.Thread(target=self._supervisor_loop, name="frp-supervisor", daemon=True)
            self._supervisor.start()

    # ---------------------- 配置持久化 ----------------------

    def _load_config(self, frp_dir_override: Optional[str] = None) -> Dict[str, Any]:
        cfg: Dict[str, Any] = {}
        existed = self.config_path.exists()
        loaded_ok = False
        if existed:
            try:
                cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                loaded_ok = isinstance(cfg, dict)
                if not loaded_ok:
                    cfg = {}
            except Exception as exc:
                backup = self.config_path.with_suffix(f".broken-{int(time.time())}.json")
                try:
                    shutil.copy2(self.config_path, backup)
                except Exception:
                    pass
                log_line(f"config.json 读取失败，已备份为 {backup}: {exc}")
                cfg = {}

        settings = default_settings()
        settings.update(cfg.get("settings") or {})
        if frp_dir_override:
            settings["frp_dir"] = frp_dir_override
        tunnels = [normalize_tunnel(t) for t in (cfg.get("tunnels") or [])]

        need_write = False
        if not existed or not loaded_ok:
            # 首次启动或配置损坏：从既有 frpc*.toml 导入隧道与认证配置
            imported_settings, imported_tunnels = self._import_legacy(settings)
            settings = imported_settings
            tunnels = imported_tunnels
            log_line(f"首次启动：从 {settings.get('frp_dir')} 导入 {len(tunnels)} 条隧道")
            need_write = True

        cfg = {"version": 1, "settings": settings, "tunnels": tunnels}
        self._cfg = cfg
        # 已存在的有效配置不在启动时重写，避免两个启动请求同时写 config.json 时在 Windows 上互相占用
        if need_write:
            self._write_config_file(cfg)
        return cfg

    def _import_legacy(self, settings: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        frp_dir = Path(settings.get("frp_dir") or "")
        tunnels: List[Dict[str, Any]] = []
        if not frp_dir.exists() or not frp_dir.is_dir():
            return settings, tunnels
        seen_names: set = set()
        candidates = sorted([p for p in frp_dir.glob("*.toml") if p.is_file()])
        for toml_path in candidates:
            if toml_path.name.lower().startswith("frps"):
                continue
            try:
                data = toml_loads(toml_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            proxies = data.get("proxies")
            if not isinstance(proxies, list) or not proxies:
                continue
            auth = data.get("auth") if isinstance(data.get("auth"), dict) else {}
            transport = data.get("transport") if isinstance(data.get("transport"), dict) else {}
            tls = transport.get("tls") if isinstance(transport.get("tls"), dict) else {}
            if data.get("serverAddr"):
                settings["server_addr"] = str(data.get("serverAddr"))
            if data.get("serverPort"):
                settings["server_port"] = as_int(data.get("serverPort"), settings["server_port"]) or settings["server_port"]
                settings["public_host"] = settings["server_addr"]
            if auth.get("token"):
                settings["auth_token"] = str(auth.get("token"))
                settings["auth_method"] = str(auth.get("method") or "token")
            if tls.get("enable") is not None:
                settings["tls_enable"] = as_bool(tls.get("enable"), True)
            for proxy in proxies:
                if not isinstance(proxy, dict):
                    continue
                name = str(proxy.get("name") or "").strip()
                if not name or name in seen_names:
                    continue
                seen_names.add(name)
                ptype = str(proxy.get("type") or "tcp").lower()
                if ptype not in TUNNEL_TYPES:
                    continue
                tunnel = normalize_tunnel({
                    "id": name if NAME_RE.match(name) else uuid.uuid4().hex[:10],
                    "name": name,
                    "type": ptype,
                    "local_ip": proxy.get("localIP") or "127.0.0.1",
                    "local_port": proxy.get("localPort"),
                    "remote_port": proxy.get("remotePort") if ptype in ("tcp", "udp") else None,
                    "custom_domains": proxy.get("customDomains") or [],
                    "host_header_rewrite": proxy.get("hostHeaderRewrite") or "",
                    "locations": proxy.get("locations") or [],
                    "auto_start": True,
                    "note": f"由 {toml_path.name} 导入",
                })
                tunnels.append(tunnel)
        return settings, tunnels

    def _write_config_file(self, cfg: Dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(self.config_path, json.dumps(cfg, ensure_ascii=False, indent=2))

    def save(self) -> None:
        with self.lock:
            self._cfg = {"version": 1, "settings": self.settings, "tunnels": self.tunnels}
            self._write_config_file(self._cfg)

    # ---------------------- 配置生成 ----------------------

    def tunnel_config_path(self, tunnel: Dict[str, Any]) -> Path:
        return self.config_dir / f"{tunnel['id']}.toml"

    def tunnel_log_path(self, tunnel: Dict[str, Any]) -> Path:
        return self.log_dir / f"{tunnel['id']}.log"

    def render_frpc_config(self, tunnel: Dict[str, Any]) -> str:
        s = self.settings
        lines: List[str] = [
            f"# 由 {APP_NAME} 自动生成，请勿手动修改；修改隧道配置请使用管理面板",
            f"serverAddr = {toml_quote(str(s.get('server_addr') or ''))}",
            f"serverPort = {as_int(s.get('server_port'), DEFAULT_SERVER_PORT)}",
            "",
        ]
        if s.get("auth_token"):
            lines.append(f"auth.method = {toml_quote(str(s.get('auth_method') or 'token'))}")
            lines.append(f"auth.token = {toml_quote(str(s.get('auth_token')))}")
            lines.append("")
        lines.append(f"transport.tls.enable = {'true' if as_bool(s.get('tls_enable'), True) else 'false'}")
        lines.append("")
        log_path = self.tunnel_log_path(tunnel).as_posix()
        lines.append(f"log.to = {toml_quote(log_path)}")
        lines.append(f"log.level = {toml_quote(str(s.get('log_level') or 'info'))}")
        lines.append(f"log.maxDays = {as_int(s.get('log_max_days'), 3)}")
        lines.append("")
        lines.append("[[proxies]]")
        lines.append(f"name = {toml_quote(tunnel['name'])}")
        lines.append(f"type = {toml_quote(tunnel['type'])}")
        lines.append(f"localIP = {toml_quote(str(tunnel.get('local_ip') or '127.0.0.1'))}")
        lines.append(f"localPort = {as_int(tunnel.get('local_port'), 0)}")
        if tunnel["type"] in ("tcp", "udp"):
            lines.append(f"remotePort = {as_int(tunnel.get('remote_port'), 0)}")
        elif tunnel["type"] == "http":
            lines.append("customDomains = [" + ", ".join(toml_quote(d) for d in tunnel.get("custom_domains") or []) + "]")
            if tunnel.get("host_header_rewrite"):
                lines.append(f"hostHeaderRewrite = {toml_quote(tunnel['host_header_rewrite'])}")
            if tunnel.get("locations"):
                lines.append("locations = [" + ", ".join(toml_quote(x) for x in tunnel["locations"]) + "]")
        lines.append("")
        return "\n".join(lines)

    def write_tunnel_config(self, tunnel: Dict[str, Any]) -> Path:
        path = self.tunnel_config_path(tunnel)
        path.parent.mkdir(parents=True, exist_ok=True)
        content = self.render_frpc_config(tunnel)
        _atomic_write_text(path, content)
        return path

    def frpc_exe(self) -> Path:
        raw = Path(str(self.settings.get("frpc_bin") or "frpc.exe"))
        if raw.is_absolute():
            return raw
        frp_dir = Path(str(self.settings.get("frp_dir") or ""))
        candidate = frp_dir / raw
        if candidate.exists():
            return candidate
        fallback = shutil.which(str(raw))
        if fallback:
            return Path(fallback)
        return candidate

    # ---------------------- 进程发现 ----------------------

    def _ps_windows(self, image_name: str) -> List[Dict[str, Any]]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        image = image_name.replace("'", "''")
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            f"Get-CimInstance Win32_Process -Filter \"Name='{image}'\" | "
            "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
        )
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                creationflags=creationflags,
            ).stdout.strip()
            if out:
                parsed = json.loads(out)
                if isinstance(parsed, dict):
                    parsed = [parsed]
                result = []
                for item in parsed:
                    pid = as_int(item.get("ProcessId"))
                    cmd = item.get("CommandLine") or ""
                    if pid and cmd:
                        result.append({"pid": pid, "cmdline": cmd})
                return result
        except Exception as exc:
            log_line(f"PowerShell 进程扫描失败: {exc}")

        # 兜底：wmic（老系统）
        try:
            out = subprocess.run(
                ["wmic", "process", "where", f"name='{image_name}'", "get", "ProcessId,CommandLine", "/format:csv"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                creationflags=creationflags,
            ).stdout
            result = []
            for line in out.splitlines():
                line = line.strip()
                if not line or line.startswith("Node,"):
                    continue
                if "," not in line:
                    continue
                cmd, _, pid_raw = line.rpartition(",")
                pid = as_int(pid_raw)
                cmd = cmd.split(",", 1)[1] if "," in cmd else cmd
                if pid and cmd:
                    result.append({"pid": pid, "cmdline": cmd})
            return result
        except Exception as exc:
            log_line(f"wmic 进程扫描失败: {exc}")
            return []

    def _ps_posix(self, binary_basename: str) -> List[Dict[str, Any]]:
        try:
            out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=6).stdout
        except Exception:
            return []
        result: List[Dict[str, Any]] = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            pid = as_int(parts[0])
            cmd = parts[1]
            exe_token = cmd.split()[0] if cmd.split() else ""
            if not pid or os.path.basename(exe_token) != binary_basename:
                continue
            result.append({"pid": pid, "cmdline": cmd})
        return result

    def list_frpc_processes(self, fresh: bool = False) -> List[Dict[str, Any]]:
        now = time.time()
        with self.lock:
            cached_at, cached = self._process_cache
            if not fresh and now - cached_at < 0.6:
                return list(cached)
        exe_name = os.path.basename(str(self.settings.get("frpc_bin") or "frpc.exe"))
        if os.name == "nt":
            procs = self._ps_windows(exe_name)
        else:
            # POSIX 下 frpc_bin 可能写的是 frpc.exe，实际可执行文件是 frpc
            names = {exe_name}
            if exe_name.lower().endswith(".exe"):
                names.add(exe_name[:-4])
            procs = []
            for name in names:
                for item in self._ps_posix(name):
                    if item not in procs:
                        procs.append(item)
        with self.lock:
            self._process_cache = (time.time(), procs)
        return list(procs)

    def _proxy_names_in_config(self, config_path: str) -> set:
        if not config_path:
            return set()
        try:
            stat = os.stat(config_path)
        except Exception:
            return set()
        cache_key = normalize_path(config_path)
        with self.lock:
            cached = self._proxy_cache.get(cache_key)
            if cached and cached[0] == stat.st_mtime:
                return set(cached[1])
        try:
            data = toml_loads(Path(config_path).read_text(encoding="utf-8", errors="replace"))
            names = {str(p.get("name")) for p in (data.get("proxies") or []) if isinstance(p, dict) and p.get("name")}
        except Exception:
            names = set()
        with self.lock:
            self._proxy_cache[cache_key] = (stat.st_mtime, names)
        return set(names)

    def processes_for_tunnel(self, tunnel: Dict[str, Any], procs: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        if procs is None:
            procs = self.list_frpc_processes()
        our_config_path = str(self.tunnel_config_path(tunnel))
        found: List[Dict[str, Any]] = []
        for proc in procs:
            cfg_arg = _extract_config_arg(proc.get("cmdline", ""))
            cfg_abs = ""
            if cfg_arg:
                cfg_abs = cfg_arg if os.path.isabs(cfg_arg) else os.path.join(str(self.settings.get("frp_dir") or ""), cfg_arg)
            if cfg_abs and same_path(cfg_abs, our_config_path):
                found.append(proc)
                continue
            if cfg_abs and tunnel["name"] in self._proxy_names_in_config(cfg_abs):
                found.append(proc)
        return found

    # ---------------------- 启停操作 ----------------------

    def _find_tunnel(self, tunnel_id: str) -> Optional[Dict[str, Any]]:
        for t in self.tunnels:
            if t.get("id") == tunnel_id or t.get("name") == tunnel_id:
                return t
        return None

    def start_tunnel(self, tunnel_id: str) -> Dict[str, Any]:
        tunnel = self._find_tunnel(tunnel_id)
        if not tunnel:
            return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
        with self.lock:
            self.suppress_auto.discard(tunnel["id"])
        procs = self.processes_for_tunnel(tunnel, self.list_frpc_processes(fresh=True))
        if procs:
            self._reset_attempt(tunnel["id"])
            return {"ok": True, "message": f"「{tunnel['name']}」已在运行（PID {procs[0]['pid']}）", "pid": procs[0]["pid"], "already_running": True}

        exe = self.frpc_exe()
        if not exe.exists():
            self._bump_attempt(tunnel["id"])
            return {"ok": False, "error": f"找不到 frpc 可执行文件：{exe}。请在「设置」中检查 frp 目录与 frpc 程序名。"}
        try:
            config_path = self.write_tunnel_config(tunnel)
        except Exception as exc:
            self._bump_attempt(tunnel["id"])
            return {"ok": False, "error": f"写入 frpc 配置失败：{exc}"}

        log_path = self.tunnel_log_path(tunnel)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        frp_dir = Path(str(self.settings.get("frp_dir") or exe.parent))
        popen_kwargs: Dict[str, Any] = {"cwd": str(frp_dir if frp_dir.exists() else exe.parent), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen([str(exe), "-c", str(config_path)], **popen_kwargs)
        except Exception as exc:
            self._bump_attempt(tunnel["id"])
            return {"ok": False, "error": f"启动 frpc 失败：{exc}"}
        with self.lock:
            self._popen[tunnel["id"]] = proc

        # 等一小会儿，确认不是立刻退出（配置错误时通常会马上退出）
        deadline = time.time() + 0.9
        while time.time() < deadline:
            code = proc.poll()
            if code is not None:
                break
            time.sleep(0.08)
        code = proc.poll()
        if code is not None:
            tail = _tail_text(log_path, 8192)
            detail = " | ".join([ln.strip() for ln in tail.splitlines()[-4:] if ln.strip()])
            self._bump_attempt(tunnel["id"])
            log_line(f"frpc {tunnel['name']} 启动后立即退出 code={code}: {detail}")
            return {"ok": False, "error": f"frpc 启动后立即退出（退出码 {code}）" + (f"：{detail}" if detail else "")}

        self._reset_attempt(tunnel["id"])
        self.list_frpc_processes(fresh=True)
        log_line(f"启动隧道 {tunnel['name']} pid={proc.pid}")
        return {"ok": True, "message": f"「{tunnel['name']}」已启动（PID {proc.pid}）", "pid": proc.pid}

    def stop_tunnel(self, tunnel_id: str, manual: bool = True, quiet: bool = False) -> Dict[str, Any]:
        tunnel = self._find_tunnel(tunnel_id)
        if not tunnel:
            return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
        if manual:
            with self.lock:
                self.suppress_auto.add(tunnel["id"])
        procs = self.processes_for_tunnel(tunnel, self.list_frpc_processes(fresh=True))
        if not procs:
            return {"ok": True, "message": f"「{tunnel['name']}」当前未运行", "pids": []}
        pids = [p["pid"] for p in procs]
        for pid in pids:
            try:
                _kill_pid(pid)
            except Exception as exc:
                log_line(f"停止 PID {pid} 失败: {exc}")
        deadline = time.time() + 3.0
        while time.time() < deadline:
            remaining = [p for p in self.processes_for_tunnel(tunnel, self.list_frpc_processes(fresh=True))]
            if not remaining:
                break
            time.sleep(0.15)
        remaining = self.processes_for_tunnel(tunnel, self.list_frpc_processes(fresh=True))
        if remaining:
            return {"ok": False, "error": f"停止「{tunnel['name']}」失败，进程仍在运行（PID {', '.join(str(p['pid']) for p in remaining)}）"}
        with self.lock:
            self._popen.pop(tunnel["id"], None)
        if not quiet:
            log_line(f"停止隧道 {tunnel['name']} pids={pids}")
        return {"ok": True, "message": f"「{tunnel['name']}」已停止", "pids": pids}

    def restart_tunnel(self, tunnel_id: str) -> Dict[str, Any]:
        tunnel = self._find_tunnel(tunnel_id)
        if not tunnel:
            return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
        if self.processes_for_tunnel(tunnel, self.list_frpc_processes(fresh=True)):
            stop_res = self.stop_tunnel(tunnel_id, manual=False, quiet=True)
            if not stop_res.get("ok"):
                return stop_res
        start_res = self.start_tunnel(tunnel_id)
        if start_res.get("ok"):
            start_res["message"] = f"「{tunnel['name']}」已重启" + (f"（PID {start_res['pid']}）" if start_res.get("pid") else "")
        return start_res

    # ---------------------- CRUD ----------------------

    def create_tunnel(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            tunnel = normalize_tunnel(payload)
            tunnel["id"] = uuid.uuid4().hex[:10]
            errors = validate_tunnel(tunnel, self.tunnels, self.settings)
            if errors:
                return {"ok": False, "error": "；".join(errors), "errors": errors}
            self.tunnels.append(tunnel)
            self.write_tunnel_config(tunnel)
            self.save()
        log_line(f"新增隧道 {tunnel['name']} ({tunnel['type']})")
        result: Dict[str, Any] = {"ok": True, "message": f"已新增隧道「{tunnel['name']}」", "tunnel": tunnel}
        if as_bool(payload.get("start_now"), False):
            result["start"] = self.start_tunnel(tunnel["id"])
        return result

    def update_tunnel(self, tunnel_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            existing = self._find_tunnel(tunnel_id)
            if not existing:
                return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
            updated = normalize_tunnel(payload, existing)
            updated["id"] = existing["id"]
            updated["created_at"] = existing.get("created_at") or now_iso()
            errors = validate_tunnel(updated, self.tunnels, self.settings)
            if errors:
                return {"ok": False, "error": "；".join(errors), "errors": errors}
            running_before = self.processes_for_tunnel(existing, self.list_frpc_processes(fresh=True))
            idx = self.tunnels.index(existing)
            self.tunnels[idx] = updated
            self.write_tunnel_config(updated)
            self.save()
        log_line(f"更新隧道 {updated['name']}")
        result: Dict[str, Any] = {"ok": True, "message": f"已保存「{updated['name']}」", "tunnel": updated, "restart_required": bool(running_before)}
        if running_before and as_bool(payload.get("restart"), False):
            res = self.restart_tunnel(updated["id"])
            if not res.get("ok"):
                result["ok"] = False
                result["error"] = f"配置已保存，但重启失败：{res.get('error')}"
            else:
                result["message"] = f"已保存并重启「{updated['name']}」"
                result["restart"] = res
        return result

    def delete_tunnel(self, tunnel_id: str) -> Dict[str, Any]:
        tunnel = self._find_tunnel(tunnel_id)
        if not tunnel:
            return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
        stop_res = self.stop_tunnel(tunnel["id"], manual=True, quiet=True)
        if not stop_res.get("ok"):
            return {"ok": False, "error": f"删除前停止进程失败：{stop_res.get('error')}"}
        with self.lock:
            self.tunnels = [t for t in self.tunnels if t.get("id") != tunnel["id"]]
            self.suppress_auto.discard(tunnel["id"])
            try:
                self.tunnel_config_path(tunnel).unlink(missing_ok=True)  # type: ignore[arg-type]
            except TypeError:
                try:
                    self.tunnel_config_path(tunnel).unlink()
                except FileNotFoundError:
                    pass
            self.save()
        log_line(f"删除隧道 {tunnel['name']}")
        return {"ok": True, "message": f"已删除隧道「{tunnel['name']}」"}

    def set_autostart(self, tunnel_id: str, enabled: bool) -> Dict[str, Any]:
        with self.lock:
            tunnel = self._find_tunnel(tunnel_id)
            if not tunnel:
                return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
            tunnel["auto_start"] = bool(enabled)
            tunnel["updated_at"] = now_iso()
            if enabled:
                self.suppress_auto.discard(tunnel["id"])
            self.save()
        return {"ok": True, "message": f"「{tunnel['name']}」开机自启动已{'开启' if enabled else '关闭'}", "tunnel": tunnel}

    def bulk_action(self, action: str) -> Dict[str, Any]:
        results = []
        for tunnel in list(self.tunnels):
            if action == "start":
                res = self.start_tunnel(tunnel["id"])
            elif action == "stop":
                res = self.stop_tunnel(tunnel["id"])
            elif action == "restart":
                res = self.restart_tunnel(tunnel["id"])
            else:
                return {"ok": False, "error": "不支持的操作"}
            results.append({"id": tunnel["id"], "name": tunnel["name"], "ok": bool(res.get("ok")), "message": res.get("message") or res.get("error")})
        failed = [r for r in results if not r["ok"]]
        label = {"start": "启动", "stop": "停止", "restart": "重启"}[action]
        return {
            "ok": not failed,
            "message": f"已{label} {len(results) - len(failed)}/{len(results)} 条隧道" + (f"，{len(failed)} 条失败" if failed else ""),
            "results": results,
        }

    # ---------------------- 设置 ----------------------

    def public_settings(self) -> Dict[str, Any]:
        s = dict(self.settings)
        token = s.pop("auth_token", "")
        enc = s.pop("ssh_password_enc", "")
        s["auth_token_set"] = bool(token)
        s["auth_token_hint"] = (token[:4] + "…" + token[-4:]) if len(token) >= 12 else ("已配置" if token else "")
        s["ssh_password_set"] = bool(enc)
        s["ssh_password_decryptable"] = bool(unprotect_secret(enc)) if enc else False
        s["panel_port"] = as_int(s.get("panel_port"), DEFAULT_PANEL_PORT)
        s["server_addr"] = str(s.get("server_addr") or "")
        s["public_host"] = str(s.get("public_host") or "")
        try:
            s["frpc_exe"] = str(self.frpc_exe())
        except Exception:
            s["frpc_exe"] = ""
        return s

    def update_settings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "设置内容格式错误"}
        errors: List[str] = []
        with self.lock:
            new_settings = dict(self.settings)
            for key in SETTINGS_EDITABLE:
                if key not in payload:
                    continue
                val = payload[key]
                if key in ("server_port", "vhost_http_port", "vhost_https_port", "ssh_port", "panel_port", "log_max_days", "server_cache_seconds"):
                    number = as_int(val)
                    max_val = 65535 if key.endswith("_port") else 999999
                    if number is None or number < 0 or number > max_val:
                        errors.append(f"{key} 不是有效数字")
                        continue
                    if key.endswith("_port") and key != "vhost_https_port" and number == 0:
                        errors.append(f"{key} 必须大于 0")
                        continue
                    if key == "panel_port" and not (1024 <= number <= 65535):
                        errors.append("面板端口必须在 1024–65535 之间")
                        continue
                    new_settings[key] = number
                elif key in ("tls_enable",):
                    new_settings[key] = as_bool(val)
                elif key in ("server_addr", "public_host", "frp_dir", "frpc_bin", "ssh_host", "ssh_user", "ssh_key", "frps_service", "frps_config", "log_level", "auth_method"):
                    new_settings[key] = str(val or "").strip()
                else:
                    new_settings[key] = val
            if not new_settings.get("frp_dir"):
                errors.append("frp 目录不能为空")

            # 认证 token：留空保持不变
            if "auth_token" in payload and str(payload.get("auth_token") or "").strip():
                new_settings["auth_token"] = str(payload["auth_token"]).strip()
            if as_bool(payload.get("clear_auth_token"), False):
                new_settings["auth_token"] = ""

            # SSH 密码：留空保持不变
            if "ssh_password" in payload and str(payload.get("ssh_password") or ""):
                new_settings["ssh_password_enc"] = protect_secret(str(payload["ssh_password"]))
            if as_bool(payload.get("clear_ssh_password"), False):
                new_settings["ssh_password_enc"] = ""

            if errors:
                return {"ok": False, "error": "；".join(errors), "errors": errors}

            secret_changed = (
                new_settings.get("auth_token") != self.settings.get("auth_token")
                or new_settings.get("server_addr") != self.settings.get("server_addr")
                or new_settings.get("server_port") != self.settings.get("server_port")
                or new_settings.get("tls_enable") != self.settings.get("tls_enable")
                or new_settings.get("auth_method") != self.settings.get("auth_method")
                or new_settings.get("log_level") != self.settings.get("log_level")
                or new_settings.get("log_max_days") != self.settings.get("log_max_days")
            )
            self.settings = new_settings
            # 重新生成所有隧道配置，保证编辑器看到的内容与实际一致
            for tunnel in self.tunnels:
                try:
                    self.write_tunnel_config(tunnel)
                except Exception as exc:
                    log_line(f"重写 {tunnel['name']} 配置失败: {exc}")
            self.save()
            self._server_cache = {"timestamp": 0.0, "data": None}
        log_line("更新全局设置")
        return {
            "ok": True,
            "message": "设置已保存" + ("；正在运行的隧道需要重启后才会应用新设置" if secret_changed else ""),
            "restart_required": bool(secret_changed),
        }

    # ---------------------- 本机 Docker 前置条件 ----------------------

    @staticmethod
    def _docker_payload(**overrides: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "available": False,
            "ready": False,
            "starting": False,
            "version": "",
            "reason": "not_installed",
            "message": "未找到 Docker CLI（docker.exe）",
            "cli_path": "",
            "desktop_path": "",
            "can_start": False,
            "checked_at": now_iso(),
        }
        payload.update(overrides)
        payload["can_start"] = bool(
            payload.get("available")
            and payload.get("desktop_path")
            and not payload.get("ready")
            and not payload.get("starting")
        )
        return payload

    def _decorate_docker_status(self, info: Optional[Dict[str, Any]], cached: bool = False) -> Dict[str, Any]:
        out = self._docker_payload()
        if isinstance(info, dict):
            out.update(info)
        with self.lock:
            starting = bool(self._docker_starting)
        out["starting"] = starting or bool(out.get("starting"))
        out["cached"] = bool(cached)
        out["can_start"] = bool(
            out.get("available")
            and out.get("desktop_path")
            and not out.get("ready")
            and not out.get("starting")
        )
        return out

    def _find_docker_cli(self) -> str:
        candidates: List[str] = []
        env_path = str(os.environ.get("FRP_MANAGER_DOCKER_CLI") or "").strip().strip('"')
        if env_path:
            candidates.append(env_path)
        which = shutil.which("docker")
        if which:
            candidates.append(which)
        if os.name == "nt":
            program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
            local_app = os.environ.get("LOCALAPPDATA") or ""
            candidates.extend([
                r"D:\Docker\resources\bin\docker.exe",
                os.path.join(program_files, "Docker", "Docker", "resources", "bin", "docker.exe"),
            ])
            if local_app:
                candidates.append(os.path.join(local_app, "Docker", "resources", "bin", "docker.exe"))
        for raw in candidates:
            raw = str(raw or "").strip().strip('"')
            if not raw:
                continue
            try:
                path = Path(raw).expanduser()
                if path.is_file():
                    return str(path)
            except (OSError, ValueError):
                pass
            resolved = shutil.which(raw)
            if resolved:
                return resolved
        return ""

    def _find_docker_desktop(self, cli_path: str = "") -> str:
        candidates: List[str] = []
        env_path = str(os.environ.get("FRP_MANAGER_DOCKER_DESKTOP") or "").strip().strip('"')
        if env_path:
            candidates.append(env_path)
        if os.name == "nt":
            program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
            local_app = os.environ.get("LOCALAPPDATA") or ""
            candidates.append(r"D:\Docker\Docker Desktop.exe")
            candidates.append(os.path.join(program_files, "Docker", "Docker", "Docker Desktop.exe"))
            if local_app:
                candidates.append(os.path.join(local_app, "Docker", "Docker Desktop.exe"))
            if cli_path:
                try:
                    parents = list(Path(cli_path).resolve().parents)
                    # 标准安装：...\Docker\resources\bin\docker.exe -> ...\Docker\Docker Desktop.exe
                    for idx in (2, 1, 0):
                        if idx < len(parents):
                            candidates.append(str(parents[idx] / "Docker Desktop.exe"))
                except (OSError, ValueError):
                    pass
        for raw in candidates:
            raw = str(raw or "").strip().strip('"')
            if not raw:
                continue
            try:
                path = Path(raw).expanduser()
                if path.is_file():
                    return str(path)
            except (OSError, ValueError):
                pass
        return ""

    def _probe_docker(self) -> Dict[str, Any]:
        cli = self._find_docker_cli()
        desktop = self._find_docker_desktop(cli)
        if not cli:
            return self._docker_payload(desktop_path=desktop)
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": DOCKER_PROBE_TIMEOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run([cli, "info", "--format", "{{.ServerVersion}}"], **kwargs)
        except subprocess.TimeoutExpired:
            return self._docker_payload(
                available=True, cli_path=cli, desktop_path=desktop,
                reason="timeout", message="Docker 状态检查超时，Docker Desktop 可能仍在启动",
            )
        except Exception as exc:
            return self._docker_payload(
                available=True, cli_path=cli, desktop_path=desktop,
                reason="error", message=f"Docker 查询失败：{exc}",
            )
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        version_lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
        version = version_lines[0] if version_lines else ""
        if proc.returncode == 0:
            return self._docker_payload(
                available=True, ready=True, version=version,
                cli_path=cli, desktop_path=desktop, reason="ok",
                message=("Docker 引擎已就绪" + (f"（{version}）" if version else "")),
            )
        detail = (stderr or stdout).strip()
        lines = [ln.strip() for ln in detail.splitlines() if ln.strip()]
        last_line = lines[-1] if lines else ""
        lowered = detail.lower()
        if any(needle in lowered for needle in (
            "cannot connect", "failed to connect", "is the docker daemon running",
            "daemon is not running", "dockerdesktoplunixengine", "open //./pipe",
        )):
            reason = "daemon_down"
            message = "Docker Desktop 未运行（Docker 引擎未就绪）"
        else:
            reason = "error"
            message = ("Docker 引擎不可用：" + last_line[:180]) if last_line else f"Docker info 返回退出码 {proc.returncode}"
        return self._docker_payload(
            available=True, version=version, cli_path=cli, desktop_path=desktop,
            reason=reason, message=message,
        )

    def docker_status(self, force: bool = False) -> Dict[str, Any]:
        now = time.time()
        with self.lock:
            cached = dict(self._docker_cache)
            data = cached.get("data")
            if not force and isinstance(data, dict) and (now - float(cached.get("timestamp") or 0)) < DOCKER_STATUS_CACHE_SECONDS:
                return self._decorate_docker_status(data, cached=True)
        with self._docker_status_lock:
            now = time.time()
            with self.lock:
                cached = dict(self._docker_cache)
                data = cached.get("data")
                if not force and isinstance(data, dict) and (now - float(cached.get("timestamp") or 0)) < DOCKER_STATUS_CACHE_SECONDS:
                    return self._decorate_docker_status(data, cached=True)
            probed = self._probe_docker()
            if not isinstance(probed, dict):
                probed = self._docker_payload(reason="error", message="Docker 状态返回值无效")
            probed = dict(probed)
            probed["checked_at"] = probed.get("checked_at") or now_iso()
            with self.lock:
                self._docker_cache = {"timestamp": time.time(), "data": dict(probed)}
            return self._decorate_docker_status(probed, cached=False)

    def _launch_docker_desktop(self, path: str) -> None:
        kwargs: Dict[str, Any] = {
            "cwd": str(Path(path).resolve().parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([path], **kwargs)

    def ensure_docker(self, timeout: Optional[float] = None, poll_interval: Optional[float] = None) -> Dict[str, Any]:
        timeout_seconds = DOCKER_START_TIMEOUT if timeout is None else float(timeout)
        poll_seconds = DOCKER_POLL_INTERVAL if poll_interval is None else float(poll_interval)
        timeout_seconds = max(0.1, timeout_seconds)
        poll_seconds = max(0.01, poll_seconds)
        with self._docker_start_lock:
            status = self.docker_status(force=True)
            if status.get("ready"):
                return {
                    "ok": True,
                    "already_running": True,
                    "message": str(status.get("message") or "Docker 已就绪"),
                    "docker": status,
                }
            if not status.get("available"):
                return {"ok": False, "error": "未找到 Docker CLI，无法启动 Docker Desktop", "docker": status}
            if os.name != "nt":
                return {"ok": False, "error": "当前系统不支持由面板自动启动 Docker Desktop", "docker": status}
            desktop = str(status.get("desktop_path") or "")
            if not desktop or not Path(desktop).is_file():
                return {
                    "ok": False,
                    "error": "Docker 未运行且未找到 Docker Desktop，可设置 FRP_MANAGER_DOCKER_DESKTOP 指定路径",
                    "docker": status,
                }
            with self.lock:
                self._docker_starting = True
            raw: Dict[str, Any] = {}
            try:
                try:
                    log_line("Docker 未运行，正在启动 Docker Desktop")
                    self._launch_docker_desktop(desktop)
                except Exception as exc:
                    message = f"启动 Docker Desktop 失败：{exc}"
                    log_line(message)
                    raw = {"ok": False, "error": message, "docker": status}
                    return raw
                deadline = time.time() + timeout_seconds
                last_status = status
                while time.time() < deadline:
                    if self._stop_event.is_set():
                        break
                    remaining = max(0.0, deadline - time.time())
                    if self._stop_event.wait(min(poll_seconds, remaining)):
                        break
                    last_status = self.docker_status(force=True)
                    if last_status.get("ready"):
                        log_line(f"Docker Desktop 已启动，{last_status.get('message') or 'Docker 就绪'}")
                        raw = {
                            "ok": True,
                            "started": True,
                            "message": "Docker Desktop 已启动并可用",
                            "docker": last_status,
                        }
                        return raw
                if self._stop_event.is_set():
                    message = "面板正在退出，已中止等待 Docker 就绪"
                else:
                    message = f"等待 Docker 就绪超时（{int(timeout_seconds + 0.5)} 秒）"
                    if last_status.get("message"):
                        message += f"：{last_status['message']}"
                log_line(message)
                raw = {"ok": False, "error": message, "docker": last_status}
                return raw
            finally:
                with self.lock:
                    self._docker_starting = False
                if raw and isinstance(raw.get("docker"), dict):
                    raw["docker"] = self._decorate_docker_status(raw["docker"], cached=False)

    # ---------------------- 本机项目管理 ----------------------

    def project_log_path(self, project: Dict[str, Any]) -> Path:
        return self.project_log_dir / f"{project['id']}.log"

    def _load_projects(self) -> List[Dict[str, Any]]:
        path = self.projects_path
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            log_line(f"projects.json 读取失败，已忽略：{exc}")
            return []
        raw = data.get("projects") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return []
        out: List[Dict[str, Any]] = []
        seen: set = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            proj = normalize_project(item)
            if proj["id"] in seen:
                proj["id"] = uuid.uuid4().hex[:10]
            seen.add(proj["id"])
            out.append(proj)
        return out

    def _save_projects(self) -> None:
        with self.lock:
            payload = {"version": 1, "projects": self.projects}
            _atomic_write_text(self.projects_path, json.dumps(payload, ensure_ascii=False, indent=2))

    def _load_project_pids(self) -> Dict[str, Dict[str, Any]]:
        path = self.project_pids_path
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        raw = data.get("pids") if isinstance(data, dict) and isinstance(data.get("pids"), dict) else data
        if not isinstance(raw, dict):
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        for key, val in raw.items():
            if isinstance(val, dict):
                pid = as_int(val.get("pid"), 0) or 0
                if pid > 0:
                    out[str(key)] = {"pid": pid, "started_at": str(val.get("started_at") or "")}
            else:
                pid = as_int(val, 0) or 0
                if pid > 0:
                    out[str(key)] = {"pid": pid, "started_at": ""}
        return out

    def _save_project_pids(self) -> None:
        with self.lock:
            payload = {"pids": {k: dict(v) for k, v in self._project_pids.items()}}
            _atomic_write_text(self.project_pids_path, json.dumps(payload, ensure_ascii=False, indent=2))

    def _find_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        for proj in self.projects:
            if proj.get("id") == project_id:
                return proj
        return None

    def _project_pid_info(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            info = self._project_pids.get(project_id)
            if not info:
                return None
        pid = as_int(info.get("pid"), 0) or 0
        if pid > 0 and _pid_alive(pid):
            return {"pid": pid, "started_at": info.get("started_at") or ""}
        with self.lock:
            self._project_pids.pop(project_id, None)
        try:
            self._save_project_pids()
        except Exception:
            pass
        return None

    def project_status(self, project: Dict[str, Any], docker_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        pid_info = self._project_pid_info(project["id"])
        port = project.get("port")
        valid_port = isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
        if valid_port:
            port_res = self.probe_tcp("127.0.0.1", port, timeout=0.5)
        else:
            port_res = {"ok": False, "detail": "未配置端口", "ms": None}
        requires_docker = bool(project.get("requires_docker"))
        if requires_docker and not isinstance(docker_info, dict):
            docker_info = self.docker_status()
        docker_ready = bool((docker_info or {}).get("ready"))
        managed = pid_info is not None
        port_ok = bool(port_res.get("ok"))
        external = (not managed) and port_ok
        if managed:
            state = "running" if (not valid_port or port_ok) else "starting"
            state_label = "运行中" if state == "running" else "启动中"
        elif external:
            state = "external"
            state_label = "外部占用"
        elif requires_docker and not docker_ready:
            state = "waiting"
            state_label = "等待 Docker" if (docker_info or {}).get("available") else "Docker 不可用"
        else:
            state = "stopped"
            state_label = "已停止"
        with self.lock:
            related = [
                {"id": t["id"], "name": t.get("name"), "type": t.get("type")}
                for t in self.tunnels
                if valid_port
                and as_int(t.get("local_port")) == port
                and str(t.get("local_ip") or "127.0.0.1") in ("127.0.0.1", "localhost", "")
            ]
        out = dict(project)
        out.update({
            "pid": pid_info["pid"] if pid_info else None,
            "managed": managed,
            "external": external,
            "active": managed or external,
            "state": state,
            "state_label": state_label,
            "port_ok": port_ok,
            "port_detail": port_res.get("detail") or "",
            "port_ms": port_res.get("ms"),
            "related_tunnels": related,
            "log_path": str(self.project_log_path(project)),
            "requires_docker": requires_docker,
            "docker_ready": docker_ready if requires_docker else None,
            "docker_message": str((docker_info or {}).get("message") or "") if requires_docker else "",
            "waiting_for": "docker" if state == "waiting" else "",
        })
        return out

    def list_projects(self) -> List[Dict[str, Any]]:
        with self.lock:
            projects = [dict(p) for p in self.projects]
        if not projects:
            return []
        docker_info = self.docker_status() if any(p.get("requires_docker") for p in projects) else None
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            return list(pool.map(lambda p: self.project_status(p, docker_info), projects))

    def _reset_project_attempt(self, project_id: str) -> None:
        with self.lock:
            self._project_attempts.pop(project_id, None)

    def _bump_project_attempt(self, project_id: str) -> int:
        with self.lock:
            _, count = self._project_attempts.get(project_id, (time.time(), 0))
            count += 1
            self._project_attempts[project_id] = (time.time(), count)
            return count

    def start_project(self, project_id: str) -> Dict[str, Any]:
        with self.lock:
            existing = self._find_project(project_id)
            project = dict(existing) if existing else None
            if project:
                self.suppress_project_auto.discard(project["id"])
        if not project:
            return {"ok": False, "error": f"未找到项目：{project_id}"}
        status = self.project_status(project)
        if status.get("managed"):
            self._reset_project_attempt(project["id"])
            return {"ok": True, "message": f"「{project['name']}」已在运行（PID {status['pid']}）", "pid": status["pid"], "already_running": True}
        if status.get("external"):
            return {"ok": False, "error": f"端口 {project.get('port')} 已被其他程序占用，未重复启动"}
        work_dir = Path(str(project.get("work_dir") or ""))
        if not work_dir.exists() or not work_dir.is_dir():
            self._bump_project_attempt(project["id"])
            return {"ok": False, "error": f"工作目录不存在：{work_dir}"}
        command = str(project.get("command") or "").strip()
        if not command:
            self._bump_project_attempt(project["id"])
            return {"ok": False, "error": "启动命令为空"}
        docker_res: Optional[Dict[str, Any]] = None
        if project.get("requires_docker"):
            docker_res = self.ensure_docker()
            if not docker_res.get("ok"):
                self._bump_project_attempt(project["id"])
                reason = str(docker_res.get("error") or "Docker 未就绪")
                log_line(f"项目 {project['name']} 无法启动：{reason}")
                return {
                    "ok": False,
                    "error": f"Docker 未就绪，无法启动「{project['name']}」：{reason}",
                    "docker": docker_res.get("docker"),
                }

        log_path = self.project_log_path(project)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            log_file = open(log_path, "ab")
            log_file.write(f"\n===== {now_iso()} 启动「{project['name']}」 =====\n".encode("utf-8"))
            log_file.flush()
        except Exception as exc:
            self._bump_project_attempt(project["id"])
            return {"ok": False, "error": f"打开项目日志失败：{exc}"}

        popen_kwargs: Dict[str, Any] = {
            "cwd": str(work_dir),
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
        }
        proc: Optional[subprocess.Popen] = None
        try:
            popen_kwargs["shell"] = True
            if os.name == "nt":
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True
            # 使用 shell=True + 命令字符串：Windows 下交给 cmd.exe /c 解析，避免 list2cmdline 引号转义问题
            proc = subprocess.Popen(command, **popen_kwargs)
        except Exception as exc:
            self._bump_project_attempt(project["id"])
            return {"ok": False, "error": f"启动程序失败：{exc}"}
        finally:
            try:
                log_file.close()
            except Exception:
                pass

        deadline = time.time() + 0.8
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.06)
        code = proc.poll()
        if code is not None:
            tail_lines = [ln.strip() for ln in _tail_text(log_path, 8192).splitlines() if ln.strip() and not ln.strip().startswith("=====")]
            detail = " | ".join(tail_lines[-4:])
            self._bump_project_attempt(project["id"])
            log_line(f"项目 {project['name']} 启动后立即退出 code={code}")
            return {"ok": False, "error": f"程序启动后立即退出（退出码 {code}）" + (f"：{detail}" if detail else "")}

        with self.lock:
            self._project_popen[project["id"]] = proc
            self._project_pids[project["id"]] = {"pid": proc.pid, "started_at": now_iso()}
        try:
            self._save_project_pids()
        except Exception as exc:
            log_line(f"保存项目 PID 失败：{exc}")
        self._reset_project_attempt(project["id"])
        log_line(f"启动项目 {project['name']} pid={proc.pid}")
        message = f"已启动「{project['name']}」（PID {proc.pid}）"
        if docker_res and docker_res.get("started"):
            message = f"已先启动 Docker Desktop；{message}"
        result: Dict[str, Any] = {"ok": True, "message": message, "pid": proc.pid}
        if docker_res:
            result["docker"] = docker_res.get("docker")
        return result

    def stop_project(self, project_id: str, manual: bool = True, quiet: bool = False) -> Dict[str, Any]:
        with self.lock:
            existing = self._find_project(project_id)
            project = dict(existing) if existing else None
            if manual and project:
                self.suppress_project_auto.add(project["id"])
        if not project:
            return {"ok": False, "error": f"未找到项目：{project_id}"}
        pid_info = self._project_pid_info(project["id"])
        if not pid_info:
            with self.lock:
                self._project_popen.pop(project["id"], None)
            status = self.project_status(project)
            if status.get("external"):
                return {"ok": False, "error": f"端口 {project.get('port')} 正被面板之外的进程占用，面板无法停止它"}
            return {"ok": True, "message": f"「{project['name']}」当前未运行", "pids": []}
        pid = pid_info["pid"]
        proc = self._project_popen.get(project["id"])
        try:
            _kill_process_tree(pid)
        except Exception as exc:
            log_line(f"停止项目 {project['name']} PID {pid} 失败: {exc}")
        if proc is not None:
            try:
                proc.wait(timeout=3.0)
            except Exception:
                pass
        deadline = time.time() + 3.0
        while time.time() < deadline and _pid_alive(pid):
            time.sleep(0.12)
        if _pid_alive(pid):
            return {"ok": False, "error": f"停止「{project['name']}」失败，进程 PID {pid} 仍在运行"}
        proc = self._project_popen.pop(project["id"], None)
        if proc is not None:
            try:
                proc.poll()
            except Exception:
                pass
        with self.lock:
            self._project_pids.pop(project["id"], None)
        try:
            self._save_project_pids()
        except Exception:
            pass
        if not quiet:
            log_line(f"停止项目 {project['name']} pid={pid}")
        return {"ok": True, "message": f"已停止「{project['name']}」", "pids": [pid]}

    def restart_project(self, project_id: str) -> Dict[str, Any]:
        with self.lock:
            existing = self._find_project(project_id)
            name = existing.get("name") if existing else project_id
        stop_res = self.stop_project(project_id, manual=False, quiet=True)
        if not stop_res.get("ok"):
            return stop_res
        start_res = self.start_project(project_id)
        if start_res.get("ok"):
            start_res["message"] = f"「{name}」已重启" + (f"（PID {start_res['pid']}）" if start_res.get("pid") else "")
        return start_res

    def create_project(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "项目内容格式错误"}
        with self.lock:
            project = normalize_project(payload)
            errors = validate_project(project, self.projects)
            if errors:
                return {"ok": False, "error": "；".join(errors), "errors": errors}
            self.projects.append(project)
            self._save_projects()
        log_line(f"新增项目 {project['name']}")
        result: Dict[str, Any] = {"ok": True, "message": f"已新增项目「{project['name']}」", "project": project}
        if as_bool(payload.get("start_now"), False):
            result["start"] = self.start_project(project["id"])
        return result

    def update_project(self, project_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "项目内容格式错误"}
        with self.lock:
            existing = self._find_project(project_id)
            if not existing:
                return {"ok": False, "error": f"未找到项目：{project_id}"}
            updated = normalize_project(payload, existing)
            updated["id"] = existing["id"]
            updated["created_at"] = existing.get("created_at") or now_iso()
            errors = validate_project(updated, self.projects)
            if errors:
                return {"ok": False, "error": "；".join(errors), "errors": errors}
            running_before = self._project_pid_info(existing["id"]) is not None
            idx = self.projects.index(existing)
            self.projects[idx] = updated
            self._save_projects()
        log_line(f"更新项目 {updated['name']}")
        result: Dict[str, Any] = {"ok": True, "message": f"已保存「{updated['name']}」", "project": updated, "restart_required": bool(running_before)}
        if running_before and as_bool(payload.get("restart"), False):
            res = self.restart_project(updated["id"])
            if not res.get("ok"):
                result["ok"] = False
                result["error"] = f"配置已保存，但重启失败：{res.get('error')}"
            else:
                result["message"] = f"已保存并重启「{updated['name']}」"
                result["restart"] = res
        return result

    def delete_project(self, project_id: str) -> Dict[str, Any]:
        with self.lock:
            existing = self._find_project(project_id)
            project = dict(existing) if existing else None
        if not project:
            return {"ok": False, "error": f"未找到项目：{project_id}"}
        if self._project_pid_info(project["id"]):
            stop_res = self.stop_project(project["id"], manual=True, quiet=True)
            if not stop_res.get("ok"):
                return {"ok": False, "error": f"删除前停止项目失败：{stop_res.get('error')}"}
        with self.lock:
            self.projects = [p for p in self.projects if p.get("id") != project["id"]]
            self.suppress_project_auto.discard(project["id"])
            self._project_pids.pop(project["id"], None)
            self._project_attempts.pop(project["id"], None)
            self._save_projects()
        try:
            self._save_project_pids()
        except Exception:
            pass
        log_line(f"删除项目 {project['name']}")
        return {"ok": True, "message": f"已删除项目「{project['name']}」"}

    def set_project_autostart(self, project_id: str, enabled: bool) -> Dict[str, Any]:
        with self.lock:
            project = self._find_project(project_id)
            if not project:
                return {"ok": False, "error": f"未找到项目：{project_id}"}
            project["auto_start"] = bool(enabled)
            project["updated_at"] = now_iso()
            if enabled:
                self.suppress_project_auto.discard(project["id"])
            self._save_projects()
            out = dict(project)
        return {"ok": True, "message": f"「{out['name']}」开机自启动已{'开启' if enabled else '关闭'}", "project": out}

    def read_project_log(self, project_id: str, lines: int = 200) -> Dict[str, Any]:
        with self.lock:
            existing = self._find_project(project_id)
            project = dict(existing) if existing else None
        if not project:
            return {"ok": False, "error": f"未找到项目：{project_id}"}
        lines = max(10, min(int(lines or 200), 1000))
        path = self.project_log_path(project)
        text = _tail_text(path, 131072)
        all_lines = [ln.rstrip() for ln in text.splitlines()]
        return {
            "ok": True,
            "name": project["name"],
            "path": str(path),
            "exists": path.exists(),
            "lines": all_lines[-lines:],
            "checked_at": now_iso(),
        }

    # ---------------------- 自动拉起 / 守护 ----------------------

    def _reset_attempt(self, tunnel_id: str) -> None:
        with self.lock:
            self._attempts.pop(tunnel_id, None)

    def _bump_attempt(self, tunnel_id: str) -> int:
        with self.lock:
            last, count = self._attempts.get(tunnel_id, (0.0, 0))
            count += 1
            self._attempts[tunnel_id] = (time.time(), count)
            return count

    def _supervisor_loop(self) -> None:
        # 自启动模式稍等几秒，让旧的登录启动脚本先把 frpc 拉起来，避免重复启动
        if self._stop_event.wait(4.0 if self.autostart_mode else 1.2):
            return
        while not self._stop_event.is_set():
            try:
                self._supervisor_tick()
            except Exception as exc:
                log_line(f"supervisor tick error: {exc}")
            self._stop_event.wait(2.5)

    def _supervisor_tick(self) -> None:
        with self.lock:
            tunnels = [dict(t) for t in self.tunnels]
            projects = [dict(p) for p in self.projects]
        # 非 Docker 项目先处理，Docker 依赖项目靠后；首个依赖项目会在启动前确保 Docker 就绪
        projects.sort(key=lambda p: 1 if p.get("requires_docker") else 0)
        now = time.time()
        if tunnels:
            procs = self.list_frpc_processes(fresh=True)
            for tunnel in tunnels:
                if not tunnel.get("auto_start"):
                    continue
                with self.lock:
                    if tunnel["id"] in self.suppress_auto:
                        continue
                if self.processes_for_tunnel(tunnel, procs):
                    self._reset_attempt(tunnel["id"])
                    continue
                with self.lock:
                    last_ts, count = self._attempts.get(tunnel["id"], (0.0, 0))
                backoff = [3, 10, 30, 60, 120][min(count, 4)]
                if now - last_ts < backoff:
                    continue
                log_line(f"守护进程自动拉起隧道 {tunnel['name']} (连续失败 {count})")
                self.start_tunnel(tunnel["id"])  # 失败时 start_tunnel 内部已累计退避次数
        for project in projects:
            if not project.get("auto_start"):
                continue
            with self.lock:
                if project["id"] in self.suppress_project_auto:
                    continue
            if self.project_status(project).get("active"):
                self._reset_project_attempt(project["id"])
                continue
            with self.lock:
                last_ts, count = self._project_attempts.get(project["id"], (0.0, 0))
            backoff = [3, 10, 30, 60, 120][min(count, 4)]
            if now - last_ts < backoff:
                continue
            log_line(f"守护进程自动拉起项目 {project['name']} (连续失败 {count})")
            self.start_project(project["id"])  # 失败时 start_project 内部已累计退避次数

    # ---------------------- 状态观测 ----------------------

    @staticmethod
    def probe_tcp(host: str, port: int, timeout: float = 0.8) -> Dict[str, Any]:
        if not host or not port:
            return {"ok": False, "detail": "地址未配置", "ms": None}
        start = time.time()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect((host, int(port)))
            ms = int((time.time() - start) * 1000)
            return {"ok": True, "detail": "可连通", "ms": ms}
        except Exception as exc:
            return {"ok": False, "detail": _short_socket_error(exc), "ms": None}
        finally:
            try:
                sock.close()
            except Exception:
                pass

    def probe_public(self, tunnel: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
        endpoint = public_endpoint(tunnel, settings)
        ttype = tunnel.get("type")
        if ttype == "udp":
            return {"ok": None, "detail": "UDP 无法主动探测", "ms": None, "url": endpoint.get("url")}
        if ttype == "tcp":
            res = self.probe_tcp(endpoint.get("host", ""), endpoint.get("port", 0), timeout=1.0)
            res["url"] = endpoint.get("url")
            return res
        # HTTP：连接到 public_host 的 vhost 端口，用 Host 头指定自定义域名
        connect_host = str(settings.get("public_host") or settings.get("server_addr") or "").strip()
        domains = tunnel.get("custom_domains") or []
        host_header = str(domains[0]) if domains else connect_host
        port = int(endpoint.get("port") or settings.get("vhost_http_port") or 80)
        if not connect_host:
            return {"ok": False, "detail": "服务器地址未配置", "ms": None, "url": endpoint.get("url")}
        start = time.time()
        conn = None
        try:
            conn = http.client.HTTPConnection(connect_host, port, timeout=1.6)
            conn.request("GET", "/", headers={"Host": host_header, "User-Agent": f"frp-manager/{APP_VERSION}", "Connection": "close"})
            resp = conn.getresponse()
            try:
                resp.read(256)
            except Exception:
                pass
            ms = int((time.time() - start) * 1000)
            code = resp.status
            ok = code < 500
            detail = f"HTTP {code}" + ("" if ok else "（服务端/上游错误）")
            return {"ok": ok, "detail": detail, "ms": ms, "url": endpoint.get("url"), "status_code": code}
        except Exception as exc:
            return {"ok": False, "detail": _short_socket_error(exc, http=True), "ms": None, "url": endpoint.get("url")}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def effective_log_path(self, tunnel: Dict[str, Any], procs: List[Dict[str, Any]]) -> Path:
        default = self.tunnel_log_path(tunnel)
        if default.exists():
            return default
        # 如果接管的是旧配置启动的进程，则读取旧配置里指定的日志文件
        for proc in procs:
            cfg_arg = _extract_config_arg(proc.get("cmdline", ""))
            if not cfg_arg:
                continue
            cfg_path = Path(cfg_arg) if os.path.isabs(cfg_arg) else Path(str(self.settings.get("frp_dir") or "")) / cfg_arg
            try:
                data = toml_loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
                log_to = (data.get("log") or {}).get("to") if isinstance(data.get("log"), dict) else None
                if log_to:
                    p = Path(str(log_to))
                    if not p.is_absolute():
                        p = cfg_path.parent / p
                    if p.exists():
                        return p
            except Exception:
                continue
        return default

    def analyze_log(self, log_path: Path, procs: List[Dict[str, Any]]) -> Dict[str, Any]:
        text = _tail_text(log_path)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not lines:
            return {"log_state": "unknown", "last_log": "", "last_error": "", "error_recovered": False,
                    "log_error_ttl_seconds": LOG_ERROR_FRESH_SECONDS, "log_path": str(log_path)}
        tail = lines[-80:]
        has_success = any("start proxy success" in ln.lower() for ln in lines)
        last_success_idx = -1
        last_error_idx = -1
        last_error = ""
        for idx, line in enumerate(tail):
            lowered = line.lower()
            if "start proxy success" in lowered or "login to server success" in lowered:
                last_success_idx = idx
            if "[e]" in lowered or "error" in lowered or "failed" in lowered:
                last_error_idx = idx
                last_error = line
        error_recovered = False
        if last_error_idx > last_success_idx:
            error_ts = _parse_log_timestamp(last_error)
            # 只看最近 LOG_ERROR_FRESH_SECONDS 内的错误；更早的视为历史错误（例如面板重启期间的一次性连接拒绝）
            if error_ts is not None and (time.time() - error_ts) > LOG_ERROR_FRESH_SECONDS:
                error_recovered = True
                state = "online" if has_success else "unknown"
            else:
                state = "error"
        elif any("start proxy success" in ln.lower() for ln in tail):
            state = "online"
        elif any("try to connect to server" in ln.lower() for ln in tail):
            state = "connecting"
        else:
            state = "unknown"
        return {
            "log_state": state,
            "last_log": lines[-1][:240],
            "last_error": last_error[:240],
            "error_recovered": error_recovered,
            "log_error_ttl_seconds": LOG_ERROR_FRESH_SECONDS,
            "log_path": str(log_path),
        }

    def tunnel_status(self, tunnel: Dict[str, Any], all_procs: Optional[List[Dict[str, Any]]] = None,
                      settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cfg = settings if isinstance(settings, dict) else self.settings
        procs = self.processes_for_tunnel(tunnel, all_procs)
        local_host = str(tunnel.get("local_ip") or "127.0.0.1")
        if local_host in ("0.0.0.0", "::", ""):
            local_host = "127.0.0.1"
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            local_fut = pool.submit(self.probe_tcp, local_host, int(tunnel.get("local_port") or 0), 0.6)
            public_fut = pool.submit(self.probe_public, tunnel, cfg)
            local_res = local_fut.result()
            public_res = public_fut.result()
        log_path = self.effective_log_path(tunnel, procs)
        log_info = self.analyze_log(log_path, procs)
        endpoint = public_endpoint(tunnel, cfg)
        our_cfg = self.tunnel_config_path(tunnel)
        adopted = bool(procs) and not any(
            _extract_config_arg(p.get("cmdline", "")) and same_path(
                _extract_config_arg(p.get("cmdline", "")) if os.path.isabs(_extract_config_arg(p.get("cmdline", "")))
                else os.path.join(str(cfg.get("frp_dir") or ""), _extract_config_arg(p.get("cmdline", ""))),
                str(our_cfg),
            ) for p in procs
        )
        status = dict(tunnel)
        status.update({
            "config_path": str(our_cfg),
            "running": bool(procs),
            "pids": [p["pid"] for p in procs],
            "adopted": adopted,
            "local": local_res,
            "public": public_res,
            "public_endpoint": endpoint,
            "log": log_info,
        })
        return status

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            tunnels = [dict(t) for t in self.tunnels]
            projects = [dict(p) for p in self.projects]
        all_procs = self.list_frpc_processes(fresh=True)
        docker_info = self.docker_status()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(lambda t: self.tunnel_status(t, all_procs), tunnels))
            project_statuses = list(pool.map(lambda p: self.project_status(p, docker_info), projects)) if projects else []
        summary = {
            "total": len(statuses),
            "running": sum(1 for t in statuses if t.get("running")),
            "local_ok": sum(1 for t in statuses if (t.get("local") or {}).get("ok")),
            "public_ok": sum(1 for t in statuses if (t.get("public") or {}).get("ok") is True),
            "public_warn": sum(1 for t in statuses if (t.get("public") or {}).get("ok") is None),
            "auto_start": sum(1 for t in statuses if t.get("auto_start")),
        }
        managed_pids = set()
        for t in statuses:
            managed_pids.update(t.get("pids") or [])
        unmanaged = [p for p in all_procs if p.get("pid") not in managed_pids]
        unmanaged_info = {
            "count": len(unmanaged),
            "processes": [
                {
                    "pid": p.get("pid"),
                    "cmdline": p.get("cmdline", "")[:400],
                    "config": _extract_config_arg(p.get("cmdline", "")),
                }
                for p in unmanaged
            ],
        }
        autostart = self.autostart_status()
        with self.lock:
            server_cached = self._server_cache.get("data") if (time.time() - float(self._server_cache.get("timestamp") or 0)) < 30 else None
        return {
            "ok": True,
            "app": {"name": APP_NAME, "version": APP_VERSION, "platform": sys.platform, "python": sys.version.split()[0], "paramiko": _paramiko is not None},
            "now": now_iso(),
            "settings": self.public_settings(),
            "tunnels": statuses,
            "projects": project_statuses,
            "summary": summary,
            "unmanaged": unmanaged_info,
            "autostart": autostart,
            "docker": docker_info,
            "server": server_cached,
            "paths": {
                "data_dir": str(self.data_dir),
                "config_dir": str(self.config_dir),
                "log_dir": str(self.log_dir),
                "manager_log": str(self.manager_log),
                "web_dir": str(WEB_DIR),
            },
        }

    def read_tunnel_log(self, tunnel_id: str, lines: int = 200) -> Dict[str, Any]:
        tunnel = self._find_tunnel(tunnel_id)
        if not tunnel:
            return {"ok": False, "error": f"未找到隧道：{tunnel_id}"}
        procs = self.processes_for_tunnel(tunnel, self.list_frpc_processes(fresh=True))
        path = self.effective_log_path(tunnel, procs)
        lines = max(10, min(int(lines or 200), 2000))
        text = _tail_text(path, 512 * 1024)
        all_lines = text.splitlines()
        return {
            "ok": True,
            "path": str(path),
            "exists": path.exists(),
            "lines": all_lines[-lines:],
            "truncated": len(all_lines) > lines,
        }

    # ---------------------- 开机自启动 ----------------------

    def startup_file(self) -> Optional[Path]:
        env_dir = os.environ.get("FRP_MANAGER_STARTUP_DIR")
        if env_dir:
            return Path(env_dir) / STARTUP_FILE_NAME
        if os.name != "nt":
            return None
        appdata = os.environ.get("APPDATA")
        if not appdata:
            return None
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_FILE_NAME

    def _pythonw_path(self) -> str:
        exe = Path(sys.executable)
        if os.name == "nt":
            candidate = exe.with_name("pythonw.exe")
            if candidate.exists():
                return str(candidate)
        return str(exe)

    def build_startup_vbs(self) -> str:
        script = Path(__file__).resolve()
        port = as_int(self.settings.get("panel_port"), DEFAULT_PANEL_PORT) or DEFAULT_PANEL_PORT
        pythonw = self._pythonw_path()
        quote = lambda x: str(x).replace('"', '""')
        return (
            "' 由 FRP 隧道控制台生成：登录 Windows 后在后台启动面板，并自动拉起已开启自启动的隧道\r\n"
            "Set shell = CreateObject(\"WScript.Shell\")\r\n"
            f"shell.CurrentDirectory = \"{quote(script.parent)}\"\r\n"
            f"shell.Run \"\"\"{quote(pythonw)}\"\" \"\"{quote(script)}\"\" --autostart --no-browser --port {port}\", 0, False\r\n"
        )

    def autostart_status(self) -> Dict[str, Any]:
        path = self.startup_file()
        if path is None:
            return {"supported": False, "installed": False, "path": "", "message": "当前系统不支持 Windows 开机自启动"}
        return {
            "supported": True,
            "installed": path.exists(),
            "path": str(path),
            "message": "登录 Windows 后会自动在后台启动面板，并拉起已开启自启动的隧道" if path.exists() else "未开启面板开机自启动",
        }

    def install_autostart(self) -> Dict[str, Any]:
        path = self.startup_file()
        if path is None:
            return {"ok": False, "error": "当前系统不支持 Windows 开机自启动"}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 用二进制写入 UTF-16（带 BOM），避免 Windows 文本模式把 \r\n 再转义一次
            path.write_bytes(self.build_startup_vbs().encode("utf-16"))
        except Exception as exc:
            return {"ok": False, "error": f"写入启动脚本失败：{exc}"}
        log_line(f"已安装开机自启动：{path}")
        return {"ok": True, "message": "已开启面板开机自启动（登录 Windows 后生效）", "autostart": self.autostart_status()}

    def remove_autostart(self) -> Dict[str, Any]:
        path = self.startup_file()
        if path is None:
            return {"ok": False, "error": "当前系统不支持 Windows 开机自启动"}
        try:
            if path.exists():
                path.unlink()
        except Exception as exc:
            return {"ok": False, "error": f"删除启动脚本失败：{exc}"}
        log_line("已移除开机自启动")
        return {"ok": True, "message": "已关闭面板开机自启动", "autostart": self.autostart_status()}

    # ---------------------- 服务器观测（SSH，可选） ----------------------

    def _ssh_connect(self, settings: Optional[Dict[str, Any]] = None):
        if _paramiko is None:
            raise RuntimeError("NO_PARAMIKO")
        cfg = settings if isinstance(settings, dict) else self.settings
        host = str(cfg.get("ssh_host") or "").strip()
        port = as_int(cfg.get("ssh_port"), 22) or 22
        user = str(cfg.get("ssh_user") or "").strip()
        key_path = str(cfg.get("ssh_key") or "").strip()
        plain_password = cfg.get("_test_ssh_password_plain")
        if plain_password is not None:
            password = str(plain_password)
        else:
            password = unprotect_secret(str(cfg.get("ssh_password_enc") or ""))
        if not host or not user:
            raise RuntimeError("NO_CREDENTIALS:请在「设置」中填写服务器地址和 SSH 用户名")
        if not password and not key_path:
            raise RuntimeError("NO_CREDENTIALS:请在「设置」中填写 SSH 密码或密钥路径")
        client = _paramiko.SSHClient()
        client.set_missing_host_key_policy(_paramiko.AutoAddPolicy())
        kwargs: Dict[str, Any] = {"hostname": host, "port": port, "username": user, "timeout": 8, "banner_timeout": 8, "auth_timeout": 8}
        if key_path:
            kwargs["key_filename"] = os.path.expanduser(key_path)
            if password:
                kwargs["passphrase"] = password
        else:
            kwargs["password"] = password
            kwargs["look_for_keys"] = False
            kwargs["allow_agent"] = False
        client.connect(**kwargs)
        return client

    @staticmethod
    def _ssh_exec(client, command: str, timeout: float = 15.0) -> Tuple[int, str, str]:
        stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        try:
            stdin.close()
        except Exception:
            pass
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        code = stdout.channel.recv_exit_status()
        return code, out, err

    def _server_error_payload(self, exc: Exception) -> Dict[str, Any]:
        text = str(exc)
        if text == "NO_PARAMIKO":
            return {"ok": False, "code": "no_paramiko", "message": "尚未安装 paramiko，无法观测服务器。请双击 install_deps.bat 安装依赖后重启面板。"}
        if text.startswith("NO_CREDENTIALS:"):
            return {"ok": False, "code": "no_credentials", "message": text.split(":", 1)[1]}
        name = exc.__class__.__name__
        if "Authentication" in name:
            return {"ok": False, "code": "auth_failed", "message": "SSH 认证失败：请检查用户名、密码或密钥"}
        if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in text.lower():
            return {"ok": False, "code": "timeout", "message": "连接服务器超时：请检查 SSH 地址与 22 端口是否可达"}
        if "refused" in text.lower():
            return {"ok": False, "code": "refused", "message": "服务器拒绝 SSH 连接：请检查端口与服务状态"}
        return {"ok": False, "code": "ssh_error", "message": f"SSH 连接失败：{text[:200]}"}

    @staticmethod
    def _clean_docker_ports(raw: str) -> str:
        seen: List[str] = []
        for part in str(raw or "").split(","):
            text = part.strip()
            if not text:
                continue
            text = re.sub(r"^(?:0\.0\.0\.0|\[::\]|::):", "", text)
            if text not in seen:
                seen.append(text)
        return ", ".join(seen)

    def _server_docker_info(self, client) -> Dict[str, Any]:
        """通过已建立的 SSH 连接读取服务器 Docker 容器列表（docker ps -a）。"""
        unavailable = {"available": False, "containers": [], "total": 0, "running": 0}
        try:
            code, out, err = self._ssh_exec(client, "docker ps -a --no-trunc --format '{{json .}}' 2>&1 || true", timeout=10)
        except Exception as exc:
            info = dict(unavailable)
            info.update({"reason": "error", "message": f"Docker 查询失败：{exc}"[:200]})
            return info
        text = (out or "").strip()
        combined = (text + "\n" + (err or "")).strip()
        lowered = combined.lower()
        json_lines = [ln for ln in text.splitlines() if ln.strip().startswith("{")]
        if not json_lines:
            if "command not found" in lowered or "no such file or directory" in lowered or "not found" in lowered:
                info = dict(unavailable)
                info.update({"reason": "not_installed", "message": "服务器未安装 Docker"})
                return info
            if "permission denied" in lowered:
                info = dict(unavailable)
                info.update({"reason": "permission", "message": "当前 SSH 用户无权限访问 Docker（改用 root 或加入 docker 组）"})
                return info
            if "cannot connect to the docker daemon" in lowered or "is the docker daemon running" in lowered:
                info = dict(unavailable)
                info.update({"reason": "daemon_down", "message": "Docker 服务未运行（无法连接 docker daemon）"})
                return info
            if code != 0 or combined:
                info = dict(unavailable)
                info.update({"reason": "error", "message": ("Docker 查询失败：" + (combined.splitlines()[-1] if combined else "未知错误"))[:200]})
                return info
            # docker 正常执行但没有输出（可能是没有容器，或老版本不支持 --format）
            info = dict(unavailable)
            info.update({"available": True, "reason": "empty", "message": ""})
            return info

        containers: List[Dict[str, Any]] = []
        for line in json_lines:
            line = line.strip()
            try:
                item = json.loads(line)
            except Exception:
                continue
            if not isinstance(item, dict):
                continue
            labels_raw = str(item.get("Labels") or "")
            project = ""
            service_name = ""
            for part in labels_raw.split(","):
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                key = k.strip()
                if key == "com.docker.compose.project":
                    project = v.strip()
                elif key == "com.docker.compose.service":
                    service_name = v.strip()
            state = str(item.get("State") or "").strip().lower()
            containers.append({
                "id": str(item.get("ID") or "")[:12],
                "name": str(item.get("Names") or "").strip(),
                "image": str(item.get("Image") or "").strip(),
                "state": state,
                "status": str(item.get("Status") or "").strip(),
                "ports": self._clean_docker_ports(str(item.get("Ports") or "")),
                "project": project,
                "service": service_name,
            })
        containers.sort(key=lambda c: (0 if c.get("state") == "running" else 1, str(c.get("name") or "").lower()))
        return {
            "available": True,
            "reason": "ok",
            "message": "",
            "containers": containers,
            "total": len(containers),
            "running": sum(1 for c in containers if c.get("state") == "running"),
        }

    def server_status(self, force: bool = False) -> Dict[str, Any]:
        cache_seconds = max(3, as_int(self.settings.get("server_cache_seconds"), 12) or 12)
        with self.lock:
            cached = self._server_cache.get("data")
            cached_at = float(self._server_cache.get("timestamp") or 0)
            if not force and cached and (time.time() - cached_at) < cache_seconds:
                out = dict(cached)
                out["cached"] = True
                return out
        if _paramiko is None:
            result = self._server_error_payload(RuntimeError("NO_PARAMIKO"))
            result["checked_at"] = now_iso()
            with self.lock:
                self._server_cache = {"timestamp": time.time(), "data": result}
            return result
        client = None
        try:
            client = self._ssh_connect()
            service = re.sub(r"[^A-Za-z0-9_.@-]", "", str(self.settings.get("frps_service") or "frps")) or "frps"
            code, out, err = self._ssh_exec(
                client,
                f"systemctl show {shlex.quote(service)} -p ActiveState,SubState,MainPID,ActiveEnterTimestamp,MemoryCurrent --no-pager",
                timeout=10,
            )
            if code != 0 and not out.strip():
                raise RuntimeError(f"systemctl 查询失败：{err.strip()[:120]}")
            props: Dict[str, str] = {}
            for line in out.splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    props[key.strip()] = value.strip()
            pid = as_int(props.get("MainPID"), 0) or 0
            memory_mb = None
            raw_mem = props.get("MemoryCurrent")
            if raw_mem and raw_mem.isdigit():
                memory_mb = round(int(raw_mem) / 1024 / 1024, 1)
            uptime = ""
            cpu = ""
            if pid:
                _, out2, _ = self._ssh_exec(
                    client,
                    f"ps -o etime=,%cpu=,rss= -p {pid} --no-headers 2>/dev/null || true",
                    timeout=8,
                )
                parts = out2.split()
                if len(parts) >= 3:
                    uptime = parts[0]
                    cpu = parts[1] + "%"
            ports: List[int] = []
            if pid:
                _, out3, _ = self._ssh_exec(client, f"ss -lntp 2>/dev/null | grep 'pid={pid},' || true", timeout=8)
                for line in out3.splitlines():
                    fields = line.split()
                    if len(fields) >= 4:
                        local = fields[3]
                        port_match = re.search(r":(\d+)$", local)
                        if port_match:
                            p = int(port_match.group(1))
                            if p not in ports:
                                ports.append(p)
            connections = 0
            if pid:
                _, out4, _ = self._ssh_exec(client, f"ss -tnp 2>/dev/null | grep -c 'pid={pid},' || true", timeout=8)
                connections = as_int(out4.strip().splitlines()[-1] if out4.strip() else "0", 0) or 0
            docker_info = self._server_docker_info(client)
            result = {
                "ok": True,
                "code": "ok",
                "service": service,
                "active": props.get("ActiveState") == "active",
                "state": props.get("ActiveState", "unknown"),
                "sub_state": props.get("SubState", ""),
                "pid": pid,
                "since": props.get("ActiveEnterTimestamp", ""),
                "memory_mb": memory_mb,
                "uptime": uptime,
                "cpu": cpu,
                "ports": sorted(ports),
                "connections": connections,
                "docker": docker_info,
                "host": str(self.settings.get("ssh_host") or ""),
                "checked_at": now_iso(),
                "cached": False,
            }
        except Exception as exc:
            result = self._server_error_payload(exc)
            result["checked_at"] = now_iso()
            result["cached"] = False
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        with self.lock:
            self._server_cache = {"timestamp": time.time(), "data": result}
        return result

    def server_logs(self, lines: int = 200, keyword: str = "") -> Dict[str, Any]:
        if _paramiko is None:
            return self._server_error_payload(RuntimeError("NO_PARAMIKO"))
        lines = max(20, min(int(lines or 200), 1000))
        keyword = (keyword or "").strip()
        service = re.sub(r"[^A-Za-z0-9_.@-]", "", str(self.settings.get("frps_service") or "frps")) or "frps"
        fetch = lines if not keyword else min(2000, lines * 8)
        client = None
        try:
            client = self._ssh_connect()
            code, out, err = self._ssh_exec(
                client,
                f"journalctl -u {shlex.quote(service)} --no-pager -n {fetch} -o short-iso 2>/dev/null || journalctl -u {shlex.quote(service)} --no-pager -n {fetch}",
                timeout=18,
            )
            all_lines = [ln.rstrip() for ln in out.splitlines() if ln.strip()]
            if keyword:
                kw = keyword.lower()
                all_lines = [ln for ln in all_lines if kw in ln.lower()]
            return {
                "ok": True,
                "lines": all_lines[-lines:],
                "total_fetched": len(all_lines),
                "keyword": keyword,
                "service": service,
                "checked_at": now_iso(),
            }
        except Exception as exc:
            return self._server_error_payload(exc)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def server_docker_logs(self, name: str, lines: int = 200) -> Dict[str, Any]:
        name = str(name or "").strip()
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", name):
            return {"ok": False, "code": "bad_name", "message": "容器名称不合法"}
        if _paramiko is None:
            return self._server_error_payload(RuntimeError("NO_PARAMIKO"))
        lines = max(20, min(int(lines or 200), 1000))
        client = None
        try:
            client = self._ssh_connect()
            code, out, err = self._ssh_exec(client, f"docker logs --tail {lines} {shlex.quote(name)} 2>&1", timeout=18)
            if code != 0:
                msg_lines = [ln.strip() for ln in (out or err).splitlines() if ln.strip()]
                return {"ok": False, "code": "docker_error", "message": (msg_lines[-1] if msg_lines else "读取容器日志失败")[:200]}
            all_lines = [ln.rstrip() for ln in out.splitlines()]
            return {
                "ok": True,
                "name": name,
                "lines": all_lines[-lines:],
                "checked_at": now_iso(),
            }
        except Exception as exc:
            return self._server_error_payload(exc)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def server_restart(self) -> Dict[str, Any]:
        if _paramiko is None:
            return self._server_error_payload(RuntimeError("NO_PARAMIKO"))
        service = re.sub(r"[^A-Za-z0-9_.@-]", "", str(self.settings.get("frps_service") or "frps")) or "frps"
        client = None
        try:
            client = self._ssh_connect()
            _, _, err = self._ssh_exec(client, f"systemctl restart {shlex.quote(service)}", timeout=20)
            time.sleep(1.5)
            _, out, _ = self._ssh_exec(client, f"systemctl is-active {shlex.quote(service)} || true", timeout=8)
            state = (out.strip().splitlines()[-1] if out.strip() else "").strip()
            if state != "active":
                return {"ok": False, "error": f"已执行重启，但服务状态为 {state or '未知'}：{err.strip()[:120]}"}
            log_line(f"已通过面板重启服务器 {service}")
            self._server_cache = {"timestamp": 0.0, "data": None}
            return {"ok": True, "message": f"服务器 {service} 已重启，所有隧道会自动重连", "server": self.server_status(force=True)}
        except Exception as exc:
            return self._server_error_payload(exc)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    # ---------------------- 链路测通 ----------------------

    def _selftest_settings(self, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """把设置表单里尚未保存的临时值合并到当前设置，用于「测通」（不会落盘）。"""
        eff = dict(self.settings)
        if not isinstance(overrides, dict):
            return eff
        for key in SETTINGS_EDITABLE:
            if key not in overrides or overrides[key] is None:
                continue
            val = overrides[key]
            if key in ("server_port", "vhost_http_port", "vhost_https_port", "ssh_port", "panel_port", "log_max_days", "server_cache_seconds"):
                number = as_int(val)
                if number is not None:
                    eff[key] = number
            elif key == "tls_enable":
                eff[key] = as_bool(val)
            else:
                eff[key] = str(val).strip()
        if str(overrides.get("auth_token") or "").strip():
            eff["auth_token"] = str(overrides["auth_token"]).strip()
        if as_bool(overrides.get("clear_auth_token"), False):
            eff["auth_token"] = ""
        if str(overrides.get("ssh_password") or ""):
            eff["_test_ssh_password_plain"] = str(overrides["ssh_password"])
        elif as_bool(overrides.get("clear_ssh_password"), False):
            eff["ssh_password_enc"] = ""
            eff["_test_ssh_password_plain"] = None
        return eff

    @staticmethod
    def _selftest_item(key: str, title: str, status: str, detail: str, hint: str = "") -> Dict[str, Any]:
        return {"key": key, "title": title, "status": status, "detail": detail, "hint": hint}

    def _selftest_frpc_path(self, eff: Dict[str, Any]) -> Path:
        default_bin = "frpc.exe" if os.name == "nt" else "frpc"
        raw = Path(str(eff.get("frpc_bin") or default_bin))
        if raw.is_absolute():
            return raw
        frp_dir = Path(str(eff.get("frp_dir") or ""))
        candidate = frp_dir / raw
        if candidate.exists():
            return candidate
        fallback = shutil.which(str(raw))
        if fallback:
            return Path(fallback)
        return candidate

    def _selftest_ssh_checks(self, eff: Dict[str, Any], checks: List[Dict[str, Any]]) -> None:
        host = str(eff.get("ssh_host") or "").strip()
        user = str(eff.get("ssh_user") or "").strip()
        key_path = str(eff.get("ssh_key") or "").strip()
        plain_password = eff.get("_test_ssh_password_plain")
        password = str(plain_password) if plain_password is not None else unprotect_secret(str(eff.get("ssh_password_enc") or ""))
        if _paramiko is None:
            checks.append(self._selftest_item(
                "ssh", "服务器内部检查（SSH）", "skip", "尚未安装 paramiko，已跳过 SSH 检查",
                "运行 install_deps.bat 安装 paramiko 并重启面板后，可进一步校验 frps 服务、监听端口与配置一致性",
            ))
            return
        if not host or not user or (not password and not key_path):
            checks.append(self._selftest_item(
                "ssh", "服务器内部检查（SSH）", "skip", "未配置完整的 SSH 凭据，已跳过服务器内部检查",
                "在「设置 → 服务器 SSH 观测」填写地址、用户名与密码/密钥后，可校验 frps 服务与 Token / TLS 是否一致",
            ))
            return

        service = re.sub(r"[^A-Za-z0-9_.@-]", "", str(eff.get("frps_service") or "frps")) or "frps"
        cfg_path = str(eff.get("frps_config") or "").strip()
        client = None
        out = ""
        try:
            try:
                client = self._ssh_connect(eff)
            except Exception as exc:
                payload = self._server_error_payload(exc)
                checks.append(self._selftest_item(
                    "ssh", "SSH 连接", "fail", payload.get("message") or "SSH 连接失败",
                    "检查「设置 → 服务器 SSH 观测」中的地址、端口、用户名、密码或密钥路径",
                ))
                return
            checks.append(self._selftest_item(
                "ssh", "SSH 连接", "ok", f"已登录 {user}@{host}:{as_int(eff.get('ssh_port'), 22) or 22}",
            ))

            # 一次 SSH 往返取回：服务状态 / 监听端口 / frps 配置文件
            script = (
                "echo '__FRPMGR_SVC__'; "
                f"systemctl is-active {shlex.quote(service)} 2>/dev/null || true; "
                "echo '__FRPMGR_SS__'; "
                "(ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null) || true; "
                "echo '__FRPMGR_CFG__'; "
                + (f"cat {shlex.quote(cfg_path)} 2>/dev/null; echo '__FRPMGR_CFG_EXIT__'$?; " if cfg_path else "echo '__FRPMGR_CFG_EXIT__1'; ")
            )
            try:
                _, out, _ = self._ssh_exec(client, script, timeout=18)
            except Exception as exc:
                payload = self._server_error_payload(exc)
                checks.append(self._selftest_item(
                    "ssh_exec", "服务器信息读取", "fail", payload.get("message") or "SSH 执行命令失败",
                    "SSH 登录成功但读取服务器信息失败，请检查账号权限",
                ))
                return
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

        svc_text = ""
        ss_text = ""
        cfg_text = ""
        cfg_exit = 1
        section = ""
        for raw_line in out.splitlines():
            line = raw_line.rstrip("\r")
            if line == "__FRPMGR_SVC__":
                section = "svc"
                continue
            if line == "__FRPMGR_SS__":
                section = "ss"
                continue
            if line == "__FRPMGR_CFG__":
                section = "cfg"
                continue
            if line.startswith("__FRPMGR_CFG_EXIT__"):
                try:
                    cfg_exit = int(line[len("__FRPMGR_CFG_EXIT__"):].strip() or "1")
                except Exception:
                    cfg_exit = 1
                section = ""
                continue
            if section == "svc":
                svc_text += line + "\n"
            elif section == "ss":
                ss_text += line + "\n"
            elif section == "cfg":
                cfg_text += line + "\n"

        # 1) frps 服务状态
        state = (svc_text.strip().splitlines()[-1].strip() if svc_text.strip() else "")
        if state == "active":
            checks.append(self._selftest_item("frps_service", f"frps 服务（{service}.service）", "ok", "服务状态 active"))
        elif state:
            checks.append(self._selftest_item(
                "frps_service", f"frps 服务（{service}.service）", "fail", f"服务状态为 {state}，未在运行",
                f"在服务器上执行 systemctl status {service} 排查，或确认「设置 → systemd 服务名」是否正确",
            ))
        else:
            checks.append(self._selftest_item(
                "frps_service", f"frps 服务（{service}.service）", "fail", "未能读取服务状态",
                f"确认服务器使用 systemd 且服务名为 {service}",
            ))

        # 2) frps 监听端口（服务器侧）
        listen_ports: List[int] = []
        for line in ss_text.splitlines():
            if "LISTEN" not in line.upper():
                continue
            fields = line.split()
            if len(fields) < 4:
                continue
            m = re.search(r":(\d+)$", fields[3])
            if m:
                p = int(m.group(1))
                if p not in listen_ports:
                    listen_ports.append(p)
        bind_port = as_int(eff.get("server_port"), 0) or 0
        vhost_port = as_int(eff.get("vhost_http_port"), 0) or 0
        need_ports = [p for p in [bind_port] if p > 0]
        if vhost_port and vhost_port != bind_port:
            need_ports.append(vhost_port)
        missing = [p for p in need_ports if p not in listen_ports]
        port_list_text = "、".join(str(p) for p in sorted(listen_ports)) if listen_ports else "无"
        if missing:
            checks.append(self._selftest_item(
                "listen_ports", "frps 监听端口", "fail", f"服务器未监听端口：{'、'.join(str(p) for p in missing)}（当前监听：{port_list_text}）",
                "检查 frps.toml 中 bindPort / vhostHTTPPort 是否与面板设置一致，以及 frps 是否成功启动",
            ))
        else:
            checks.append(self._selftest_item(
                "listen_ports", "frps 监听端口", "ok", f"服务器正在监听：{port_list_text}",
            ))

        # 3) frps 配置文件比对（Token / TLS / 端口）
        if not cfg_path:
            checks.append(self._selftest_item(
                "frps_config", "服务器 frps 配置比对", "warn", "未填写 frps 配置文件路径，已跳过 Token / TLS 比对",
                "在「设置 → 服务器 frps 配置文件路径」填写，例如 /opt/frp/frps.toml",
            ))
            return
        if cfg_exit != 0 or not cfg_text.strip():
            checks.append(self._selftest_item(
                "frps_config", "服务器 frps 配置比对", "warn", f"无法读取服务器配置文件 {cfg_path}，已跳过 Token / TLS 比对",
                "确认路径正确且当前 SSH 用户有读取权限",
            ))
            return
        try:
            cfg_data = toml_loads(cfg_text)
        except Exception:
            cfg_data = {}
        if not isinstance(cfg_data, dict) or not cfg_data:
            checks.append(self._selftest_item(
                "frps_config", "服务器 frps 配置比对", "warn", f"无法解析服务器配置文件 {cfg_path}，已跳过 Token / TLS 比对",
            ))
            return

        # 3a) 端口配置
        port_notes: List[str] = []
        port_status = "ok"
        srv_bind = as_int(cfg_data.get("bindPort"))
        if srv_bind is not None and srv_bind != bind_port:
            port_status = "fail"
            port_notes.append(f"服务器 bindPort={srv_bind}，本机 frps 端口={bind_port}")
        srv_vhost = as_int(cfg_data.get("vhostHTTPPort"))
        if srv_vhost is not None and vhost_port and srv_vhost != vhost_port:
            if port_status != "fail":
                port_status = "warn"
            port_notes.append(f"服务器 vhostHTTPPort={srv_vhost}，本机 HTTP vhost 端口={vhost_port}")
        if port_status == "ok":
            port_notes.append(f"bindPort={bind_port}" + (f"，vhostHTTPPort={srv_vhost}" if srv_vhost is not None else ""))
        port_hint = ""
        if port_status == "fail":
            port_hint = "修改「设置 → frps bindPort」或服务器 frps.toml，使两端端口一致"
        elif port_status == "warn":
            port_hint = "修改「设置 → HTTP vhost 端口」与服务器 frps.toml 中 vhostHTTPPort 一致"
        checks.append(self._selftest_item(
            "frps_port_cfg", "服务器配置 · 端口", port_status,
            ("端口一致：" if port_status == "ok" else "端口不一致：") + "；".join(port_notes),
            port_hint,
        ))

        # 3b) 认证 Token
        auth_cfg = cfg_data.get("auth") if isinstance(cfg_data.get("auth"), dict) else {}
        server_token = str(auth_cfg.get("token") or "")
        local_token = str(eff.get("auth_token") or "")
        if server_token:
            if not local_token:
                checks.append(self._selftest_item(
                    "frps_token", "服务器配置 · 认证 Token", "fail", "服务器启用了 Token 认证，但本机未配置 Token",
                    "在「设置 → 认证 Token」填入与服务器 frps.toml 中 auth.token 相同的值",
                ))
            elif hmac.compare_digest(server_token, local_token):
                checks.append(self._selftest_item("frps_token", "服务器配置 · 认证 Token", "ok", "本机 Token 与服务器一致"))
            else:
                checks.append(self._selftest_item(
                    "frps_token", "服务器配置 · 认证 Token", "fail", "本机 Token 与服务器 frps.toml 中的 auth.token 不一致",
                    "将「设置 → 认证 Token」改为服务器 frps.toml 中的 auth.token",
                ))
        else:
            if local_token:
                checks.append(self._selftest_item(
                    "frps_token", "服务器配置 · 认证 Token", "warn", "服务器 frps.toml 未配置 auth.token，本机配置的 Token 不会被校验",
                ))
            else:
                checks.append(self._selftest_item("frps_token", "服务器配置 · 认证 Token", "ok", "服务器与本机均未配置 Token 认证"))

        # 3c) TLS
        transport = cfg_data.get("transport") if isinstance(cfg_data.get("transport"), dict) else {}
        tls_cfg = transport.get("tls") if isinstance(transport.get("tls"), dict) else {}
        server_force_tls = as_bool(tls_cfg.get("force"), False)
        local_tls = as_bool(eff.get("tls_enable"), False)
        if server_force_tls and not local_tls:
            checks.append(self._selftest_item(
                "frps_tls", "服务器配置 · TLS", "fail", "服务器强制 TLS（transport.tls.force=true），但本机未启用 TLS",
                "在「设置」勾选『启用 TLS 传输加密』",
            ))
        elif local_tls and server_force_tls:
            checks.append(self._selftest_item("frps_tls", "服务器配置 · TLS", "ok", "服务器强制 TLS，本机已启用 TLS"))
        elif local_tls:
            checks.append(self._selftest_item("frps_tls", "服务器配置 · TLS", "ok", "本机已启用 TLS（服务器未强制，可正常连接）"))
        else:
            checks.append(self._selftest_item("frps_tls", "服务器配置 · TLS", "ok", "服务器未强制 TLS，本机未启用 TLS"))

    def server_selftest(self, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """逐项测通：本机 frpc、公网/控制端口、SSH、frps 服务与配置一致性，以及各隧道链路概况。"""
        eff = self._selftest_settings(overrides)
        checks: List[Dict[str, Any]] = []

        # 1) frpc 可执行文件
        exe_path = self._selftest_frpc_path(eff)
        if exe_path.exists():
            checks.append(self._selftest_item("frpc", "本机 frpc 程序", "ok", str(exe_path)))
        else:
            checks.append(self._selftest_item(
                "frpc", "本机 frpc 程序", "fail", f"未找到 frpc 可执行文件：{exe_path}",
                "在「设置 → frp 运行目录 / frpc 程序名或路径」确认路径",
            ))

        # 2) frps 控制端口（从本机直连）
        server_addr = str(eff.get("server_addr") or "").strip()
        server_port = as_int(eff.get("server_port"), 0) or 0
        if not server_addr or server_port <= 0:
            checks.append(self._selftest_item(
                "control_port", "frps 控制端口", "fail", "服务器地址或 bindPort 未配置",
                "在「设置 → frpc 连接与认证」填写 frps 服务器地址和 bindPort",
            ))
        else:
            res = self.probe_tcp(server_addr, server_port, timeout=2.0)
            if res.get("ok"):
                ms = f"（{res.get('ms')}ms）" if res.get("ms") is not None else ""
                checks.append(self._selftest_item("control_port", "frps 控制端口", "ok", f"本机 → {server_addr}:{server_port} 可连通{ms}"))
            else:
                checks.append(self._selftest_item(
                    "control_port", "frps 控制端口", "fail", f"本机 → {server_addr}:{server_port} {res.get('detail') or '不可达'}",
                    "检查服务器 frps 是否运行、云服务器安全组/防火墙是否放行该端口",
                ))

        # HTTP vhost 端口（与本机控制端口不同时单独测）
        vhost_port = as_int(eff.get("vhost_http_port"), 0) or 0
        if server_addr and vhost_port > 0 and vhost_port != server_port:
            res_v = self.probe_tcp(server_addr, vhost_port, timeout=2.0)
            if res_v.get("ok"):
                ms = f"（{res_v.get('ms')}ms）" if res_v.get("ms") is not None else ""
                checks.append(self._selftest_item("vhost_port", "HTTP vhost 端口", "ok", f"本机 → {server_addr}:{vhost_port} 可连通{ms}"))
            else:
                checks.append(self._selftest_item(
                    "vhost_port", "HTTP vhost 端口", "fail", f"本机 → {server_addr}:{vhost_port} {res_v.get('detail') or '不可达'}",
                    "HTTP 隧道需要该端口可公网访问，请检查安全组与 frps.toml 中的 vhostHTTPPort",
                ))

        # 3) SSH + 服务器侧检查
        self._selftest_ssh_checks(eff, checks)

        # 4) 各隧道链路概况（信息展示，不计入服务器测通通过与否）
        with self.lock:
            tunnels = [dict(t) for t in self.tunnels]
        all_procs = self.list_frpc_processes(fresh=True)
        if tunnels:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                statuses = list(pool.map(lambda t: self.tunnel_status(t, all_procs, eff), tunnels))
        else:
            statuses = []
        tunnel_items = []
        for t in statuses:
            local = t.get("local") or {}
            pub = t.get("public") or {}
            ep = t.get("public_endpoint") or {}
            tunnel_items.append({
                "name": t.get("name"),
                "type": t.get("type"),
                "running": bool(t.get("running")),
                "local_ok": local.get("ok"),
                "local_detail": local.get("detail") or "",
                "public_ok": pub.get("ok"),
                "public_detail": pub.get("detail") or "",
                "endpoint": ep.get("display") or "",
            })
        tunnel_summary = {
            "total": len(tunnel_items),
            "running": sum(1 for x in tunnel_items if x["running"]),
            "local_ok": sum(1 for x in tunnel_items if x["local_ok"]),
            "public_ok": sum(1 for x in tunnel_items if x["public_ok"] is True),
            "public_warn": sum(1 for x in tunnel_items if x["public_ok"] is None),
        }

        summary = {
            "pass": sum(1 for c in checks if c["status"] == "ok"),
            "warn": sum(1 for c in checks if c["status"] == "warn"),
            "fail": sum(1 for c in checks if c["status"] == "fail"),
            "skip": sum(1 for c in checks if c["status"] == "skip"),
        }
        passed = summary["fail"] == 0 and summary["pass"] > 0
        if passed and summary["warn"] == 0:
            message = "测通完成，全部通过"
        elif passed:
            message = f"测通完成，{summary['warn']} 项需注意"
        else:
            message = f"测通未通过：{summary['fail']} 项失败"
        return {
            "ok": True,
            "passed": passed,
            "message": message,
            "summary": summary,
            "checks": checks,
            "tunnels": tunnel_items,
            "tunnel_summary": tunnel_summary,
            "host": server_addr,
            "port": server_port,
            "checked_at": now_iso(),
        }

    def shutdown(self) -> None:
        self._stop_event.set()


def _short_socket_error(exc: Exception, http: bool = False) -> str:
    if isinstance(exc, ConnectionRefusedError):
        return "连接被拒绝（服务未监听）"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "超时" if not http else "HTTP 超时"
    if isinstance(exc, socket.gaierror):
        return "地址无法解析"
    if isinstance(exc, OSError):
        text = str(exc)
        if "refused" in text.lower() or "10061" in text:
            return "连接被拒绝（服务未监听）"
        if "timed out" in text.lower() or "10060" in text:
            return "超时"
        return f"不可达（{text[:40]}）"
    return "不可达"


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------

class FrpHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def __init__(self, server_address, handler_cls, manager: Manager):
        self.manager = manager
        super().__init__(server_address, handler_cls)


class Handler(BaseHTTPRequestHandler):
    server_version = f"FrpManager/{APP_VERSION}"
    protocol_version = "HTTP/1.1"

    @property
    def manager(self) -> Manager:
        return self.server.manager  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    def end_headers(self) -> None:
        # 基础安全响应头；CSP 允许页面内联 style 属性（弹窗模板用到），脚本只允许同源 app.js
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        super().end_headers()

    # ---------- 访问控制工具 ----------

    def _session_token(self) -> Optional[str]:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(SESSION_COOKIE_NAME)
            return morsel.value if morsel else None
        except Exception:
            return None

    def _is_authenticated(self) -> bool:
        return self.manager.sessions.valid(self._session_token())

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._send_error_json("未登录或会话已过期，请输入访问密钥", 401, code="unauthorized")
        return False

    def _client_ip(self) -> str:
        try:
            return str(self.client_address[0])
        except Exception:
            return "unknown"

    def _cookie_header(self, token: str, max_age: int) -> str:
        parts = [f"{SESSION_COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={int(max_age)}"]
        if (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https":
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_cookie_header(self) -> str:
        parts = [f"{SESSION_COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
        if (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https":
            parts.append("Secure")
        return "; ".join(parts)

    @staticmethod
    def _split_host(host: str, default_port: int) -> Tuple[str, int]:
        host = host.strip()
        if host.startswith("["):
            end = host.find("]")
            if end == -1:
                return host.lower(), default_port
            name = host[1:end]
            rest = host[end + 1:]
            if rest.startswith(":") and rest[1:].isdigit():
                return name.lower(), int(rest[1:])
            return name.lower(), default_port
        if ":" in host:
            name, _, port_s = host.rpartition(":")
            if port_s.isdigit():
                return name.lower(), int(port_s)
        return host.lower(), default_port

    def _check_origin(self) -> bool:
        """写操作的同源校验：有 Origin 头时必须与 Host 一致（防跨站请求）。"""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = (self.headers.get("Host") or "").strip()
        if not host:
            return False
        try:
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return False
            default_port = 443 if parsed.scheme == "https" else 80
            origin_port = parsed.port or default_port
            host_name, host_port = self._split_host(host, default_port)
            return parsed.hostname.lower() == host_name.lower() and origin_port == host_port
        except Exception:
            return False

    # ---------- 响应工具 ----------

    def _send_json(self, payload: Dict[str, Any], status: int = 200, headers: Optional[Dict[str, str]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _send_error_json(self, message: str, status: int = 400, **extra: Any) -> None:
        payload = {"ok": False, "error": message}
        payload.update(extra)
        self._send_json(payload, status)

    def _discard_body(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if 0 < length <= 2 * 1024 * 1024:
            try:
                self.rfile.read(length)
            except Exception:
                pass

    def _read_json(self) -> Optional[Dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求内容过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求内容不是有效的 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求内容必须是 JSON 对象")
        return data

    def _serve_static(self, rel_path: str) -> None:
        rel_path = unquote(rel_path).lstrip("/")
        if not rel_path:
            rel_path = "index.html"
        base = WEB_DIR.resolve()
        candidate = (base / rel_path).resolve()
        try:
            if os.path.commonpath([str(base), str(candidate)]) != str(base):
                self._send_error_json("禁止访问", 403)
                return
        except Exception:
            self._send_error_json("禁止访问", 403)
            return
        if not candidate.is_file():
            self._send_error_json("文件不存在", 404)
            return
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
            ".png": "image/png",
        }
        ctype = content_types.get(candidate.suffix.lower(), "application/octet-stream")
        data = candidate.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    # ---------- 认证接口 ----------

    def _handle_login(self) -> None:
        try:
            payload = self._read_json() or {}
        except ValueError as exc:
            self._send_error_json(str(exc), 400)
            return
        mgr = self.manager
        ip = self._client_ip()
        retry = mgr.login_limiter.retry_after(ip)
        if retry > 0:
            self._send_error_json(f"访问密钥错误次数过多，请 {retry} 秒后再试", 429, code="rate_limited", retry_after=retry)
            return
        key = str(payload.get("key") or "").strip()
        if not key:
            self._send_error_json("请输入访问密钥", 400, code="missing_key")
            return
        if not mgr.access_keys.verify(key):
            mgr.login_limiter.fail(ip)
            log_line(f"登录失败：访问密钥不正确（来源 {ip}）")
            self._send_error_json("访问密钥不正确", 401, code="invalid_key")
            return
        mgr.login_limiter.success(ip)
        token = mgr.sessions.create()
        log_line(f"登录成功（来源 {ip}）")
        self._send_json(
            {"ok": True, "authenticated": True, "expires_in": SESSION_TTL_SECONDS},
            200,
            {"Set-Cookie": self._cookie_header(token, SESSION_TTL_SECONDS)},
        )

    # ---------- 路由 ----------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path == "/api/auth/status":
                self._send_json({"ok": True, "authenticated": self._is_authenticated(), "app": APP_NAME, "version": APP_VERSION})
                return
            if path.startswith("/api/"):
                if not self._require_auth():
                    return
                if path == "/api/state":
                    self._send_json(self.manager.get_state())
                    return
                if path == "/api/settings":
                    self._send_json({"ok": True, "settings": self.manager.public_settings()})
                    return
                if path == "/api/autostart":
                    self._send_json({"ok": True, "autostart": self.manager.autostart_status()})
                    return
                if path == "/api/docker/status":
                    force = (query.get("force") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json({"ok": True, "docker": self.manager.docker_status(force=force)})
                    return
                if path == "/api/server/status":
                    force = (query.get("force") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json(self.manager.server_status(force=force))
                    return
                if path == "/api/server/logs":
                    lines = as_int((query.get("lines") or ["200"])[0], 200) or 200
                    keyword = (query.get("q") or [""])[0]
                    self._send_json(self.manager.server_logs(lines=lines, keyword=keyword))
                    return
                if path == "/api/server/docker/logs":
                    lines = as_int((query.get("lines") or ["200"])[0], 200) or 200
                    name = (query.get("name") or [""])[0]
                    self._send_json(self.manager.server_docker_logs(name=name, lines=lines))
                    return
                match = re.match(r"^/api/tunnels/([^/]+)/log$", path)
                if match:
                    lines = as_int((query.get("lines") or ["200"])[0], 200) or 200
                    self._send_json(self.manager.read_tunnel_log(unquote(match.group(1)), lines=lines))
                    return
                match = re.match(r"^/api/projects/([^/]+)/log$", path)
                if match:
                    lines = as_int((query.get("lines") or ["200"])[0], 200) or 200
                    self._send_json(self.manager.read_project_log(unquote(match.group(1)), lines=lines))
                    return
                if path == "/api/projects":
                    self._send_json({"ok": True, "projects": self.manager.list_projects()})
                    return
                if path == "/api/tunnels":
                    with self.manager.lock:
                        tunnels = list(self.manager.tunnels)
                    all_procs = self.manager.list_frpc_processes(fresh=True)
                    self._send_json({"ok": True, "tunnels": [self.manager.tunnel_status(t, all_procs) for t in tunnels]})
                    return
                self._send_error_json("接口不存在", 404)
                return
            self._serve_static("index.html" if path == "/" else path.lstrip("/"))
        except Exception as exc:
            log_line(f"GET {self.path} 失败: {exc!r}")
            self._send_error_json(f"服务器内部错误：{exc}", 500)

    def do_POST(self) -> None:  # noqa: N802
        self._handle_write("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_write("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_write("DELETE")

    def _handle_write(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            if not self._check_origin():
                self._send_error_json("跨站请求被拒绝", 403, code="bad_origin")
                return
            mgr = self.manager
            if method == "POST" and path == "/api/auth/login":
                self._handle_login()
                return
            if method == "POST" and path == "/api/auth/logout":
                self._discard_body()
                mgr.sessions.revoke(self._session_token())
                self._send_json({"ok": True, "message": "已退出登录"}, 200, {"Set-Cookie": self._clear_cookie_header()})
                return
            if not self._is_authenticated():
                # 未登录时也要读完请求体，避免 Windows 关闭带未读数据的连接产生 RST
                self._discard_body()
                self._require_auth()
                return
            try:
                payload = self._read_json() or {}
            except ValueError as exc:
                self._send_error_json(str(exc), 400)
                return

            if method == "POST" and path == "/api/auth/key":
                ok, message = mgr.access_keys.update(payload.get("new_key"))
                if ok:
                    mgr.sessions.revoke_others(keep=self._session_token())
                    self._send_json({"ok": True, "message": "访问密钥已更新，其他设备需使用新密钥重新登录"})
                else:
                    self._send_error_json(message, 400)
                return
            if method == "POST" and path == "/api/docker/start":
                res = mgr.ensure_docker()
                self._send_json(res, 200 if res.get("ok") else 400)
                return

            if method == "POST" and path == "/api/tunnels":
                res = mgr.create_tunnel(payload)
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            match = re.match(r"^/api/tunnels/([^/]+)/(start|stop|restart|autostart)$", path)
            if method == "POST" and match:
                tunnel_id = unquote(match.group(1))
                action = match.group(2)
                if action == "start":
                    res = mgr.start_tunnel(tunnel_id)
                elif action == "stop":
                    res = mgr.stop_tunnel(tunnel_id)
                elif action == "restart":
                    res = mgr.restart_tunnel(tunnel_id)
                else:
                    res = mgr.set_autostart(tunnel_id, as_bool(payload.get("enabled"), False))
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            match = re.match(r"^/api/tunnels/([^/]+)$", path)
            if match and method == "PUT":
                res = mgr.update_tunnel(unquote(match.group(1)), payload)
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if match and method == "DELETE":
                res = mgr.delete_tunnel(unquote(match.group(1)))
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if method == "POST" and path == "/api/projects":
                res = mgr.create_project(payload)
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            match = re.match(r"^/api/projects/([^/]+)/(start|stop|restart|autostart)$", path)
            if method == "POST" and match:
                project_id = unquote(match.group(1))
                action = match.group(2)
                if action == "start":
                    res = mgr.start_project(project_id)
                elif action == "stop":
                    res = mgr.stop_project(project_id)
                elif action == "restart":
                    res = mgr.restart_project(project_id)
                else:
                    res = mgr.set_project_autostart(project_id, as_bool(payload.get("enabled"), False))
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            match = re.match(r"^/api/projects/([^/]+)$", path)
            if match and method == "PUT":
                res = mgr.update_project(unquote(match.group(1)), payload)
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if match and method == "DELETE":
                res = mgr.delete_project(unquote(match.group(1)))
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if method == "POST" and path == "/api/bulk":
                res = mgr.bulk_action(str(payload.get("action") or ""))
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if method == "PUT" and path == "/api/settings":
                res = mgr.update_settings(payload)
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if method == "POST" and path == "/api/autostart":
                enabled = as_bool(payload.get("enabled"), False)
                res = mgr.install_autostart() if enabled else mgr.remove_autostart()
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            if method == "POST" and path == "/api/server/test":
                res = mgr.server_selftest(payload)
                self._send_json(res, 200)
                return
            if method == "POST" and path == "/api/server/restart":
                res = mgr.server_restart()
                self._send_json(res, 200 if res.get("ok") else 400)
                return
            self._send_error_json("接口不存在", 404)
        except Exception as exc:
            log_line(f"{method} {self.path} 失败: {exc!r}")
            self._send_error_json(f"服务器内部错误：{exc}", 500)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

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


if __name__ == "__main__":
    raise SystemExit(main())
