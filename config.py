import os

GAMES_LIST = "/mnt/nas/Games/pc/games_exe_list.txt"
LUTRIS_DATABASE = os.path.join(os.path.expanduser('~'), '.local', 'share', 'lutris', 'pga.db')
LUTRIS_YML_DIR = os.path.join(os.path.expanduser('~'), '.config', 'lutris', 'games')
LUTRIS_GAME_DIR = os.path.join(os.path.expanduser('~'), 'games')

FETCH_COVER_ART = True
FETCH_BANNER_ART = True
DEFAULT_CATEGORY = "AAA"

API_KEY_FILE = "apikey.txt"
COVER_DIM = "600x900"
COVER_PATH = os.path.expanduser("~/.local/share/lutris/coverart/")
BANNER_DIM = "460x215"
BANNER_PATH = os.path.expanduser("~/.local/share/lutris/banners/")

USE_STEAM_OFFICIAL_ART = True

LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
