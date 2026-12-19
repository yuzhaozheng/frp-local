"""访问密钥、登录会话与失败限速。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .constants import (
    ACCESS_KEY_MAX_LENGTH,
    ACCESS_KEY_MIN_LENGTH,
    LOGIN_FAILURE_WINDOW,
    LOGIN_MAX_FAILURES,
    PBKDF2_ITERATIONS,
    SESSION_TTL_SECONDS,
)
from .utils import _atomic_write_text, log_line, now_iso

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
