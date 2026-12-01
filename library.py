#!/usr/bin/env python3
"""The merged game library: Lutris + Steam + emulator sources, cached in memory.

Building the list re-reads Steam's manifests/localconfig/collections, the Lutris
database and the emulator ROM tree, so it is done rarely and reused. A short TTL
plus stale-while-revalidate keeps requests fast: after the TTL a stale copy is
served immediately while a background thread rebuilds. Writes made by the server
call :func:`invalidate` (full rebuild) or :func:`set_completed` (in-place edit).
The Lutris database is also fingerprinted on each lookup, so games added, edited
or removed in Lutris itself show up on the next request.

Two helpers move the expensive work off the request path: :func:`warm` populates
the cache at startup and :func:`start_background_refresh` rebuilds it on an
interval, so requests are almost always pure cache reads. Builds are serialized
by a gate and each source reports its own timing.
"""

import os
import sqlite3
import time
import logging
import threading

import settings
import util
import lutris_source
import steam_source
import emulator_source

logger = logging.getLogger(__name__)

_state = {"games": None, "built_at": 0.0, "refreshing": False,
          "invalidated_at": 0.0, "lutris_sig": None}
_lock = threading.Lock()          # guards _state
_build_gate = threading.Lock()    # serializes builds (single-flight)

_watch_conn = None                # persistent read-only pga.db watcher
_watch_ino = None
_watch_lock = threading.Lock()


def _close_watch():
    global _watch_conn, _watch_ino
    with _watch_lock:
        if _watch_conn is not None:
            try:
                _watch_conn.close()
            except sqlite3.Error:
                pass
        _watch_conn = None
        _watch_ino = None


def _lutris_data_version():
    """Return pga.db's PRAGMA data_version, or None if unavailable."""
    global _watch_conn, _watch_ino
    path = settings.LUTRIS_DATABASE
    try:
        st = os.stat(path)
    except OSError:
        _close_watch()
        return None
    with _watch_lock:
        if _watch_conn is None or _watch_ino != st.st_ino:
            if _watch_conn is not None:
                try:
                    _watch_conn.close()
                except sqlite3.Error:
                    pass
            try:
                _watch_conn = sqlite3.connect(
                    f"file:{path}?mode=ro", uri=True, timeout=0.5,
                    check_same_thread=False)
                _watch_ino = st.st_ino
            except sqlite3.Error:
                _watch_conn = None
                _watch_ino = None
                return None
        try:
            return _watch_conn.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            try:
                _watch_conn.close()
            except sqlite3.Error:
                pass
            _watch_conn = None
            _watch_ino = None
            return None


def _lutris_signature():
    """Fingerprint pga.db content and identity, or None if Lutris is disabled."""
    if not settings.LUTRIS_ENABLED:
        _close_watch()
        return None
    stats = []
    for path in (settings.LUTRIS_DATABASE, settings.LUTRIS_DATABASE + "-wal"):
        try:
            st = os.stat(path)
            stats.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError:
            stats.append(None)
    return (tuple(stats), _lutris_data_version())


def _lutris_changed():
    current = _lutris_signature()
    with _lock:
        return _state["lutris_sig"] != current


def load_steam_games(lutris_cats=None):
    """Return Steam game dicts with categories derived from Steam collections."""
    games = steam_source.list_games(settings.STEAM_ROOT)
    completed = steam_source.get_completed_map()
    play_stats = steam_source.load_play_stats(settings.STEAM_ROOT)
    collections = steam_source.read_collections(settings.STEAM_ROOT)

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
        stat = play_stats.get(appid, {})
        playtime_hours = util.minutes_to_hours(stat.get("playtime"))
        lastplayed_raw = max(stat.get("lastplayed") or 0,
                             g.get("lastplayed") or 0)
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
            "service": "steam",
            "service_id": appid,
            "addedAtRaw": None,
            "addedAt": None,
            "playtime": util.parse_playtime(playtime_hours),
            "playtimeRaw": playtime_hours,
            "lastplayed": util.parse_lastplayed(lastplayed_raw),
            "lastplayedRaw": lastplayed_raw,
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
    games = emulator_source.list_games(settings.EMULATOR_ROOT)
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
            "service": None,
            "service_id": None,
            "addedAtRaw": None,
            "addedAt": None,
            "playtime": util.parse_playtime(g.get("playtime")),
            "playtimeRaw": g.get("playtime"),
            "lastplayed": util.parse_lastplayed(g.get("lastplayed")),
            "lastplayedRaw": g.get("lastplayed"),
            "size": util.parse_size(g.get("size_bytes")),
            "sizeBytes": g.get("size_bytes"),
            "completedAt": util.parse_lastplayed(g.get("completed_at")),
            "completedAtRaw": g.get("completed_at"),
            "year": None,
            "categories": g.get("categories") or [],
        })
    return out


def build_all_games(conn):
    """Combine the enabled sources (Steam wins on conflict)."""
    started = time.monotonic()
    lutris_cats = []
    lutris = []
    if settings.LUTRIS_ENABLED and conn is not None:
        lutris_cats = lutris_source.category_names(conn)
        lutris = lutris_source.load_lutris_games(conn)
    t_lutris = time.monotonic()
    steam = load_steam_games(lutris_cats) if settings.STEAM_ENABLED else []
    t_steam = time.monotonic()
    emulator = load_emulator_games() if settings.EMULATOR_ENABLED else []
    t_emulator = time.monotonic()
    steam_appids = {g["appid"] for g in steam}
    result = [
        g for g in lutris
        if not (g.get("service_id") and str(g["service_id"]) in steam_appids)
    ]
    result.extend(steam)
    result.extend(emulator)
    logger.info(
        "Library sources: lutris=%.3fs (%d) steam=%.3fs (%d) emulator=%.3fs (%d) merge=%.3fs",
        t_lutris - started, len(lutris),
        t_steam - t_lutris, len(steam),
        t_emulator - t_steam, len(emulator),
        time.monotonic() - t_emulator,
    )
    return result


def _build_and_install(force=False):
    """Build the merged list and install it in the cache.

    Serialized by ``_build_gate`` so concurrent callers wait for the single
    in-flight build. Unless ``force`` is set, a caller that finds a fresh cache
    after acquiring the gate returns it without rebuilding. A build that raced
    with an :func:`invalidate` is returned to the caller but not installed.
    """
    with _build_gate:
        if not force:
            with _lock:
                games = _state["games"]
                fresh = (games is not None
                         and (time.monotonic() - _state["built_at"]) < settings.LIBRARY_CACHE_TTL)
            if fresh and not _lutris_changed():
                return games
        started = time.monotonic()
        sig_before = _lutris_signature()
        conn = None
        if settings.LUTRIS_ENABLED:
            conn = lutris_source.connect_db()
            if conn is None:
                logger.warning("Lutris database not found: %s", settings.LUTRIS_DATABASE)
        try:
            games = build_all_games(conn)
        finally:
            if conn is not None:
                conn.close()
        elapsed = time.monotonic() - started
        with _lock:
            install = _state["invalidated_at"] <= started
            if install:
                _state["games"] = games
                _state["built_at"] = time.monotonic()
                _state["lutris_sig"] = sig_before
        if install:
            if _lutris_signature() != sig_before:
                logger.info("Lutris database changed during build; next request will refresh")
            logger.info("Library cache ready in %.3fs (%d games)", elapsed, len(games))
        else:
            logger.info("Library build (%.3fs) discarded: cache was invalidated mid-build", elapsed)
        return games


def _background_refresh():
    try:
        _build_and_install(force=True)
    except Exception:  # noqa: BLE001
        logger.exception("Background library refresh failed")
    finally:
        with _lock:
            _state["refreshing"] = False


def warm():
    """Populate the cache at startup, off the request path (best-effort)."""
    logger.info("Warming library cache...")
    try:
        _build_and_install(force=False)
    except Exception:  # noqa: BLE001
        logger.exception("Library warmup failed")


def start_background_refresh(interval=None):
    """Rebuild the cache every ``interval`` seconds (0 or negative disables)."""
    interval = settings.LIBRARY_REFRESH_INTERVAL if interval is None else interval
    if not interval or interval <= 0:
        return

    def loop():
        while True:
            time.sleep(interval)
            with _lock:
                if _state["refreshing"]:
                    continue
                _state["refreshing"] = True
            threading.Thread(target=_background_refresh, daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    logger.info("Background library refresh every %.0fs", interval)


def get_all():
    """Return the full merged game list, or None if the Lutris DB is missing."""
    # Detect games added/edited/removed in Lutris itself, without waiting for TTL.
    if _lutris_changed():
        with _lock:
            has_cache = _state["games"] is not None
        if has_cache:
            invalidate()
    with _lock:
        games = _state["games"]
        fresh = games is not None and (time.monotonic() - _state["built_at"]) < settings.LIBRARY_CACHE_TTL
        if fresh:
            return games
        if games is not None:
            # Stale: serve it now and rebuild in the background (single-flight).
            refresh = not _state["refreshing"]
            if refresh:
                _state["refreshing"] = True
        else:
            refresh = False
    if games is not None:
        if refresh:
            threading.Thread(target=_background_refresh, daemon=True).start()
        return games
    # Cold start: build synchronously; concurrent callers wait on the build gate.
    return _build_and_install(force=False)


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
        _state["invalidated_at"] = time.monotonic()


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
