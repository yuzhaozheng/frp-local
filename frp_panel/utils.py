"""通用工具：日志、类型转换、路径、DPAPI、进程与文件操作。"""

from __future__ import annotations

import base64
import datetime as _dt
import os
import re
import signal
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, List, Optional

_LOG_LOCK = threading.Lock()


_LOG_FILE: Optional[Path] = None


def set_log_file(path: Path) -> None:
    """设置管理面板日志文件路径。"""
    global _LOG_FILE
    _LOG_FILE = Path(path)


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
