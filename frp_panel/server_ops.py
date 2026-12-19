"""服务器 frps / Docker 观测、日志、重启与链路测通。"""

from __future__ import annotations

import concurrent.futures
import hmac
import json
import os
import re
import shlex
import shutil
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .constants import _paramiko
from .models import SETTINGS_EDITABLE, public_endpoint
from .toml_codec import toml_loads
from .utils import as_bool, as_int, log_line, now_iso, unprotect_secret


class ServerOpsMixin:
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
            return {"ok": False, "code": "no_paramiko", "message": "尚未安装 paramiko，无法观测服务器。请双击 scripts/install_deps.bat 安装依赖后重启面板。"}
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
                "运行 scripts/install_deps.bat 安装 paramiko 并重启面板后，可进一步校验 frps 服务、监听端口与配置一致性",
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
