"""FRP 隧道控制台核心包。

保留统一导出，供根目录 `frp_manager.py` 兼容入口和测试使用。
"""

from .auth import AccessKeyStore, LoginLimiter, SessionStore
from .cli import _safe_open, main, port_in_use
from .constants import (
    ACCESS_KEY_MAX_LENGTH,
    ACCESS_KEY_MIN_LENGTH,
    APP_NAME,
    APP_VERSION,
    BASE_DIR,
    DEFAULT_FRP_DIR_POSIX,
    DEFAULT_PANEL_PORT,
    DEFAULT_SERVER_ADDR,
    DEFAULT_SERVER_PORT,
    DOCKER_POLL_INTERVAL,
    DOCKER_PROBE_TIMEOUT,
    DOCKER_START_TIMEOUT,
    DOCKER_STATUS_CACHE_SECONDS,
    LOG_ERROR_FRESH_SECONDS,
    LOGIN_FAILURE_WINDOW,
    LOGIN_MAX_FAILURES,
    PBKDF2_ITERATIONS,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    STARTUP_FILE_NAME,
    WEB_DIR,
    _paramiko,
    _tomllib,
)
from .docker_env import DockerMixin
from .http_server import FrpHTTPServer, Handler
from .manager import Manager
from .models import (
    HOST_RE,
    NAME_RE,
    SETTINGS_EDITABLE,
    TUNNEL_TYPES,
    default_settings,
    normalize_project,
    normalize_tunnel,
    public_endpoint,
    validate_project,
    validate_tunnel,
)
from .projects import ProjectMixin
from .server_ops import ServerOpsMixin
from .toml_codec import _parse_toml_value, _split_toml_items, _strip_toml_comment, toml_loads, toml_quote
from .utils import (
    _LOG_LOCK,
    _atomic_write_text,
    _dpapi_crypt,
    _extract_config_arg,
    _kill_pid,
    _kill_process_tree,
    _parse_log_timestamp,
    _pid_alive,
    _short_socket_error,
    _tail_text,
    as_bool,
    as_int,
    log_line,
    normalize_path,
    now_iso,
    parse_list,
    protect_secret,
    same_path,
    set_log_file,
    unprotect_secret,
)

__all__ = [
    "APP_NAME", "APP_VERSION", "BASE_DIR", "WEB_DIR", "DEFAULT_PANEL_PORT",
    "DEFAULT_SERVER_ADDR", "DEFAULT_SERVER_PORT", "DEFAULT_FRP_DIR_POSIX",
    "STARTUP_FILE_NAME", "DOCKER_STATUS_CACHE_SECONDS", "DOCKER_PROBE_TIMEOUT",
    "DOCKER_START_TIMEOUT", "DOCKER_POLL_INTERVAL", "SESSION_COOKIE_NAME",
    "SESSION_TTL_SECONDS", "PBKDF2_ITERATIONS", "ACCESS_KEY_MIN_LENGTH",
    "ACCESS_KEY_MAX_LENGTH", "LOGIN_MAX_FAILURES", "LOGIN_FAILURE_WINDOW",
    "LOG_ERROR_FRESH_SECONDS", "log_line", "set_log_file", "now_iso", "as_bool",
    "as_int", "normalize_path", "same_path", "parse_list", "protect_secret",
    "unprotect_secret", "toml_loads", "toml_quote", "default_settings",
    "SETTINGS_EDITABLE", "TUNNEL_TYPES", "NAME_RE", "HOST_RE", "normalize_tunnel",
    "validate_tunnel", "normalize_project", "validate_project", "public_endpoint",
    "AccessKeyStore", "SessionStore", "LoginLimiter", "DockerMixin", "ProjectMixin",
    "ServerOpsMixin", "Manager", "FrpHTTPServer", "Handler", "port_in_use", "main",
    "_safe_open", "_paramiko", "_tomllib", "_parse_toml_value", "_strip_toml_comment",
    "_split_toml_items", "_short_socket_error", "_atomic_write_text", "_kill_process_tree",
    "_kill_pid", "_pid_alive", "_tail_text", "_extract_config_arg", "_parse_log_timestamp",
    "_LOG_LOCK", "_dpapi_crypt",
]
