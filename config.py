import os

# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------
# Changing APP_NAME changes the folder our data lives in. Move existing data
# with:  python3 migrate_data.py --old-name <old> --new-name <new>
APP_NAME = "lutris-sync"

# ---------------------------------------------------------------------------
# External roots (the paths you may actually need to change)
# ---------------------------------------------------------------------------
HOME = os.path.expanduser("~")
GAMES_LIST = "/mnt/nas/Games/pc/games_exe_list.txt"
LUTRIS_ROOT = os.path.join(HOME, ".local", "share", "lutris")        # native Lutris data
LUTRIS_YML_DIR = os.path.join(HOME, ".config", "lutris", "games")    # native Lutris configs
STEAM_ROOT = os.path.join(HOME, ".local", "share", "Steam")          # Steam install root
EMULATOR_ROOT = "/mnt/nas/Games/emulators"                           # one folder per console

# ---------------------------------------------------------------------------
# Our own data (derived; no need to edit below this line)
# ---------------------------------------------------------------------------
DATA_HOME = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")
APP_DATA_DIR = os.path.join(DATA_HOME, APP_NAME)

API_KEY_FILE = os.path.join(APP_DATA_DIR, "apikey.txt")     # SteamGridDB key
STEAM_EXTRA_DB = os.path.join(APP_DATA_DIR, "steam.db")     # Steam completed_at overrides
STEAM_CACHE_DIR = os.path.join(APP_DATA_DIR, "steamcache")  # downloaded Steam art
EMULATOR_DB = os.path.join(APP_DATA_DIR, "emulators.db")    # emulator overrides + sizes
EMULATOR_CACHE_DIR = os.path.join(APP_DATA_DIR, "emulatorcache")  # downloaded emulator art

# Lutris-native paths, derived from LUTRIS_ROOT.
LUTRIS_DATABASE = os.path.join(LUTRIS_ROOT, "pga.db")
COVER_PATH = os.path.join(LUTRIS_ROOT, "coverart")
BANNER_PATH = os.path.join(LUTRIS_ROOT, "banners")

# ---------------------------------------------------------------------------
# Behaviour / tuning
# ---------------------------------------------------------------------------
FETCH_COVER_ART = True
FETCH_BANNER_ART = True
USE_STEAM_OFFICIAL_ART = True
DEFAULT_CATEGORY = "AAA"
COVER_DIM = "600x900"
BANNER_DIM = "460x215"

# Reuse the merged library for this long before refreshing it in the background
# (seconds). Writes made by the app invalidate immediately.
LIBRARY_CACHE_TTL = 10 * 60
# Periodic background rebuild (seconds); 0 disables. Backstop for idle periods.
LIBRARY_REFRESH_INTERVAL = 6 * 60 * 60

LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
