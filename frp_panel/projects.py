"""本机项目管理：持久化、状态、启停、日志与自启开关。"""

from __future__ import annotations

import concurrent.futures
import json
import os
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
