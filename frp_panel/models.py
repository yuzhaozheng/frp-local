"""默认设置、隧道与本机项目模型校验。"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .constants import (
    DEFAULT_FRP_DIR_POSIX,
    DEFAULT_PANEL_PORT,
    DEFAULT_SERVER_ADDR,
    DEFAULT_SERVER_PORT,
)
from .utils import as_bool, as_int, now_iso, parse_list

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
