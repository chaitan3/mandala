import os

GAMES_LIST = "/mnt/nas/Games/pc/games_exe_list.txt"
LUTRIS_DATABASE = os.path.join(os.path.expanduser('~'), '.local', 'share', 'lutris', 'pga.db')
LUTRIS_YML_DIR = os.path.join(os.path.expanduser('~'), '.config', 'lutris', 'games')
LUTRIS_GAME_DIR = os.path.join(os.path.expanduser('~'), 'games')

# Steam installation root (library folders are discovered via libraryfolders.vdf)
STEAM_ROOT = os.path.expanduser("~/.local/share/Steam")
STEAM_ENABLED = True
# Separate SQLite file for Steam overrides (e.g. completed_at), kept in the same
# directory as the Lutris database so it backs up/travels with it.
STEAM_EXTRA_DB = os.path.join(os.path.dirname(LUTRIS_DATABASE), "steam.db")
# Cache for downloaded Steam cover/banner art, mirroring the appcache/librarycache layout.
STEAM_CACHE_DIR = os.path.join(os.path.dirname(STEAM_EXTRA_DB), "steamcache")

# Emulator ROMs root: one subfolder per console (ps2, ps3, switch, ...), each
# holding one file or one folder per game.
EMULATOR_ROOT = "/mnt/nas/Games/emulators"
EMULATOR_ENABLED = True
# Separate SQLite file for emulator overrides (completed_at, cached sizes), kept
# in the same directory as the Lutris/Steam databases.
EMULATOR_DB = os.path.join(os.path.dirname(LUTRIS_DATABASE), "emulators.db")
# Cache for downloaded emulator cover/banner art.
EMULATOR_CACHE_DIR = os.path.join(os.path.dirname(EMULATOR_DB), "emulatorcache")

FETCH_COVER_ART = True
FETCH_BANNER_ART = True
DEFAULT_CATEGORY = "AAA"

API_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apikey.txt")
COVER_DIM = "600x900"
COVER_PATH = os.path.expanduser("~/.local/share/lutris/coverart/")
BANNER_DIM = "460x215"
BANNER_PATH = os.path.expanduser("~/.local/share/lutris/banners/")

USE_STEAM_OFFICIAL_ART = True

# How long the merged Lutris+Steam+emulator list is reused before a background
# refresh is triggered (seconds). Writes made by the app invalidate immediately.
LIBRARY_CACHE_TTL = 10 * 60
# Background rebuild interval (seconds); should be >= LIBRARY_CACHE_TTL so it
# doesn't rebuild a still-fresh cache. Set to 0 to disable the periodic refresh.
# 6 hours: the periodic pass is a backstop, while active use still refreshes via
# the 10-minute TTL stale-while-revalidate.
LIBRARY_REFRESH_INTERVAL = 6 * 60 * 60

LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
