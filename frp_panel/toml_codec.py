"""TOML 读取（兼容旧版 Python）与生成工具。"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from .constants import _tomllib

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
