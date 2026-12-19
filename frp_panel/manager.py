"""核心管理器：配置、隧道生命周期、守护线程与整体状态。"""

from __future__ import annotations

import concurrent.futures
import hmac
import http.client
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .auth import AccessKeyStore, LoginLimiter, SessionStore
from .constants import (
    APP_NAME,
    APP_VERSION,
    BASE_DIR,
    DEFAULT_PANEL_PORT,
    DEFAULT_SERVER_PORT,
    LOG_ERROR_FRESH_SECONDS,
    STARTUP_FILE_NAME,
    WEB_DIR,
    _paramiko,
)
from .docker_env import DockerMixin
from .models import (
    NAME_RE,
    SETTINGS_EDITABLE,
    TUNNEL_TYPES,
    default_settings,
    normalize_tunnel,
    public_endpoint,
    validate_tunnel,
)
from .projects import ProjectMixin
from .server_ops import ServerOpsMixin
from .toml_codec import toml_loads, toml_quote
from .utils import (
    _atomic_write_text,
    _extract_config_arg,
    _kill_pid,
    _parse_log_timestamp,
    _short_socket_error,
    _tail_text,
    as_bool,
    as_int,
    log_line,
    normalize_path,
    now_iso,
    protect_secret,
    same_path,
    set_log_file,
    unprotect_secret,
)


class Manager(DockerMixin, ProjectMixin, ServerOpsMixin):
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
        set_log_file(self.manager_log)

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
        self._project_process_cache: Dict[str, Any] = {"timestamp": 0.0, "data": {}}
        self._project_process_lock = threading.Lock()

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
        script = BASE_DIR / "frp_manager.py"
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

    def shutdown(self) -> None:
        self._stop_event.set()
