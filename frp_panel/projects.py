"""本机项目管理：持久化、状态、启停、日志与自启开关。"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import normalize_project, validate_project
from .utils import (
    _atomic_write_text,
    _kill_process_tree,
    _pid_alive,
    _tail_text,
    as_bool,
    as_int,
    log_line,
    now_iso,
)


PROJECT_PROCESS_CACHE_SECONDS = 4.0
PROJECT_PROCESS_QUERY_TIMEOUT = 8.0
_PATH_SUFFIXES = {
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".py", ".pyw", ".js", ".mjs",
    ".cjs", ".jar", ".sh", ".rb", ".php", ".pl", ".go",
}


def _split_command_line(command: str) -> List[str]:
    raw = str(command or "").strip()
    if not raw:
        return []
    try:
        parts = shlex.split(raw, posix=(os.name != "nt"))
    except ValueError:
        pattern = r"""("[^"]*"|'[^']*'|\S+)"""
        parts = [m[0] for m in re.findall(pattern, raw)]
    out: List[str] = []
    for part in parts:
        token = str(part).strip()
        if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
            token = token[1:-1]
        if token:
            out.append(token)
    return out


def _normalize_executable_name(token: str) -> str:
    raw = str(token or "").strip().strip("\"'")
    if not raw:
        return ""
    name = Path(raw.replace("\\", "/")).name.lower()
    for ext in (".exe", ".com", ".bat", ".cmd"):
        if name.endswith(ext):
            name = name[:-len(ext)]
            break
    if re.match(r"^(?:python(?:w)?|py(?:w)?|python3(?:\.\d+)*w?)$", name):
        return "python"
    if name == "nodejs":
        return "node"
    return name


def _resolve_command_path(token: str, work_dir: str = "") -> str:
    raw = str(token or "").strip().strip("\"'")
    if not raw:
        return ""
    raw = os.path.expandvars(os.path.expanduser(raw))
    path = Path(raw)
    if not path.is_absolute() and work_dir:
        path = Path(work_dir) / path
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except Exception:
        return os.path.normcase(raw)


def _looks_like_path_token(token: str) -> bool:
    raw = str(token or "").strip().strip("\"'")
    if not raw or raw.startswith("-"):
        return False
    if "\\" in raw or "/" in raw:
        return True
    return Path(raw).suffix.lower() in _PATH_SUFFIXES


def _command_matches_project(project: Dict[str, Any], proc: Dict[str, Any]) -> bool:
    """判断进程命令行是否对应项目配置的启动命令。"""
    configured = _split_command_line(str(project.get("command") or ""))
    if not configured:
        return False
    work_dir = str(project.get("work_dir") or "")
    actual_tokens = _split_command_line(str(proc.get("command_line") or ""))
    exe_path = str(proc.get("executable_path") or "")

    actual_paths = set()
    if exe_path:
        actual_paths.add(_resolve_command_path(exe_path, work_dir))
    for token in actual_tokens:
        if _looks_like_path_token(token):
            actual_paths.add(_resolve_command_path(token, work_dir))

    actual_basenames = set()
    for token in actual_tokens:
        if _looks_like_path_token(token) or token == actual_tokens[0]:
            name = Path(token.replace("\\", "/")).name.lower()
            if name:
                actual_basenames.add(name)
    if exe_path:
        name = Path(exe_path.replace("\\", "/")).name.lower()
        if name:
            actual_basenames.add(name)
    proc_name = str(proc.get("name") or "")
    if proc_name:
        name = Path(proc_name.replace("\\", "/")).name.lower()
        if name:
            actual_basenames.add(name)

    # 启动命令带有脚本/配置文件时，优先按这些强特征匹配；可兼容 python.exe 与 pythonw.exe 的差异。
    configured_paths = [
        token for token in configured[1:]
        if _looks_like_path_token(token) and not token.startswith("-")
    ]
    if configured_paths:
        for token in configured_paths:
            if _resolve_command_path(token, work_dir) in actual_paths:
                return True
            base = Path(token.replace("\\", "/")).name.lower()
            if base and base in actual_basenames:
                return True
        return False

    # 只有可执行程序时，按可执行路径或规范化后的程序名匹配。
    cfg_path = _resolve_command_path(configured[0], work_dir)
    if cfg_path and cfg_path in actual_paths:
        return True
    cfg_name = _normalize_executable_name(configured[0])
    actual_names = {_normalize_executable_name(name) for name in actual_basenames}
    return bool(cfg_name and cfg_name in actual_names)


class ProjectMixin:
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

    def _invalidate_project_process_cache(self) -> None:
        with self.lock:
            self._project_process_cache = {"timestamp": 0.0, "data": {}}

    def _project_process_snapshot(self, force: bool = False) -> Dict[int, List[Dict[str, Any]]]:
        now = time.time()
        with self.lock:
            cache = dict(self._project_process_cache)
            if not force and (now - float(cache.get("timestamp") or 0)) < PROJECT_PROCESS_CACHE_SECONDS:
                return cache.get("data") or {}
            ports = sorted({
                int(p["port"])
                for p in self.projects
                if isinstance(p.get("port"), int)
                and not isinstance(p.get("port"), bool)
                and 1 <= int(p["port"]) <= 65535
            })
        with self._project_process_lock:
            now = time.time()
            with self.lock:
                cache = dict(self._project_process_cache)
                if not force and (now - float(cache.get("timestamp") or 0)) < PROJECT_PROCESS_CACHE_SECONDS:
                    return cache.get("data") or {}
            data = self._discover_project_listeners(ports) if ports else {}
            with self.lock:
                self._project_process_cache = {"timestamp": time.time(), "data": data}
            return data

    def _discover_project_listeners(self, ports: List[int]) -> Dict[int, List[Dict[str, Any]]]:
        if not ports:
            return {}
        if os.name == "nt":
            return self._discover_project_listeners_windows(ports)
        return self._discover_project_listeners_posix(ports)

    @staticmethod
    def _discover_project_listeners_windows(ports: List[int]) -> Dict[int, List[Dict[str, Any]]]:
        port_set = {int(p) for p in ports}
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            netstat = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"],
                capture_output=True, text=True, encoding="oem", errors="replace",
                timeout=4, creationflags=creationflags,
            )
        except Exception:
            return {}
        listeners: List[Dict[str, int]] = []
        seen_pairs = set()
        for line in (netstat.stdout or "").splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[0].upper() != "TCP":
                continue
            if parts[3].upper() != "LISTENING" and parts[3] not in ("0.0.0.0:0", "[::]:0"):
                continue
            try:
                port = int(parts[1].rsplit(":", 1)[1])
            except Exception:
                continue
            pid = as_int(parts[4], 0) or 0
            if port not in port_set or pid <= 0 or (port, pid) in seen_pairs:
                continue
            seen_pairs.add((port, pid))
            listeners.append({"port": port, "pid": pid})
        if not listeners:
            return {}

        pids = sorted({item["pid"] for item in listeners})
        ids_arg = ",".join(str(pid) for pid in pids)
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            f"$ids=@({ids_arg});"
            "$filter=($ids | ForEach-Object { 'ProcessId=' + $_ }) -join ' OR ';"
            "$procs=Get-CimInstance Win32_Process -Filter $filter | Select-Object ProcessId,Name,ExecutablePath,CommandLine;"
            "@($procs | ForEach-Object {[pscustomobject]@{pid=[int]$_.ProcessId;name=[string]$_.Name;exe=[string]$_.ExecutablePath;cmdline=[string]$_.CommandLine}}) | ConvertTo-Json -Depth 3 -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=PROJECT_PROCESS_QUERY_TIMEOUT, creationflags=creationflags,
            )
        except Exception:
            return {}
        stdout = (proc.stdout or "").lstrip("\ufeff").strip()
        if not stdout:
            return {}
        try:
            data = json.loads(stdout)
        except Exception:
            return {}
        raw_processes = data if isinstance(data, list) else [data]
        by_pid: Dict[int, Dict[str, Any]] = {}
        for item in raw_processes:
            if not isinstance(item, dict):
                continue
            pid = as_int(item.get("pid"), 0) or 0
            if pid > 0:
                by_pid[pid] = {
                    "pid": pid,
                    "name": str(item.get("name") or ""),
                    "executable_path": str(item.get("exe") or ""),
                    "command_line": str(item.get("cmdline") or ""),
                }
        out: Dict[int, List[Dict[str, Any]]] = {}
        for item in listeners:
            port = item["port"]
            pid = item["pid"]
            info = dict(by_pid.get(pid) or {"pid": pid, "name": "", "executable_path": "", "command_line": ""})
            bucket = out.setdefault(port, [])
            if not any(existing.get("pid") == pid for existing in bucket):
                bucket.append(info)
        return out

    def _discover_project_listeners_posix(self, ports: List[int]) -> Dict[int, List[Dict[str, Any]]]:
        port_set = {int(p) for p in ports}
        found: Dict[int, List[int]] = {}

        def add(port: int, pid: int) -> None:
            if port not in port_set or pid <= 0:
                return
            bucket = found.setdefault(port, [])
            if pid not in bucket:
                bucket.append(pid)

        ss_bin = shutil.which("ss")
        if ss_bin:
            try:
                proc = subprocess.run([ss_bin, "-ltnpH"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4)
                for line in (proc.stdout or "").splitlines():
                    parts = line.split()
                    if len(parts) < 5:
                        continue
                    try:
                        port = int(parts[3].rsplit(":", 1)[1])
                    except Exception:
                        continue
                    match = re.search(r"pid=(\d+)", line)
                    if match:
                        add(port, int(match.group(1)))
            except Exception:
                pass
        if not found:
            lsof_bin = shutil.which("lsof")
            if lsof_bin:
                for port in sorted(port_set):
                    try:
                        proc = subprocess.run(
                            [lsof_bin, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
                        )
                        for line in (proc.stdout or "").splitlines():
                            if line.startswith("p") and line[1:].isdigit():
                                add(port, int(line[1:]))
                    except Exception:
                        continue
        out: Dict[int, List[Dict[str, Any]]] = {}
        for port, pids in found.items():
            for pid in pids:
                info = self._posix_process_details(pid)
                if info:
                    out.setdefault(port, []).append(info)
        return out

    @staticmethod
    def _posix_process_details(pid: int) -> Optional[Dict[str, Any]]:
        exe = ""
        cmdline = ""
        try:
            exe = str(Path(f"/proc/{pid}/exe").resolve())
        except Exception:
            pass
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            parts = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
            if parts:
                cmdline = shlex.join(parts)
                if not exe:
                    exe = parts[0]
        except Exception:
            try:
                proc = subprocess.run(
                    ["ps", "-o", "command=", "-p", str(pid)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
                )
                cmdline = (proc.stdout or "").strip()
                tokens = _split_command_line(cmdline)
                if tokens and not exe:
                    exe = tokens[0]
            except Exception:
                pass
        if not exe and not cmdline:
            return None
        return {
            "pid": int(pid),
            "name": Path(exe.replace("\\", "/")).name if exe else "",
            "executable_path": exe,
            "command_line": cmdline,
        }

    def _adopted_project_process(
        self,
        project: Dict[str, Any],
        process_snapshot: Optional[Dict[int, List[Dict[str, Any]]]] = None,
    ) -> Optional[Dict[str, Any]]:
        port = project.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            return None
        snapshot = process_snapshot if isinstance(process_snapshot, dict) else self._project_process_snapshot()
        listeners = snapshot.get(port) or []
        if not listeners:
            return None
        tracked = set()
        with self.lock:
            for info in self._project_pids.values():
                pid = as_int(info.get("pid"), 0) or 0
                if pid > 0:
                    tracked.add(pid)
        own_pid = os.getpid()
        for proc in listeners:
            pid = as_int(proc.get("pid"), 0) or 0
            if pid <= 0 or pid == own_pid or pid in tracked:
                continue
            if _command_matches_project(project, proc):
                out = dict(proc)
                out["pid"] = pid
                return out
        return None

    def project_status(
        self,
        project: Dict[str, Any],
        docker_info: Optional[Dict[str, Any]] = None,
        process_snapshot: Optional[Dict[int, List[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        pid_info = self._project_pid_info(project["id"])
        port = project.get("port")
        valid_port = isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
        if valid_port:
            port_res = self.probe_tcp("127.0.0.1", port, timeout=0.5)
        else:
            port_res = {"ok": False, "detail": "未配置端口", "ms": None}
        port_ok = bool(port_res.get("ok"))
        adopted_info = None
        if pid_info is None and valid_port and port_ok:
            adopted_info = self._adopted_project_process(project, process_snapshot)
        requires_docker = bool(project.get("requires_docker"))
        if requires_docker and not isinstance(docker_info, dict):
            docker_info = self.docker_status()
        docker_ready = bool((docker_info or {}).get("ready"))
        managed = pid_info is not None or adopted_info is not None
        adopted = adopted_info is not None
        effective_pid = pid_info["pid"] if pid_info else (adopted_info.get("pid") if adopted_info else None)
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
            "pid": effective_pid,
            "managed": managed,
            "adopted": adopted,
            "external": external,
            "active": managed or external,
            "process_name": str((adopted_info or {}).get("name") or ""),
            "process_command": str((adopted_info or {}).get("command_line") or ""),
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
        if status.get("external"):
            status = self.project_status(project, process_snapshot=self._project_process_snapshot(force=True))
        if status.get("managed"):
            self._reset_project_attempt(project["id"])
            if status.get("adopted"):
                message = f"「{project['name']}」已由面板接管运行（PID {status['pid']}）"
            else:
                message = f"「{project['name']}」已在运行（PID {status['pid']}）"
            return {
                "ok": True, "message": message, "pid": status["pid"],
                "already_running": True, "adopted": bool(status.get("adopted")),
            }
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
        self._invalidate_project_process_cache()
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
        adopted = False
        if not pid_info:
            status = self.project_status(project, process_snapshot=self._project_process_snapshot(force=True))
            if status.get("adopted"):
                pid_info = {"pid": status["pid"], "started_at": "", "adopted": True}
                adopted = True
            else:
                with self.lock:
                    self._project_popen.pop(project["id"], None)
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
        self._invalidate_project_process_cache()
        if not quiet:
            suffix = "（已接管）" if adopted else ""
            log_line(f"停止项目 {project['name']} pid={pid}{suffix}")
        message = f"已停止「{project['name']}」" + ("（已接管进程）" if adopted else "")
        return {"ok": True, "message": message, "pids": [pid], "adopted": adopted}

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
            existing_copy = dict(existing)
            updated = normalize_project(payload, existing)
            updated["id"] = existing["id"]
            updated["created_at"] = existing.get("created_at") or now_iso()
            errors = validate_project(updated, self.projects)
            if errors:
                return {"ok": False, "error": "；".join(errors), "errors": errors}
        running_before = self._project_pid_info(existing_copy["id"]) is not None
        if not running_before:
            port = existing_copy.get("port")
            if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535:
                if self.probe_tcp("127.0.0.1", port, timeout=0.3).get("ok"):
                    running_before = self._adopted_project_process(
                        existing_copy, self._project_process_snapshot(force=True)
                    ) is not None
        should_restart = running_before and as_bool(payload.get("restart"), False)
        if should_restart:
            # 先用旧配置停止原进程，再保存新配置并重新启动，避免编辑命令后无法识别旧进程。
            stop_res = self.stop_project(project_id, manual=False, quiet=True)
            if not stop_res.get("ok"):
                return {"ok": False, "error": f"停止旧进程失败，未保存配置：{stop_res.get('error')}"}
        with self.lock:
            existing = self._find_project(project_id)
            if not existing:
                return {"ok": False, "error": f"未找到项目：{project_id}"}
            idx = self.projects.index(existing)
            self.projects[idx] = updated
            self._save_projects()
        log_line(f"更新项目 {updated['name']}")
        result: Dict[str, Any] = {"ok": True, "message": f"已保存「{updated['name']}」", "project": updated, "restart_required": bool(running_before)}
        if should_restart:
            res = self.start_project(updated["id"])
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
        status = self.project_status(project)
        if status.get("external"):
            status = self.project_status(project, process_snapshot=self._project_process_snapshot(force=True))
        if status.get("managed"):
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
        self._invalidate_project_process_cache()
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
