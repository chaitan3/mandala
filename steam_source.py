#!/usr/bin/env python3
"""Read installed Steam games from local files (VDF/ACF).

Phase 1: a reader + CLI that locates Steam library folders via
``libraryfolders.vdf``, parses every ``appmanifest_*.acf``, and (best-effort)
reads Steam Collections. It produces normalized game records that a later
phase can merge with the Lutris library.

The ``vdf`` package is used when available; a small built-in parser is used as
a fallback so the module still works without it installed.
"""

import os
import re
import sys
import glob
import json
import argparse
import logging
import threading
import sqlite3
from pathlib import Path

import settings
import cover_art

logger = logging.getLogger(__name__)

# bit 2 (value 4) of StateFlags means "fully installed"
STATE_FLAGS_INSTALLED = 4


def setup_logging(verbose=True):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format=settings.LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)],
    )


# --- VDF parsing -----------------------------------------------------------

def _load_vdf(path):
    """Parse a VDF/ACF file, preferring the ``vdf`` package, else a built-in parser."""
    try:
        import vdf
    except ImportError:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return _parse_vdf(f.read())
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return vdf.load(f)


def _vdf_tokens(text):
    """Tokenize VDF text into braces and (str, value) tuples."""
    tokens = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j == -1 else j + 1
        elif c == "{":
            tokens.append("{")
            i += 1
        elif c == "}":
            tokens.append("}")
            i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while j < n:
                ch = text[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif ch == '"':
                    break
                else:
                    buf.append(ch)
                    j += 1
            tokens.append(("str", "".join(buf)))
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in " \t\r\n{}":
                j += 1
            tokens.append(("str", text[i:j]))
            i = j
    return tokens


def _parse_vdf(text):
    """Minimal VDF parser (fallback when the ``vdf`` package is unavailable)."""
    tokens = _vdf_tokens(text)
    pos = 0

    def parse_dict():
        nonlocal pos
        pos += 1  # consume '{'
        d = {}
        while pos < len(tokens):
            t = tokens[pos]
            if t == "}":
                pos += 1
                return d
            key = t[1] if isinstance(t, tuple) else t
            pos += 1
            if pos >= len(tokens):
                break
            if tokens[pos] == "{":
                d[key] = parse_dict()
            elif isinstance(tokens[pos], tuple):
                d[key] = tokens[pos][1]
                pos += 1
            else:
                pos += 1
        return d

    result = {}
    while pos < len(tokens):
        t = tokens[pos]
        if isinstance(t, tuple):
            key = t[1]
            pos += 1
            if pos < len(tokens) and tokens[pos] == "{":
                result[key] = parse_dict()
            else:
                result[key] = None
        elif t == "}":
            pos += 1
        else:
            pos += 1
    return result


# --- Library discovery -----------------------------------------------------

def find_library_folders(steam_root):
    """Return the list of Steam library root directories."""
    roots = []
    seen = set()

    def add(root):
        root = os.path.abspath(os.path.expanduser(root))
        if root not in seen:
            seen.add(root)
            roots.append(root)

    # The default library is always at the Steam root itself.
    add(steam_root)

    # Newer Steam layouts store libraryfolders.vdf under the config/ directory.
    lf_path = os.path.join(steam_root, "config", "libraryfolders.vdf")
    if not os.path.isfile(lf_path):
        lf_path = os.path.join(steam_root, "libraryfolders.vdf")
    if os.path.isfile(lf_path):
        try:
            data = _load_vdf(lf_path)
            libs = data.get("libraryfolders") or {}
            for entry in libs.values():
                if isinstance(entry, dict):
                    path = entry.get("path")
                    if path:
                        add(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to parse %s: %s", lf_path, exc)
    else:
        logger.debug("No libraryfolders.vdf found under %s", steam_root)
    return roots


def iter_appmanifests(library_roots):
    """Yield every appmanifest_*.acf path under the given library roots."""
    for root in library_roots:
        steamapps = os.path.join(root, "steamapps")
        if not os.path.isdir(steamapps):
            continue
        for path in sorted(glob.glob(os.path.join(steamapps, "appmanifest_*.acf"))):
            yield path


# --- Game extraction -------------------------------------------------------

def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _format_minutes(minutes):
    """Format a playtime in minutes as a short readable string."""
    if minutes is None:
        return "-"
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return "-"
    if minutes < 60:
        return f"{minutes} m"
    hours = minutes // 60
    mins = minutes % 60
    if mins:
        return f"{hours} h {mins} m"
    return f"{hours} h"


def extract_game(acf_dict, library_root):
    """Build a normalized game record from a parsed appmanifest ACF dict."""
    state = acf_dict.get("AppState") or acf_dict
    state_flags = state.get("StateFlags")

    installed = True
    if state_flags is not None:
        flags = _to_int(state_flags)
        installed = (flags & STATE_FLAGS_INSTALLED) != 0 if flags is not None else True

    appid = str(state.get("appid") or "")
    return {
        "source": "steam",
        "appid": appid,
        "key": appid,
        "name": state.get("name"),
        "installdir": state.get("installdir"),
        "platform": "Steam",
        "lastplayed": _to_int(state.get("LastPlayed")),
        "playtime": None,  # Steam local ACF files don't carry playtime
        "size_bytes": _to_int(state.get("SizeOnDisk")),
        "last_updated": _to_int(state.get("LastUpdated")),
        "installed": installed,
        "state_flags": state_flags,
        "library": str(library_root),
    }


# --- Tool / non-game filtering (appinfo.vdf) --------------------------------

# App types we consider "games" (everything else, e.g. tools/apps/videos, is skipped).
_GAME_TYPES = {"game", "demo", "mod"}
_tool_appids_cache = {}

# Steam tools / non-games that are commonly installed on Linux but may not be
# listed in appinfo.vdf (or are only present when the `vdf` package is available).
# Proton versions change appids over time, so we also fall back to name matching.
_KNOWN_TOOL_APPIDS = {
    "1493710",  # Proton Experimental
    "1580130",  # Proton 6.3
    "2348590",  # Proton 8.0
    "1070560",  # Steam Linux Runtime
    "1628350",  # Steam Linux Runtime (soldier)
    "1391110",  # Steam Linux Runtime
    "228980",   # Steamworks Common Redistributables
}

# Name substrings that strongly indicate a Steam tool rather than a game.
_TOOL_NAME_MARKERS = (
    "proton",
    "linux runtime",
    "steamworks",
    "common redistributables",
    "dedicated server",
    "compatibility tool",
    "source sdk",
)


def _is_tool_name(name):
    """True if a game name looks like a Steam tool rather than a game."""
    if not name:
        return False
    low = str(name).lower()
    return any(marker in low for marker in _TOOL_NAME_MARKERS)


def _load_appinfo(path):
    """Parse appcache/appinfo.vdf (binary VDF), falling back to the text parser."""
    try:
        import vdf
    except ImportError:
        logger.debug("vdf not installed; cannot read appinfo.vdf to filter tools")
        return None
    # Real appinfo.vdf is a binary VDF.
    try:
        with open(path, "rb") as f:
            return vdf.binary_load(f)
    except Exception:  # noqa: BLE001
        pass
    # Fallback: try as a text VDF.
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return vdf.load(f)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to parse %s: %s", path, exc)
        return None


def _tools_from_appinfo(data):
    """Return appids whose appinfo type is not a game type."""
    tools = set()
    apps = data.get("appinfo") if isinstance(data, dict) else None
    if not isinstance(apps, dict):
        return tools
    for appid, info in apps.items():
        if not isinstance(info, dict):
            continue
        common = info.get("common")
        app_type = str(common.get("type", "")).lower() if isinstance(common, dict) else ""
        if app_type and app_type not in _GAME_TYPES:
            tools.add(str(appid))
    return tools


def _load_tool_appids(steam_root):
    """Return a set of appids that are Steam tools / non-games (cached).

    Always seeds from :data:`_KNOWN_TOOL_APPIDS` so common tools (e.g. Proton)
    are excluded even when ``appinfo.vdf`` can't be read (e.g. no ``vdf``
    package, or the app isn't in the appinfo cache).
    """
    if steam_root in _tool_appids_cache:
        return _tool_appids_cache[steam_root]
    appinfo = os.path.join(steam_root, "appcache", "appinfo.vdf")
    tools = set(_KNOWN_TOOL_APPIDS)
    if os.path.isfile(appinfo):
        data = _load_appinfo(appinfo)
        if data is not None:
            tools |= _tools_from_appinfo(data)
    _tool_appids_cache[steam_root] = tools
    return tools


def list_games(steam_root, include_uninstalled=False):
    """Return a list of normalized game records from all library folders.

    Steam tools / non-games are filtered out.
    """
    roots = find_library_folders(steam_root)
    tools = _load_tool_appids(steam_root)
    games = []
    for path in iter_appmanifests(roots):
        try:
            acf = _load_vdf(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to read %s: %s", path, exc)
            continue
        # library root is the parent of the steamapps dir
        library_root = os.path.dirname(os.path.dirname(path))
        game = extract_game(acf, library_root)
        if not game["installed"] and not include_uninstalled:
            continue
        if game["appid"] in tools or _is_tool_name(game.get("name")):
            logger.debug("Skipping Steam tool %s (%s)", game["name"], game["appid"])
            continue
        games.append(game)

    games.sort(key=lambda g: (g.get("name") or "").lower())
    return games


# --- Steam collections (cloud-storage JSON) ---------------------------------

def _cloudstorage_dirs(steam_root):
    return glob.glob(os.path.join(steam_root, "userdata", "*", "config", "cloudstorage"))


def _iter_user_collections(data):
    """Yield (collection_name, [appid, ...]) for each live 'user-collections.*' entry.

    The cloud-storage JSON is a list of [key, record] pairs. Each user collection
    has a key like ``user-collections.uc-XXX`` and a ``value`` string containing
    ``{"name": ..., "added": [...], "removed": [...]}``. Deleted entries are skipped.
    """
    if not isinstance(data, list):
        return
    for item in data:
        if not isinstance(item, list) or len(item) < 2:
            continue
        key, record = item[0], item[1]
        if not isinstance(record, dict):
            continue
        if record.get("is_deleted"):
            continue
        if not str(key).startswith("user-collections."):
            continue
        raw = record.get("value")
        if not isinstance(raw, str):
            continue
        try:
            info = json.loads(raw)
        except (ValueError, TypeError):
            continue
        name = info.get("name")
        if not name:
            continue
        appids = [str(a) for a in (info.get("added") or [])]
        yield str(name), appids


def read_collections(steam_root):
    """Return {collection_name: [appid, ...]} from Steam cloud-storage JSON."""
    collections = {}
    for cloud_dir in _cloudstorage_dirs(steam_root):
        for fname in sorted(os.listdir(cloud_dir)):
            if not fname.endswith(".json"):
                continue
            path = os.path.join(cloud_dir, fname)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to parse %s: %s", path, exc)
                continue
            for name, appids in _iter_user_collections(data):
                collections.setdefault(name, [])
                for appid in appids:
                    if appid not in collections[name]:
                        collections[name].append(appid)
    return collections


def dump_raw_collections(steam_root):
    """Print the raw parsed cloud-storage JSON so the structure can be inspected."""
    for cloud_dir in _cloudstorage_dirs(steam_root):
        for fname in sorted(os.listdir(cloud_dir)):
            if not fname.endswith(".json"):
                continue
            path = os.path.join(cloud_dir, fname)
            print(f"=== {path} ===")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                import pprint
                pprint.pprint(data)
            except Exception as exc:  # noqa: BLE001
                print(f"(failed to parse: {exc})")


# --- Artwork (local Steam librarycache only) -------------------------------

def steam_available(steam_root=None):
    """Whether a Steam installation appears to exist at the given root."""
    root = steam_root or settings.STEAM_ROOT
    return bool(root) and os.path.isdir(root) and (
        os.path.isdir(os.path.join(root, "steamapps"))
        or os.path.isdir(os.path.join(root, "appcache"))
    )


def _find_in_appcache(steam_root, appid, kind):
    """Search Steam's own ``appcache/librarycache/<appid>/`` folder for art.

    Images may be directly in that folder or in a random-hash subfolder. ``kind``
    is ``"cover"`` (portrait, 600x900) or ``"banner"`` (wide header/hero).
    Returns a path, or ``None`` if none found.
    """
    base = os.path.join(steam_root, "appcache", "librarycache", str(appid))
    if not os.path.isdir(base):
        return None

    search_dirs = [base]
    for entry in os.listdir(base):
        sub = os.path.join(base, entry)
        if os.path.isdir(sub):
            search_dirs.append(sub)

    candidates = []
    for d in search_dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fn in names:
            fp = os.path.join(d, fn)
            if not os.path.isfile(fp):
                continue
            low = fn.lower()
            if not low.endswith((".jpg", ".jpeg", ".png")):
                continue
            if kind == "cover":
                if "600x900" in low:
                    candidates.append(fp)
            else:  # banner
                if low.startswith("header") or "hero" in low or "capsule" in low:
                    candidates.append(fp)

    if not candidates:
        return None

    def sort_key(fp):
        in_base = os.path.dirname(fp) == base
        low = os.path.basename(fp).lower()
        twox = 1 if "_2x" in low else 0
        # Prefer header > hero > capsule for banners
        priority = 0
        if kind == "banner":
            if low.startswith("header"):
                priority = 0
            elif "hero" in low:
                priority = 1
            else:
                priority = 2
        size = os.path.getsize(fp) if os.path.isfile(fp) else 0
        return (not in_base, twox, priority, -size)

    candidates.sort(key=sort_key)
    return candidates[0]


def steam_cache_path(steam_root, appid, kind):
    """Path for a downloaded Steam asset, mirroring appcache/librarycache layout."""
    base = os.path.join(settings.STEAM_CACHE_DIR, str(appid))
    if kind == "cover":
        return os.path.join(base, "library_600x900.jpg")
    return os.path.join(base, "header.jpg")


def find_steam_art(steam_root, appid, kind):
    """Return a path to Steam art, preferring the most recently updated copy."""
    cache = steam_cache_path(steam_root, appid, kind)
    if not os.path.isfile(cache):
        cache = None
    appcache = _find_in_appcache(steam_root, appid, kind)
    if cache and appcache:
        try:
            # A manual artwork refresh writes to our cache; a newer Steam
            # librarycache update should still win over an old cached copy.
            return cache if os.path.getmtime(cache) >= os.path.getmtime(appcache) else appcache
        except OSError:
            pass
    return cache or appcache


def fetch_steam_art(steam_root, appid, kind, name=None, force=False):
    """Download one Steam asset into the steamcache folder.

    Official Steam CDN art is tried first. Some games (e.g. Rayman Legends)
    only have a header image and no 600x900 library cover on the CDN, so fall
    back to SteamGridDB by display name when the official file is unavailable.
    Returns True if the asset is present afterwards.
    """
    if not force and find_steam_art(steam_root, appid, kind):
        return True
    filepath = steam_cache_path(steam_root, appid, kind)
    asset_type = "Cover" if kind == "cover" else "Banner"
    label = f'"{name}" ({appid})' if name else f"appid {appid}"
    try:
        ok = cover_art.download_steam_asset(
            appid, asset_type, filepath, force=force)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to fetch %s art for %s: %s", asset_type, label, exc)
        ok = False
    if not ok and name:
        logger.info("No official Steam %s for %s; trying SteamGridDB",
                    asset_type, label)
        try:
            ok = cover_art.download_sgdb_asset(
                name, asset_type, filepath, search_name=name, force=force)
        except Exception as exc:  # noqa: BLE001
            logger.warning("SteamGridDB fallback failed for %s: %s", label, exc)
            ok = False
    if not ok:
        logger.info("No %s art available for %s", asset_type, label)
    return ok


def refresh_art(steam_root, appid, name=None):
    """Force-refresh a Steam game's cover and banner.

    Steam's own ``librarycache`` is read-only, so refreshed files go into
    Mandala's ``steamcache``. Official Steam CDN art is preferred, with a
    SteamGridDB fallback when the CDN has no matching image (e.g. no 600x900
    cover for Rayman Legends).
    """
    results = {"cover": False, "banner": False}
    label = f'"{name}" ({appid})' if name else f"appid {appid}"
    for kind in ("cover", "banner"):
        results[kind] = fetch_steam_art(
            steam_root, appid, kind, name=name, force=True)
        if results[kind]:
            logger.info("Refreshed Steam %s art for %s", kind, label)
    return results


def fetch_missing_art(steam_root):
    """Download missing covers/banners for all installed Steam games.

    Returns ``(covers_downloaded, banners_downloaded)``. Tools / non-games are
    already excluded by :func:`list_games`.
    """
    covers = banners = 0
    for g in list_games(steam_root):
        appid = g["appid"]
        name = g.get("name")
        for kind in ("cover", "banner"):
            # Skip if the art already exists in Steam's librarycache or our
            # steamcache; only fetch for games that have no local art at all.
            if find_steam_art(steam_root, appid, kind):
                continue
            if fetch_steam_art(steam_root, appid, kind, name):
                if kind == "cover":
                    covers += 1
                else:
                    banners += 1
    return (covers, banners)


_inflight_art = set()


def ensure_steam_art_async(steam_root, appid, kind, name=None):
    """Kick off a background download for a missing asset (deduplicated)."""
    if find_steam_art(steam_root, appid, kind):
        return
    key = (str(appid), kind)
    if key in _inflight_art:
        return
    _inflight_art.add(key)
    label = f'"{name}" ({appid})' if name else f"appid {appid}"

    def worker():
        try:
            fetch_steam_art(steam_root, appid, kind, name)
        except Exception:  # noqa: BLE001
            logger.warning("Failed to fetch Steam art for %s", label)
        finally:
            _inflight_art.discard(key)

    threading.Thread(target=worker, daemon=True).start()


# --- Steam override sidecar (separate SQLite file) --------------------------

def _connect_extra():
    """Open the Steam extra/override SQLite file, creating the parent dir."""
    dbpath = settings.STEAM_EXTRA_DB
    parent = os.path.dirname(dbpath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        conn = sqlite3.connect(dbpath)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception as exc:  # noqa: BLE001
        logger.error("Cannot open Steam extra db %s: %s", dbpath, exc)
        return None


def ensure_extra_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS steam_extra ("
        "  appid INTEGER PRIMARY KEY,"
        "  completed_at INTEGER"
        ")"
    )


def get_completed_map():
    """Return {appid: completed_at} for all Steam override rows."""
    conn = _connect_extra()
    if conn is None:
        return {}
    try:
        ensure_extra_table(conn)
        conn.commit()
        rows = conn.execute("SELECT appid, completed_at FROM steam_extra").fetchall()
        return {str(r["appid"]): r["completed_at"] for r in rows}
    finally:
        conn.close()


def set_completed(appid, ts):
    """Upsert completed_at (may be None) for a Steam appid."""
    conn = _connect_extra()
    if conn is None:
        raise RuntimeError("Cannot open Steam extra database")
    try:
        ensure_extra_table(conn)
        conn.execute(
            "INSERT INTO steam_extra (appid, completed_at) VALUES (?, ?) "
            "ON CONFLICT(appid) DO UPDATE SET completed_at = excluded.completed_at",
            (int(appid), ts),
        )
        conn.commit()
    finally:
        conn.close()


# --- Playtime (localconfig.vdf) ---------------------------------------------

def _find_apps(data):
    """Locate the per-app dictionary inside a parsed localconfig.vdf."""
    steam = data.get("UserLocalConfigStore", {})
    if isinstance(steam, dict):
        apps = steam.get("Software", {}).get("Valve", {}).get("Steam", {}).get("apps")
        if isinstance(apps, dict):
            return apps

    # Fallback: find a dict whose keys are mostly numeric app ids.
    def looks_like_apps(d):
        if not isinstance(d, dict) or not d:
            return False
        keys = list(d.keys())
        numeric = sum(1 for k in keys if str(k).isdigit())
        return numeric > 0 and numeric >= len(keys) * 0.5

    def find(d):
        if not isinstance(d, dict):
            return None
        if looks_like_apps(d):
            return d
        for v in d.values():
            r = find(v)
            if r is not None:
                return r
        return None

    return find(data)


def load_play_stats(steam_root):
    """Return {appid: {"playtime": minutes, "lastplayed": timestamp}}.

    ``Playtime`` in localconfig.vdf is stored in minutes; ``LastPlayed`` is a
    unix timestamp and is often more reliable than the appmanifest field.
    """
    stats = {}
    userdata = os.path.join(steam_root, "userdata")
    if not os.path.isdir(userdata):
        return stats

    for entry in sorted(os.listdir(userdata)):
        if not entry.isdigit() or entry == "0":
            continue
        path = os.path.join(userdata, entry, "config", "localconfig.vdf")
        if not os.path.isfile(path):
            continue
        try:
            data = _load_vdf(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to parse %s: %s", path, exc)
            continue
        apps = _find_apps(data)
        if not apps:
            continue
        for appid, info in apps.items():
            if not isinstance(info, dict):
                continue
            minutes = _to_int(info.get("Playtime"))
            if minutes is None:
                minutes = _to_int(info.get("Playtime2"))
            lastplayed = _to_int(info.get("LastPlayed"))
            if minutes is None and lastplayed is None:
                continue
            appid = str(appid)
            entry_data = stats.setdefault(
                appid, {"playtime": None, "lastplayed": None}
            )
            if minutes is not None and (
                    entry_data["playtime"] is None
                    or minutes > entry_data["playtime"]):
                entry_data["playtime"] = minutes
            if lastplayed is not None and (
                    entry_data["lastplayed"] is None
                    or lastplayed > entry_data["lastplayed"]):
                entry_data["lastplayed"] = lastplayed
    return stats


def load_playtimes(steam_root):
    """Return {appid: playtime_minutes} from every localconfig.vdf."""
    return {
        appid: entry["playtime"]
        for appid, entry in load_play_stats(steam_root).items()
        if entry["playtime"] is not None
    }


# --- CLI -------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Read installed Steam games from local files (VDF/ACF)."
    )
    parser.add_argument("--steam-root", default=settings.STEAM_ROOT,
                        help="Steam root directory (default: %(default)s).")
    parser.add_argument("--all", action="store_true",
                        help="Include games that are not fully installed.")
    parser.add_argument("--collections", action="store_true",
                        help="Also list Steam collections.")
    parser.add_argument("--dump-collections-raw", action="store_true",
                        help="Print the raw parsed collections.vdf for inspection.")
    parser.add_argument("--fetch-art", action="store_true",
                        help="Download missing cover/banner art for installed Steam games.")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Enable verbose output.")
    args = parser.parse_args()

    setup_logging(verbose=args.verbose)

    if args.dump_collections_raw:
        dump_raw_collections(args.steam_root)
        return

    roots = find_library_folders(args.steam_root)
    print(f"Steam root: {args.steam_root}")
    print("Library folders:")
    for root in roots:
        print(f"  - {root}")
    print()

    games = list_games(args.steam_root, include_uninstalled=args.all)
    play_stats = load_play_stats(args.steam_root)
    print(f"Found {len(games)} game(s) (use --all to include not-fully-installed):")
    for g in games:
        size = g["size_bytes"]
        size_str = f"{size / (1024 ** 3):.2f} GB" if size is not None else "?"
        stat = play_stats.get(g["appid"], {})
        lp = max(stat.get("lastplayed") or 0, g["lastplayed"] or 0)
        lp_str = lp if lp else "-"
        pt_str = _format_minutes(stat.get("playtime"))
        flag = "" if g["installed"] else "  [not fully installed]"
        print(
            f"  {g['name'] or '?':38} appid={g['appid']:>10}  "
            f"playtime={pt_str:>12}  lastplayed={lp_str}  size={size_str}{flag}"
        )

    if args.collections:
        collections = read_collections(args.steam_root)
        print()
        print(f"Collections ({len(collections)}):")
        for name, appids in sorted(collections.items()):
            print(f"  {name}: {len(appids)} game(s) -> {', '.join(appids)}")

    if args.fetch_art:
        print()
        covers, banners = fetch_missing_art(args.steam_root)
        print(f"Downloaded {covers} new cover(s) and {banners} new banner(s)")


if __name__ == "__main__":
    main()
