"""内置 HTTP 服务与 JSON API 路由。"""

from __future__ import annotations

import json
import os
import re
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from .constants import APP_NAME, APP_VERSION, SESSION_COOKIE_NAME, SESSION_TTL_SECONDS, WEB_DIR
from .manager import Manager
from .utils import as_bool, as_int, log_line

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
                self._discard_body()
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
