"""本机 Docker Desktop 发现、状态探测与前置启动。"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .constants import (
    DOCKER_POLL_INTERVAL,
    DOCKER_PROBE_TIMEOUT,
    DOCKER_START_TIMEOUT,
    DOCKER_STATUS_CACHE_SECONDS,
)
from .utils import log_line, now_iso


class DockerMixin:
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
