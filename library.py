#!/usr/bin/env python3
"""The merged game library: Lutris + Steam + emulator sources, cached in memory.

Building the list re-reads Steam's manifests/localconfig/collections, the Lutris
database and the emulator ROM tree, so it is done rarely and reused. A short TTL
plus stale-while-revalidate keeps requests fast: after the TTL a stale copy is
served immediately while a background thread rebuilds. Writes made by the server
call :func:`invalidate` (full rebuild) or :func:`set_completed` (in-place edit).
"""

import time
import logging
import threading

import config as cfg
import util
import lutris_source
import steam_source
import emulator_source

logger = logging.getLogger(__name__)

_state = {"games": None, "built_at": 0.0, "refreshing": False}
_lock = threading.Lock()


def load_steam_games(lutris_cats=None):
    """Return Steam game dicts with categories derived from Steam collections."""
    games = steam_source.list_games(cfg.STEAM_ROOT)
    completed = steam_source.get_completed_map()
    playtimes = steam_source.load_playtimes(cfg.STEAM_ROOT)
    collections = steam_source.read_collections(cfg.STEAM_ROOT)

    # appid -> collection names
    app_to_collections = {}
    for cname, appids in collections.items():
        for appid in appids:
            app_to_collections.setdefault(appid, []).append(cname)

    lutris_cats = lutris_cats or []
    out = []
    for g in games:
        appid = g["appid"]
        completed_raw = completed.get(appid)
        playtime_min = playtimes.get(appid)
        cnames = app_to_collections.get(appid, [])
        if not cnames:
            cats = ["Steam"]
        else:
            cats = []
            for cname in cnames:
                norm = util.title_case_category(cname)
                matched = util.match_category(norm, lutris_cats)
                cats.append(matched if matched else norm)
        out.append({
            "source": "steam",
            "key": appid,
            "appid": appid,
            "name": g.get("name"),
            "platform": g.get("platform"),
            "playtime": util.parse_playtime(playtime_min),
            "playtimeRaw": playtime_min,
            "lastplayed": util.parse_lastplayed(g.get("lastplayed")),
            "lastplayedRaw": g.get("lastplayed"),
            "size": util.parse_size(g.get("size_bytes")),
            "sizeBytes": g.get("size_bytes"),
            "completedAt": util.parse_lastplayed(completed_raw),
            "completedAtRaw": completed_raw,
            "year": None,
            "categories": cats,
        })
    return out


def load_emulator_games():
    """Return emulator game dicts (category = console) from the ROM tree."""
    if not emulator_source.emulator_available():
        return []
    games = emulator_source.list_games(cfg.EMULATOR_ROOT)
    out = []
    for g in games:
        # Sizes are computed lazily in the background and cached in emulators.db.
        if g.get("size_bytes") is None:
            emulator_source.ensure_size_async(g["key"], g["path"])
        out.append({
            "source": "emulator",
            "key": g["key"],
            "name": g.get("name"),
            "console": g.get("console"),
            "platform": "Emulator",
            "playtime": None,
            "playtimeRaw": None,
            "lastplayed": None,
            "lastplayedRaw": None,
            "size": util.parse_size(g.get("size_bytes")),
            "sizeBytes": g.get("size_bytes"),
            "completedAt": util.parse_lastplayed(g.get("completed_at")),
            "completedAtRaw": g.get("completed_at"),
            "year": None,
            "categories": g.get("categories") or [],
        })
    return out


def build_all_games(conn):
    """Combine Lutris + Steam + emulator games (Steam wins on conflict)."""
    lutris_cats = lutris_source.category_names(conn)
    lutris = lutris_source.load_lutris_games(conn)
    steam = load_steam_games(lutris_cats)
    emulator = load_emulator_games()
    steam_appids = {g["appid"] for g in steam}
    result = [
        g for g in lutris
        if not (g.get("service_id") and str(g["service_id"]) in steam_appids)
    ]
    result.extend(steam)
    result.extend(emulator)
    return result


def _build():
    """Build the merged list using a fresh read-only Lutris connection."""
    conn = lutris_source.connect_db()
    if conn is None:
        return None
    try:
        return build_all_games(conn)
    finally:
        conn.close()


def _refresh_worker():
    try:
        games = _build()
        if games is not None:
            with _lock:
                _state["games"] = games
                _state["built_at"] = time.monotonic()
    except Exception:  # noqa: BLE001
        logger.exception("Background library refresh failed")
    finally:
        with _lock:
            _state["refreshing"] = False


def get_all():
    """Return the full merged game list, or None if the Lutris DB is missing."""
    with _lock:
        games = _state["games"]
        if games is not None and (time.monotonic() - _state["built_at"]) < cfg.LIBRARY_CACHE_TTL:
            return games
        if games is None:
            built = _build()
            if built is None:
                return None
            _state["games"] = built
            _state["built_at"] = time.monotonic()
            return built
        # Stale: serve it now and rebuild in the background (single-flight).
        if not _state["refreshing"]:
            _state["refreshing"] = True
            threading.Thread(target=_refresh_worker, daemon=True).start()
        return games


def query(name_filter=None, category=None):
    """Return the merged list filtered by name and/or category (in memory)."""
    games = get_all()
    if games is None:
        return None
    if name_filter:
        q = name_filter.lower()
        games = [g for g in games if q in (g.get("name") or "").lower()]
    if category:
        games = [g for g in games if category in (g.get("categories") or [])]
    return games


def invalidate():
    """Drop the cache so the next request rebuilds from the sources."""
    with _lock:
        _state["games"] = None
        _state["built_at"] = 0.0


def set_completed(source, key, completed_at):
    """Update a single cached game's completed_at without a full rebuild."""
    with _lock:
        games = _state["games"]
        if games is None:
            return
        for g in games:
            if g.get("source") == source and str(g.get("key")) == str(key):
                g["completedAt"] = util.parse_lastplayed(completed_at)
                g["completedAtRaw"] = completed_at
                break
