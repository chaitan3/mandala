import os

GAMES_LIST = "games.txt"
LUTRIS_DATABASE = os.path.join(os.path.expanduser('~'), '.local', 'share', 'lutris', 'pga.db')
LUTRIS_YML_DIR = os.path.join(os.path.expanduser('~'), '.config', 'lutris', 'games')
LUTRIS_GAME_DIR = os.path.join(os.path.expanduser('~'), 'games')

FETCH_COVER_ART = True
DEFAULT_CATEGORY = ""

API_KEY_FILE = "apikey.txt"
COVER_DIM = "600x900"
COVER_PATH = os.path.expanduser("~/.cache/lutris/coverart/")
