"""Application settings.

Everything is inferred from the XDG base directories; the handful of settings a
user actually cares about live in a small TOML file. The whole app store (DBs,
art caches, API key, this config) lives under ``$XDG_DATA_HOME/<APP_NAME>``;
Lutris's own files are read from Lutris's XDG locations.

Config file: ``$XDG_DATA_HOME/mandala/config.toml`` (see config.example.toml).
Missing file or keys fall back to the defaults below.
"""

import os
import re
import logging

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    tomllib = None

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Identity (internal)
# ---------------------------------------------------------------------------
APP_NAME = "mandala"

_DEFAULT_STEAM_ROOT = "~/.local/share/Steam"


def _xdg(env, default):
    return os.environ.get(env) or os.path.expanduser(default)


DATA_HOME = _xdg("XDG_DATA_HOME", "~/.local/share")
CONFIG_HOME = _xdg("XDG_CONFIG_HOME", "~/.config")

# ---------------------------------------------------------------------------
# Our store: DBs, art caches, API key and this config file
# ---------------------------------------------------------------------------
APP_DATA_DIR = os.path.join(DATA_HOME, APP_NAME)
CONFIG_FILE = os.path.join(APP_DATA_DIR, "config.toml")
STEAM_EXTRA_DB = os.path.join(APP_DATA_DIR, "steam.db")
STEAM_CACHE_DIR = os.path.join(APP_DATA_DIR, "steamcache")
LUTRIS_EXTRA_DB = os.path.join(APP_DATA_DIR, "lutris.db")
EMULATOR_DB = os.path.join(APP_DATA_DIR, "emulators.db")
METADATA_DB = os.path.join(APP_DATA_DIR, "metadata.db")
EMULATOR_CACHE_DIR = os.path.join(APP_DATA_DIR, "emulatorcache")

# ---------------------------------------------------------------------------
# Lutris-native files (owned by Lutris; inferred from XDG)
# ---------------------------------------------------------------------------
LUTRIS_ROOT = os.path.join(DATA_HOME, "lutris")
LUTRIS_DATABASE = os.path.join(LUTRIS_ROOT, "pga.db")
COVER_PATH = os.path.join(LUTRIS_ROOT, "coverart")
BANNER_PATH = os.path.join(LUTRIS_ROOT, "banners")
LUTRIS_YML_DIR = os.path.join(CONFIG_HOME, "lutris", "games")

# ---------------------------------------------------------------------------
# Fixed internals
# ---------------------------------------------------------------------------
COVER_DIM = "600x900"
BANNER_DIM = "460x215"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

_STEAM_CANDIDATES = (
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
    "~/snap/steam/common/.local/share/Steam",
)


def _detect_steam_root():
    for candidate in _STEAM_CANDIDATES:
        path = os.path.expanduser(candidate)
        if (os.path.isdir(os.path.join(path, "steamapps"))
                or os.path.isfile(os.path.join(path, "config", "libraryfolders.vdf"))):
            return path
    return os.path.expanduser(_DEFAULT_STEAM_ROOT)


def _load(path):
    if tomllib is None or not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        log.error("Cannot parse config %s: %s", path, exc)
        return {}


def _duration(value, default):
    """Accept seconds or a short string like '30s', '10m', '6h', '1d'."""
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        m = re.fullmatch(r"\s*(\d+)\s*([smhd]?)\s*", value.lower())
        if m:
            unit = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
            return int(m.group(1)) * unit
    return default


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_cfg = _load(CONFIG_FILE)

# ---------------------------------------------------------------------------
# User-facing settings
# ---------------------------------------------------------------------------
EMULATOR_ROOT = str(_cfg.get("emulator_root") or "")
STEAM_ROOT = str(_cfg.get("steam_root") or os.environ.get("STEAM_ROOT") or "") or _detect_steam_root()
GAMES_ROOT = str(_cfg.get("games_root") or "")
# Base URL of the arsa web endpoint used for the Play button. Empty disables it.
ARSA_URL = str(_cfg.get("arsa_url") or os.environ.get("ARSA_URL") or "").rstrip("/")
# Loopback arsa controller used by Mandala to request one-time launch grants.
# Defaults to arsa's standard --web-listen address; override only if it differs.
ARSA_CONTROLLER_URL = str(
    _cfg.get("arsa_controller_url")
    or os.environ.get("ARSA_CONTROLLER_URL")
    or "http://127.0.0.1:4792"
).rstrip("/")
# Shared with arsa (arsa creates this file when started with --web-control).
ARSA_CONTROLLER_TOKEN_FILE = os.path.expanduser(str(
    _cfg.get("arsa_controller_token_file")
    or os.environ.get("ARSA_CONTROLLER_TOKEN_FILE")
    or os.path.join(DATA_HOME, "arsa", "controller_token")
))

LUTRIS_ENABLED = bool(_cfg.get("lutris_enabled", True))
STEAM_ENABLED = bool(_cfg.get("steam_enabled", True))
EMULATOR_ENABLED = bool(_cfg.get("emulator_enabled", True))

STEAMGRIDDB_API_KEY = str(_cfg.get("api_key") or os.environ.get("STEAMGRIDDB_API_KEY") or "")

DEFAULT_CATEGORY = str(_cfg.get("default_category", "AAA"))

LIBRARY_CACHE_TTL = _duration(_cfg.get("cache_ttl", 10 * 60), 10 * 60)
LIBRARY_REFRESH_INTERVAL = _duration(_cfg.get("refresh_interval", 6 * 60 * 60), 6 * 60 * 60)

FETCH_COVER_ART = bool(_cfg.get("fetch_cover", True))
FETCH_BANNER_ART = bool(_cfg.get("fetch_banner", True))
USE_STEAM_OFFICIAL_ART = bool(_cfg.get("prefer_official_steam", True))

LOG_LEVEL = str(_cfg.get("log_level", "INFO")).upper()

# Authentication is enabled by default. On first start without a password,
# the app prompts for one (same as: python mandala.py --set-password).
# Set auth_enabled = false in config.toml to disable it.
AUTH_ENABLED = bool(_cfg.get("auth_enabled", True))
AUTH_PASSWORD_HASH = str(
    _cfg.get("auth_password_hash")
    or os.environ.get("MANDALA_PASSWORD_HASH")
    # Legacy name, kept for compatibility.
    or os.environ.get("LUTRIS_SYNC_PASSWORD_HASH")
    or ""
)
AUTH_SESSION_SECRET = str(_cfg.get("auth_session_secret") or "")
AUTH_SESSION_DAYS = _int(_cfg.get("auth_session_days", 90), 90)
AUTH_COOKIE_SECURE = str(_cfg.get("auth_cookie_secure", "auto")).lower()
AUTH_LOGIN_RATE_LIMIT = _int(_cfg.get("auth_login_rate_limit", 5), 5)

_CONFIG_TEMPLATE = (
    "# Mandala configuration (all keys optional).\n"
    "#\n"
    "# emulator_root = \"/path/to/emulators\"  # one folder per console\n"
    "# steam_root = \"\"                        # auto-detected when omitted\n"
    "# games_root = \"\"                        # base dir for Lutris game paths\n"
    "# arsa_url = \"\"                          # arsa web base URL for the Play button\n"
    "# arsa_controller_url = \"\"                # optional; default http://127.0.0.1:4792\n"
    "# arsa_controller_token_file = \"\"         # optional; default $XDG_DATA_HOME/arsa/controller_token\n"
    "# lutris_enabled = true\n"
    "# steam_enabled = true\n"
    "# emulator_enabled = true\n"
    "# api_key = \"\"                           # SteamGridDB key\n"
    "# default_category = \"AAA\"\n"
    "# cache_ttl = \"10m\"\n"
    "# refresh_interval = \"6h\"\n"
    "# fetch_cover = true\n"
    "# fetch_banner = true\n"
    "# prefer_official_steam = true\n"
    "# log_level = \"INFO\"\n"
    "# auth_enabled = true\n"
    "# auth_password_hash = \"\"                 # set on first start or with --set-password\n"
    "# auth_session_secret = \"\"                # auto-generated if omitted\n"
    "# auth_session_days = 90\n"
    "# auth_cookie_secure = \"auto\"             # auto | true | false\n"
    "# auth_login_rate_limit = 5                # attempts/minute per IP\n"
)


def _toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"%s"' % text


def write_config_value(key, value, path=None):
    """Set a top-level key in the config file, creating/editing it in place."""
    path = path or CONFIG_FILE
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    text = ""
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    elif _CONFIG_TEMPLATE:
        text = _CONFIG_TEMPLATE

    line = "%s = %s" % (key, _toml_value(value))
    pattern = r"(?m)^\s*%s\s*=" % re.escape(key)
    if re.search(pattern, text):
        text = re.sub(pattern + r".*$", line, text)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += line + "\n"

    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def write_api_key(value, path=None):
    """Persist the SteamGridDB key into the config file, creating it if needed."""
    return write_config_value("api_key", value, path)
