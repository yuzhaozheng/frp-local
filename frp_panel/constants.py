"""项目常量与可选依赖。"""

from __future__ import annotations

from pathlib import Path

APP_NAME = "FRP 隧道控制台"
APP_VERSION = "1.5.0"
PACKAGE_DIR = Path(__file__).resolve().parent
BASE_DIR = PACKAGE_DIR.parent
WEB_DIR = BASE_DIR / "web"
DEFAULT_PANEL_PORT = 18765
DEFAULT_SERVER_ADDR = "203.0.113.10"
DEFAULT_SERVER_PORT = 7000
DEFAULT_FRP_DIR_POSIX = str(BASE_DIR / "frp_runtime")
STARTUP_FILE_NAME = "FRP-Tunnel-Manager.vbs"

# 本机 Docker 前置条件
DOCKER_STATUS_CACHE_SECONDS = 10.0
DOCKER_PROBE_TIMEOUT = 4.0
DOCKER_START_TIMEOUT = 150.0
DOCKER_POLL_INTERVAL = 1.0

# 访问控制
SESSION_COOKIE_NAME = "frp_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
PBKDF2_ITERATIONS = 200_000
ACCESS_KEY_MIN_LENGTH = 6
ACCESS_KEY_MAX_LENGTH = 128
LOGIN_MAX_FAILURES = 8
LOGIN_FAILURE_WINDOW = 300
# frpc 日志里的连接错误只有在最近这段时间内才算“当前异常”，超过后视为历史错误已恢复
LOG_ERROR_FRESH_SECONDS = 60

try:  # Python 3.11+
    import tomllib as _tomllib  # type: ignore
except Exception:  # pragma: no cover - 兼容旧版 Python
    _tomllib = None

try:  # 可选依赖：仅服务器观测需要
    import paramiko as _paramiko  # type: ignore
except Exception:  # pragma: no cover
    _paramiko = None
