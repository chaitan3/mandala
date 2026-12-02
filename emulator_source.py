#!/usr/bin/env python3
"""Read emulator games from a ROM tree.

Layout::

    <EMULATOR_ROOT>/
        ps2/
            "BCE0002222 - Demon Souls.iso"   # single-file game
            "Shadow of the Colossus/"        # multi-file game folder
            "ps2-files/"                     # ignored
        switch/
            "Game.nsp"
        pc_ports/                            # ignored

Each immediate subfolder of the root is a console (used as the game's category).
Every top-level entry inside a console is a game: a file (single-file ROM) or a
folder (multi-file game). Names are often messy and may carry an ID prefix such
as ``BCE0002222 - Demon Souls``; the prefix is stripped from the display name.

Artwork has no official source, so SteamGridDB is used (by game name) and cached
locally. A sidecar SQLite file (``emulators.db``, next to ``steam.db``) stores
per-game overrides (``completed_at``, playtime, last played, extra categories)
and cached sizes.

The CLI lists the consoles found and the games in each console::

    python3 emulator_source.py
    python3 emulator_source.py --sizes --fetch-art
"""

import os
import re
import sys
import hashlib
import argparse
import json
import logging
import threading
import sqlite3

import settings
import cover_art

logger = logging.getLogger(__name__)

# Folders that hold non-game data; ignored at the root and inside each console.
# ``pc_ports`` plus any ``*_files`` / ``*-files`` folder (e.g. ``ps3_files``,
# ``switch-files``). The pattern requires a non-letter before "files" so a game
# name that merely ends in "files" (e.g. "profiles") is not ignored.
_IGNORED_DIR_NAMES = {"pc_ports"}
_IGNORED_DIR_RE = re.compile(r"(?:^|[^a-z])files$", re.IGNORECASE)


def setup_logging(verbose=True):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format=settings.LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def emulator_available(root=None):
    """Whether an emulator ROM tree appears to exist."""
    root = root or settings.EMULATOR_ROOT
    return bool(root) and os.path.isdir(root)


def _is_ignored_dir(name):
    low = name.lower()
    return low in _IGNORED_DIR_NAMES or bool(_IGNORED_DIR_RE.search(low))


# --- Console naming --------------------------------------------------------

# Console folder name (lower-cased) -> friendly display name.
_CONSOLE_ALIASES = {
    "ps1": "PS1", "psx": "PS1", "psone": "PS1", "playstation": "PS1",
    "ps2": "PS2", "playstation2": "PS2",
    "ps3": "PS3", "playstation3": "PS3",
    "ps4": "PS4", "playstation4": "PS4",
    "ps5": "PS5", "playstation5": "PS5",
    "psp": "PSP",
    "psvita": "PS Vita", "vita": "PS Vita",
    "nes": "NES", "famicom": "NES",
    "snes": "SNES", "sfc": "SNES", "superfamicom": "SNES",
    "n64": "N64",
    "gb": "Game Boy", "gbc": "Game Boy Color", "gba": "GBA",
    "nds": "NDS", "ds": "NDS", "3ds": "3DS",
    "gc": "GameCube", "ngc": "GameCube", "gamecube": "GameCube",
    "wii": "Wii", "wiiu": "Wii U",
    "switch": "Switch", "ns": "Switch", "nswitch": "Switch",
    "switch2": "Switch 2", "switch_2": "Switch 2", "switch-2": "Switch 2",
    "ns2": "Switch 2", "nswitch2": "Switch 2",
    "genesis": "Genesis", "megadrive": "Genesis", "md": "Genesis",
    "saturn": "Saturn",
    "dreamcast": "Dreamcast", "dc": "Dreamcast",
    "xbox": "Xbox", "xbox360": "Xbox 360", "x360": "Xbox 360",
    "arcade": "Arcade", "mame": "Arcade", "fba": "Arcade",
    "atari2600": "Atari 2600", "atari7800": "Atari 7800",
    "neogeo": "Neo Geo", "ngp": "Neo Geo Pocket",
    "wonderswan": "WonderSwan", "ws": "WonderSwan",
    "msx": "MSX", "amiga": "Amiga", "c64": "C64", "dos": "DOS",
}

_SMALL_WORDS = {"of", "the", "and", "a", "an", "in", "on", "for", "at", "to"}
_ACRONYMS = {
    "aaa", "vr", "rpg", "jrpg", "mmo", "rts", "fps", "pc", "ps1", "ps2", "ps3",
    "ps4", "ps5", "psp", "nes", "snes", "n64", "gb", "gbc", "gba", "nds", "3ds",
    "gc", "ngc", "wii", "wiiu", "dc", "md", "sms", "msx", "c64", "ngp", "ws",
}


def _title_case(name):
    words = re.split(r"\s+", name.strip())
    out = []
    for idx, word in enumerate(words):
        if not word:
            continue
        low = word.lower()
        if idx > 0 and low in _SMALL_WORDS:
            out.append(low)
        elif (len(word) <= 3 and word.isalpha() and word.upper() == word) or low in _ACRONYMS:
            out.append(word.upper())
        else:
            out.append(word[0].upper() + word[1:].lower())
    return " ".join(out)


def console_display_name(folder):
    """Return a friendly console name for a console folder."""
    low = folder.strip().lower()
    if low in _CONSOLE_ALIASES:
        return _CONSOLE_ALIASES[low]
    return _title_case(folder) or folder


# --- Game naming / keys ----------------------------------------------------

# A leading serial/game ID such as "BCES01175", "BCUS98111", "SLUS-12345",
# "NPUA80637" or "CUSA00001", followed by a separator and the title. Uppercase
# only so mixed-case titles (e.g. "Uncharted.PS3-DUPLEX") are not mistaken for
# an ID.
_SERIAL_PREFIX_RE = re.compile(
    r"^([A-Z]{2,5}[-_]?\d{2,}(?:\.\d+)?)\s*[-_.\s]+\s*(.+)$"
)

# A standalone serial code (e.g. "NPUA80637"), used to drop codes embedded in
# scene-style names.
_SERIAL_CODE_RE = re.compile(r"^[A-Z]{2,5}[-_]?\d{3,}(?:\.\d+)?$")

# A leading numeric dump ID such as "0451 - Pokemon Y" (4-digit, zero-padded).
_NUMERIC_PREFIX_RE = re.compile(r"^\d{4}\s*[-_.]\s*(.+)$")

# Website/source noise such as "_Ziperto.com" or "www.example.org".
_URL_NOISE_RE = re.compile(
    r"(?:^|[\s_\-.])(?:www\.)?[A-Za-z0-9][A-Za-z0-9\-]*"
    r"\.(?:com|net|org|io|info|me|co|tv|xyz|ru|to|cc)\b\S*",
    re.IGNORECASE,
)

# Version/build strings such as "v350947+1.4.1-350947" or "1.0.3".
_VERSION_RE = re.compile(r"\bv?\d+(?:[.+\-]\d+){1,}[a-z]?\b", re.IGNORECASE)

# Trailing scene-release group, e.g. "VR-VRP" -> "VR" or "Game-CODEX" -> "Game".
_SCENE_GROUP_RE = re.compile(r"-[A-Z0-9]{3,12}$")

# Tokens that mark a parenthetical tag as region/version noise rather than part
# of the title (so "(USA)", "(En,Fr,De)", "(Rev 1)", "(v1.1)" are dropped, while
# "(Disc 1)" is kept).
_NOISE_WORDS = {
    "usa", "europe", "japan", "world", "asia", "korea", "china", "australia",
    "en", "fr", "de", "es", "it", "nl", "pt", "sv", "no", "da", "fi", "pl",
    "ru", "zh", "ko", "ja", "eng", "fra", "ger", "spa", "ita", "multi",
    "beta", "proto", "prototype", "demo", "unl", "unlicensed", "sample",
    "kiosk", "promo", "virtual console", "vc", "ntsc", "pal",
    # Content/pack descriptors, e.g. "(Inc Lang Packs)".
    "inc", "lang", "language", "pack", "packs", "bonus", "extra", "extras",
    "dlc", "addon", "add-on", "update", "patch", "content", "contents",
    "bundle",
}

# Platform tags are only dropped when joined to a scene group (e.g.
# "PS3-DUPLEX"), never on their own, so titles like "Mario Kart Wii" or
# "Mario Party DS" survive.
_PLATFORM_TOKENS = {
    "ps1", "ps2", "ps3", "ps4", "ps5", "psx", "psp", "psn", "psvita", "vita",
    "nes", "snes", "n64", "gb", "gbc", "gba", "nds", "ds", "3ds", "gc", "ngc",
    "wii", "wiiu", "switch", "xbox", "x360", "xbox360", "xone", "pc", "mac",
}

# Region / release / scene tokens that are safe to drop as standalone words.
_RELEASE_TOKENS = {
    "ntsc", "pal", "usa", "eur", "eu", "jap", "jp", "asia", "korea", "multi",
    "eng", "fra", "ger", "spa", "ita", "nld", "rus", "repack", "proper", "rip",
    "readnfo", "nfo", "dirfix", "internal", "unrated", "cracked", "bluray",
    "duplex", "psn",
    # ROM/dump markers and container formats.
    "decrypted", "descrypted", "encrypted", "trimmed", "patched",
    "3ds", "nds", "cia", "cci", "xci", "nsp", "nca", "wbfs", "rvz", "gcm",
}


def _is_noise_tag(content):
    lower = content.strip().lower()
    if not lower:
        return False
    if re.fullmatch(r"rev\s*\d+[a-z]?", lower):
        return True
    if re.fullmatch(r"v?\d+(\.\d+)*", lower):
        return True
    parts = [p for p in re.split(r"[,\s]+", lower) if p]
    return bool(parts) and all(p in _NOISE_WORDS for p in parts)


def _strip_release_tags(name):
    """Drop platform/release/scene tokens from a space-separated ROM name."""
    out = []
    for idx, token in enumerate(name.split()):
        if idx > 0:
            low = token.lower()
            if low in _RELEASE_TOKENS or _SERIAL_CODE_RE.match(token):
                continue
            if "-" in token:
                head = token.split("-", 1)[0].lower()
                if head in _PLATFORM_TOKENS or head in _RELEASE_TOKENS:
                    continue
        out.append(token)
    return " ".join(out)


def _truncate_unmatched_paren(name):
    """Drop a trailing unmatched ``(...`` group (e.g. ``(USA (Rev 1) Decrypted``)."""
    depth = 0
    start = None
    for i, ch in enumerate(name):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                start = None
    if depth > 0 and start is not None:
        return name[:start]
    return name


def _move_article_to_front(name):
    """Turn "Ocarina of Time, The" into "The Ocarina of Time"."""
    match = re.match(r"^(.*?),\s*(The|A|An)$", name, re.IGNORECASE)
    if match:
        return f"{match.group(2)} {match.group(1)}"
    return name


def _strip_leading_id(name):
    """Drop a leading serial or numeric dump ID, returning the title part."""
    match = _SERIAL_PREFIX_RE.match(name)
    if match:
        return match.group(2)
    match = _NUMERIC_PREFIX_RE.match(name)
    if match:
        number = int(name[:4])
        # Don't treat plausible years (e.g. "1942 - ...") as dump IDs.
        if not (1900 <= number <= 2099):
            return match.group(1)
    return name


def clean_game_name(raw, is_dir):
    """Derive a display name from a messy ROM file/folder name.

    Handles leading text/numeric IDs (``BCES01175-[Title]``,
    ``BCUS98111_Title``, ``SLUS-12345 - Title``, ``0451 - Pokemon Y``),
    bracketed/region/language tags, dotted/underscored names, scene-release
    tokens and website suffixes.
    """
    name = raw if is_dir else os.path.splitext(raw)[0]

    # Website/source noise such as "_Ziperto.com".
    name = _URL_NOISE_RE.sub(" ", name)

    # Leading dump ID -> keep only the title part.
    name = _strip_leading_id(name)

    # Drop a trailing unmatched "(... " before stripping balanced noise tags.
    name = _truncate_unmatched_paren(name)

    # A remainder that is entirely "[Title]" -> use the title.
    match = re.match(r"^\s*\[([^\]]+)\]\s*$", name)
    if match:
        name = match.group(1)

    # Drop remaining bracketed tags and region/version/language noise.
    name = re.sub(r"\[[^\]]*\]", " ", name)
    name = re.sub(r"\(([^)]*)\)", lambda m: " " if _is_noise_tag(m.group(1)) else m.group(0), name)

    # Version/build strings such as "v350947+1.4.1-350947".
    name = _VERSION_RE.sub(" ", name)

    # A hyphen used as a separator ("Batman- Arkham" -> "Batman Arkham").
    name = re.sub(r"(?<=\w)-\s+", " ", name)

    # Scene names use '.' and '_' as word separators.
    name = name.replace("_", " ").replace(".", " ")

    name = _strip_release_tags(name)
    # Trailing scene-release group, e.g. "VR-VRP" -> "VR".
    name = _SCENE_GROUP_RE.sub("", name)
    name = re.sub(r"\s+", " ", name).strip()
    name = re.sub(r"^[\s\-–—:|]+|[\s\-–—:|]+$", "", name)
    name = _move_article_to_front(name)
    return name or raw


def art_search_name(name):
    """Strip region/revision tags before querying SteamGridDB."""
    s = re.sub(r"\([^)]*\)", " ", name)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or name


def _slugify(s):
    s = re.sub(r"[^0-9A-Za-z]+", "-", s).strip("-").lower()
    return re.sub(r"-+", "-", s) or "game"


def _game_key(rel_path):
    """Stable, URL-safe, unique key for a game (relative path + short hash)."""
    digest = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:8]
    return f"{_slugify(rel_path)}-{digest}"


# --- Discovery -------------------------------------------------------------

def list_consoles(root=None):
    """Return the console folder names (immediate subdirectories of the root)."""
    root = root or settings.EMULATOR_ROOT
    if not os.path.isdir(root):
        return []
    consoles = []
    for entry in sorted(os.listdir(root), key=str.lower):
        if entry.startswith("."):
            continue
        path = os.path.join(root, entry)
        if not os.path.isdir(path) or _is_ignored_dir(entry):
            continue
        consoles.append(entry)
    return consoles


def iter_console_entries(console_dir):
    """Yield ``(name, path, is_dir)`` for each game entry in a console folder."""
    try:
        names = sorted(os.listdir(console_dir), key=str.lower)
    except OSError as exc:  # noqa: BLE001
        logger.warning("Cannot read %s: %s", console_dir, exc)
        return
    for entry in names:
        if entry.startswith("."):
            continue
        path = os.path.join(console_dir, entry)
        is_dir = os.path.isdir(path)
        if is_dir and _is_ignored_dir(entry):
            continue
        if not is_dir and not os.path.isfile(path):
            continue
        yield entry, path, is_dir


def list_games(root=None, readonly=False):
    """Return normalized game records from every console folder.

    The console is the base category; extra categories come from the sidecar.
    With ``readonly=True`` the sidecar database is only read (never created or
    written), which is what the CLI's dry-run mode uses.
    """
    root = root or settings.EMULATOR_ROOT
    completed = get_completed_map(readonly=readonly)
    sizes = get_size_map(readonly=readonly)
    playtimes = get_playtime_map(readonly=readonly)
    lastplayed = get_lastplayed_map(readonly=readonly)
    extra_categories = get_categories_map(readonly=readonly)
    out = []
    for console in list_consoles(root):
        console_dir = os.path.join(root, console)
        display = console_display_name(console)
        for entry, path, is_dir in iter_console_entries(console_dir):
            rel_path = f"{console}/{entry}"
            key = _game_key(rel_path)
            categories = []
            for category in [display] + extra_categories.get(key, []):
                if category and category not in categories:
                    categories.append(category)
            out.append({
                "source": "emulator",
                "key": key,
                "name": clean_game_name(entry, is_dir),
                "raw_name": entry,
                "console": display,
                "console_dir": console,
                "platform": display,
                "categories": categories,
                "path": path,
                "rel_path": rel_path,
                "is_dir": is_dir,
                "size_bytes": sizes.get(key),
                "lastplayed": lastplayed.get(key),
                "playtime": playtimes.get(key),
                "completed_at": completed.get(key),
                "installed": True,
            })
    out.sort(key=lambda g: ((g.get("console") or "").lower(),
                            (g.get("name") or "").lower()))
    return out


# --- Sizes -----------------------------------------------------------------

def compute_size(path):
    """Return the size in bytes of a file or folder (recursive), or None."""
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return None
    total = 0
    for base, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


_inflight_size = set()


def ensure_size_async(key, path):
    """Compute and cache a game size in the background (deduplicated)."""
    if key in _inflight_size:
        return
    _inflight_size.add(key)

    def worker():
        try:
            size = compute_size(path)
            if size is not None:
                set_size(key, size)
        except Exception:  # noqa: BLE001
            logger.warning("Failed to compute size for %s", path)
        finally:
            _inflight_size.discard(key)

    threading.Thread(target=worker, daemon=True).start()


# --- Artwork (SteamGridDB by name, cached locally) --------------------------

def emulator_cache_path(key, kind):
    """Path for a cached emulator asset (cover/banner)."""
    base = os.path.join(settings.EMULATOR_CACHE_DIR, str(key))
    filename = "library_600x900.jpg" if kind == "cover" else "header.jpg"
    return os.path.join(base, filename)


def find_emulator_art(key, kind):
    """Return a path to cached emulator art, or None."""
    path = emulator_cache_path(key, kind)
    return path if os.path.isfile(path) else None


def fetch_emulator_art(key, name, kind, auth=None, force=False):
    """Download one emulator asset (cover/banner) via SteamGridDB."""
    if find_emulator_art(key, kind) and not force:
        return True
    if auth is None:
        auth = cover_art.get_api_key()
    if not auth:
        logger.warning('No SteamGridDB API key; cannot fetch %s art for "%s"', kind, name)
        return False
    filepath = emulator_cache_path(key, kind)
    asset_type = "Cover" if kind == "cover" else "Banner"
    try:
        ok = cover_art.download_sgdb_asset(
            name, asset_type, filepath, auth, search_name=art_search_name(name),
            force=force)
    except Exception as exc:  # noqa: BLE001
        logger.warning('Failed to fetch %s art for "%s": %s', asset_type, name, exc)
        return False
    if not ok:
        logger.info('No %s art available for "%s"', asset_type, name)
    return ok


def refresh_art(key, name):
    """Force-refresh an emulator game's cover and banner using its display name."""
    auth = cover_art.get_api_key()
    results = {"cover": False, "banner": False}
    if not auth:
        logger.warning('No SteamGridDB API key; cannot refresh artwork for "%s"', name)
        return results
    for kind in ("cover", "banner"):
        results[kind] = fetch_emulator_art(key, name, kind, auth, force=True)
    return results


def fetch_missing_art(root=None, readonly=False):
    """Download missing covers/banners for all emulator games.

    Returns ``(covers_downloaded, banners_downloaded)``. With ``readonly=True``
    the sidecar database is not written (art still goes to the art cache).
    """
    root = root or settings.EMULATOR_ROOT
    covers = banners = 0
    auth = cover_art.get_api_key()
    for game in list_games(root, readonly=readonly):
        key = game["key"]
        name = game.get("name") or game.get("raw_name")
        for kind in ("cover", "banner"):
            if find_emulator_art(key, kind):
                continue
            if fetch_emulator_art(key, name, kind, auth):
                if kind == "cover":
                    covers += 1
                else:
                    banners += 1
    return (covers, banners)


_inflight_art = set()


def ensure_emulator_art_async(key, name, kind):
    """Kick off a background art download for a missing asset (deduplicated)."""
    if find_emulator_art(key, kind):
        return
    dedup = (str(key), kind)
    if dedup in _inflight_art:
        return
    _inflight_art.add(dedup)
    label = name or key

    def worker():
        try:
            fetch_emulator_art(key, name, kind)
        except Exception:  # noqa: BLE001
            logger.warning("Failed to fetch emulator art for %s", label)
        finally:
            _inflight_art.discard(dedup)

    threading.Thread(target=worker, daemon=True).start()


# --- Sidecar overrides (emulators.db) ---------------------------------------

def _connect_db(readonly=False):
    """Open the emulator sidecar SQLite file.

    With ``readonly=True`` the file is opened read-only and is never created
    (used by the CLI's dry-run mode); ``None`` is returned if it doesn't exist.
    """
    dbpath = settings.EMULATOR_DB
    if readonly:
        if not os.path.isfile(dbpath):
            return None
        try:
            conn = sqlite3.connect(f"file:{dbpath}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            return conn
        except Exception as exc:  # noqa: BLE001
            logger.error("Cannot open emulator db %s read-only: %s", dbpath, exc)
            return None
    parent = os.path.dirname(dbpath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        conn = sqlite3.connect(dbpath)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception as exc:  # noqa: BLE001
        logger.error("Cannot open emulator db %s: %s", dbpath, exc)
        return None


def ensure_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS emulator_extra ("
        "  key TEXT PRIMARY KEY,"
        "  completed_at INTEGER,"
        "  size_bytes INTEGER,"
        "  playtime_hours REAL,"
        "  lastplayed_at INTEGER,"
        "  extra_categories TEXT"
        ")"
    )
    columns = {
        "playtime_hours": "REAL",
        "lastplayed_at": "INTEGER",
        "extra_categories": "TEXT",
    }
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(emulator_extra)")}
    for name, column_type in columns.items():
        if name not in existing:
            conn.execute(
                f"ALTER TABLE emulator_extra ADD COLUMN {name} {column_type}"
            )


def get_completed_map(readonly=False):
    """Return {key: completed_at} for all emulator override rows."""
    conn = _connect_db(readonly=readonly)
    if conn is None:
        return {}
    try:
        if not readonly:
            ensure_table(conn)
            conn.commit()
        rows = conn.execute("SELECT key, completed_at FROM emulator_extra").fetchall()
        return {r["key"]: r["completed_at"] for r in rows}
    except sqlite3.Error:
        # Read-only db without the table yet.
        return {}
    finally:
        conn.close()


def get_size_map(readonly=False):
    """Return {key: size_bytes} for all emulator override rows."""
    conn = _connect_db(readonly=readonly)
    if conn is None:
        return {}
    try:
        if not readonly:
            ensure_table(conn)
            conn.commit()
        rows = conn.execute("SELECT key, size_bytes FROM emulator_extra").fetchall()
        return {r["key"]: r["size_bytes"] for r in rows}
    except sqlite3.Error:
        # Read-only db without the table yet.
        return {}
    finally:
        conn.close()


def get_playtime_map(readonly=False):
    """Return {key: playtime_hours} for all emulator override rows."""
    conn = _connect_db(readonly=readonly)
    if conn is None:
        return {}
    try:
        if not readonly:
            ensure_table(conn)
            conn.commit()
        rows = conn.execute(
            "SELECT key, playtime_hours FROM emulator_extra"
        ).fetchall()
        return {r["key"]: r["playtime_hours"] for r in rows}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def get_lastplayed_map(readonly=False):
    """Return {key: lastplayed_at} for all emulator override rows."""
    conn = _connect_db(readonly=readonly)
    if conn is None:
        return {}
    try:
        if not readonly:
            ensure_table(conn)
            conn.commit()
        rows = conn.execute(
            "SELECT key, lastplayed_at FROM emulator_extra"
        ).fetchall()
        return {r["key"]: r["lastplayed_at"] for r in rows}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def get_categories_map(readonly=False):
    """Return {key: [extra_category, ...]} for all emulator override rows."""
    conn = _connect_db(readonly=readonly)
    if conn is None:
        return {}
    try:
        if not readonly:
            ensure_table(conn)
            conn.commit()
        rows = conn.execute(
            "SELECT key, extra_categories FROM emulator_extra"
        ).fetchall()
        result = {}
        for row in rows:
            try:
                categories = json.loads(row["extra_categories"] or "[]")
            except (TypeError, ValueError):
                categories = []
            if not isinstance(categories, list):
                categories = []
            result[row["key"]] = [
                c.strip() for c in categories
                if isinstance(c, str) and c.strip()
            ]
        return result
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def set_completed(key, ts):
    """Upsert completed_at (may be None) for an emulator game key."""
    conn = _connect_db()
    if conn is None:
        raise RuntimeError("Cannot open emulator database")
    try:
        ensure_table(conn)
        conn.execute(
            "INSERT INTO emulator_extra (key, completed_at) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET completed_at = excluded.completed_at",
            (key, ts),
        )
        conn.commit()
    finally:
        conn.close()


def set_size(key, size):
    """Cache a computed size for an emulator game key."""
    conn = _connect_db()
    if conn is None:
        return
    try:
        ensure_table(conn)
        conn.execute(
            "INSERT INTO emulator_extra (key, size_bytes) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET size_bytes = excluded.size_bytes",
            (key, int(size) if size is not None else None),
        )
        conn.commit()
    finally:
        conn.close()


def set_playtime(key, hours):
    """Upsert playtime in decimal hours for an emulator game key."""
    conn = _connect_db()
    if conn is None:
        raise RuntimeError("Cannot open emulator database")
    try:
        ensure_table(conn)
        conn.execute(
            "INSERT INTO emulator_extra (key, playtime_hours) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET playtime_hours = excluded.playtime_hours",
            (key, float(hours) if hours is not None else None),
        )
        conn.commit()
    finally:
        conn.close()


def set_lastplayed(key, ts):
    """Upsert last-played timestamp for an emulator game key."""
    conn = _connect_db()
    if conn is None:
        raise RuntimeError("Cannot open emulator database")
    try:
        ensure_table(conn)
        conn.execute(
            "INSERT INTO emulator_extra (key, lastplayed_at) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET lastplayed_at = excluded.lastplayed_at",
            (key, int(ts) if ts is not None else None),
        )
        conn.commit()
    finally:
        conn.close()


def set_categories(key, categories):
    """Upsert extra category names (JSON array) for an emulator game key."""
    values = []
    for category in categories or []:
        if not isinstance(category, str):
            continue
        category = category.strip()
        if category and category not in values:
            values.append(category)
    conn = _connect_db()
    if conn is None:
        raise RuntimeError("Cannot open emulator database")
    try:
        ensure_table(conn)
        conn.execute(
            "INSERT INTO emulator_extra (key, extra_categories) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET extra_categories = excluded.extra_categories",
            (key, json.dumps(values)),
        )
        conn.commit()
    finally:
        conn.close()


# --- CLI -------------------------------------------------------------------

def format_bytes(size):
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} TB"


def main():
    parser = argparse.ArgumentParser(
        description="List emulator games from the ROM tree, grouped by console.")
    parser.add_argument("--root", default=settings.EMULATOR_ROOT,
                        help="Emulator ROM root (default: %(default)s).")
    parser.add_argument("--dry-run", "--no-db", dest="dry_run", action="store_true",
                        help="Do not create or write emulators.db (only read it, if present). "
                             "Art cache is still used.")
    parser.add_argument("--sizes", action="store_true",
                        help="Compute missing sizes (cached in emulators.db unless --dry-run).")
    parser.add_argument("--fetch-art", action="store_true",
                        help="Download missing cover/banner art via SteamGridDB.")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Enable verbose output.")
    args = parser.parse_args()

    setup_logging(verbose=args.verbose)

    readonly = args.dry_run
    root = args.root
    print(f"Emulator root: {root}")
    print(f"Emulator db:   {settings.EMULATOR_DB}" + ("  (dry run: read-only, never written)" if readonly else ""))
    print(f"Art cache:     {settings.EMULATOR_CACHE_DIR}")
    if not os.path.isdir(root):
        print("(root not found)")
        return

    consoles = list_consoles(root)

    computed_sizes = {}
    if args.sizes:
        print()
        print("Computing sizes..." + (" (dry run: not cached)" if readonly else ""))
        cached = get_size_map(readonly=readonly)
        count = 0
        for game in list_games(root, readonly=readonly):
            size = cached.get(game["key"])
            if size is None:
                size = compute_size(game["path"])
                if size is None:
                    continue
                if not readonly:
                    set_size(game["key"], size)
                count += 1
            computed_sizes[game["key"]] = size
        print(f"{'Cached' if not readonly else 'Computed'} {count} size(s)")

    games = list_games(root, readonly=readonly)
    by_console = {}
    for game in games:
        by_console.setdefault(game["console_dir"], []).append(game)

    print()
    print(f"Consoles found: {len(consoles)}")
    print()
    for console in consoles:
        display = console_display_name(console)
        entries = by_console.get(console, [])
        print(f"{display} ({len(entries)} game(s))")
        for game in entries:
            kind = "dir " if game.get("is_dir") else "file"
            size = format_bytes(computed_sizes.get(game["key"], game.get("size_bytes")))
            print(f"  {game['name']:<48} [{kind}] size={size:<10} key={game['key']}")
        print()

    if args.fetch_art:
        covers, banners = fetch_missing_art(root, readonly=readonly)
        print(f"Downloaded {covers} new cover(s) and {banners} new banner(s)")


if __name__ == "__main__":
    main()
