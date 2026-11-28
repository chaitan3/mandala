#!/usr/bin/env python3
"""HowLongToBeat / OpenCritic metadata and release dates in metadata.db.

HLTB and OpenCritic values are title-level and shared across sources.
``title_meta`` holds the external data with independent status/timestamps for
each service; ``game_meta`` links games (source + key) to a title.
``game_release`` stores per-game Steam appid matches and release dates.

Successful data never expires automatically. Lazy lookups persist their
results, and the batch CLI fills missing data / retries unsuccessful lookups;
``--all`` refetches everything.
"""

import argparse
import base64
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
from datetime import date

import settings
import util
import cover_art

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS title_meta (
    name_key TEXT PRIMARY KEY,
    query_name TEXT,
    hltb_main REAL,
    hltb_main_plus REAL,
    hltb_url TEXT,
    hltb_status TEXT,
    hltb_fetched_at INTEGER,
    hltb_attempted_at INTEGER,
    opencritic_score INTEGER,
    opencritic_url TEXT,
    opencritic_status TEXT,
    opencritic_fetched_at INTEGER,
    opencritic_attempted_at INTEGER,
    opencritic_release_date TEXT
);
CREATE TABLE IF NOT EXISTS game_meta (
    source TEXT NOT NULL,
    game_key TEXT NOT NULL,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    PRIMARY KEY (source, game_key)
);
CREATE INDEX IF NOT EXISTS game_meta_name_key ON game_meta(name_key);
CREATE TABLE IF NOT EXISTS game_release (
    source TEXT NOT NULL,
    game_key TEXT NOT NULL,
    steam_appid TEXT,
    match_source TEXT,
    match_attempted_at INTEGER,
    release_date TEXT,
    release_source TEXT,
    fetched_at INTEGER,
    PRIMARY KEY (source, game_key)
);
"""

_meta_inflight = set()          # (name_key, service) currently being fetched
_inflight_lock = threading.Lock()
_force_refresh = set()          # name_keys with a manual refresh in progress
_force_lock = threading.Lock()
_hltb_search_url = None         # HLTB's search endpoint, discovered from its JS
_steam_release_cache = {}       # appid -> ISO release date
_schema_path = None
_schema_lock = threading.Lock()

# OpenCritic's public client API key (as embedded in the opencritic.com SPA).
_OPCRITIC_API_KEY = "GkAFGoQOVHzhQzZIuXkh9pe94AlYH2yt"
_OPCRITIC_BASE = "https://api.opencritic.com"
_OPCRITIC_AUTH = "Bearer " + base64.b64encode(_OPCRITIC_API_KEY.encode()).decode()

_HLTB_BASE = "https://howlongtobeat.com/"
_HLTB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
_HLTB_HEADERS = {"User-Agent": _HLTB_UA, "Referer": _HLTB_BASE}
_STEAM_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Explicit source/key -> service matches for ambiguous display names.
# Steam 207610 is the 2012 Season One game. HLTB has the exact entry (10250);
# OpenCritic's available entry is the Definitive Series (8244), used as the
# closest available proxy. Keep this small and update as needed.
_MATCH_OVERRIDES = {
    ("steam", "207610"): {
        "hltb": {
            "query": "The Walking Dead A Telltale Games Series",
            "id": 10250,
        },
        "opencritic": {
            "query": "The Walking Dead The Telltale Definitive Series",
            "id": 8244,
        },
    },
}


def _match_for(source, key):
    if not source or not key:
        return None
    return _MATCH_OVERRIDES.get((str(source), str(key)))


def _search_name(name):
    """Normalize a title before sending it to HLTB/OpenCritic.

    Drop trademark marks (including superscript TM), colons and apostrophes;
    apostrophes are removed rather than replaced so contractions stay joined.
    """
    name = (name or "").replace("\u2122", " ")
    name = name.replace("\ufe0e", "").replace("\ufe0f", "")
    name = name.replace("\u1d40", "").replace("\u1d39", "")
    name = name.replace(":", " ").replace("\uff1a", " ")
    for ch in ("'", "\u2019", "\u2018", "\u02bc", "\u2032"):
        name = name.replace(ch, "")
    return re.sub(r"\s+", " ", name).strip()


# --- External lookups -------------------------------------------------------

def _hltb_find_search_url():
    """Discover HLTB's search endpoint from its Next.js bundles (cached)."""
    global _hltb_search_url
    if _hltb_search_url:
        return _hltb_search_url
    try:
        import requests
        r = requests.get(_HLTB_BASE, headers=_HLTB_HEADERS, timeout=15)
        r.raise_for_status()
    except Exception:  # noqa: BLE001
        return None
    for m in re.finditer(r'src="([^"]*_next/static/chunks/[^"]*\.js)"', r.text):
        try:
            s = requests.get(_HLTB_BASE + m.group(1).lstrip("/"),
                             headers=_HLTB_HEADERS, timeout=15).text
        except Exception:  # noqa: BLE001
            continue
        fm = re.search(
            r'fetch\s*\(\s*["\']/api/([a-zA-Z0-9_/]+)[^"\']*["\']\s*,\s*{[^}]*method:\s*["\']POST["\'][^}]*}',
            s, re.S,
        )
        if fm:
            _hltb_search_url = "/api/" + fm.group(1).rstrip("/")
            break
    return _hltb_search_url


def _hltb_lookup(name, match=None):
    """Return {main, mainPlus, url} from HowLongToBeat, or None."""
    hltb_match = (match or {}).get("hltb") or {}
    query = hltb_match.get("query") or name
    search_name = _search_name(query)
    if not search_name:
        return None
    search_url = _hltb_find_search_url()
    if not search_url:
        return None
    try:
        import requests
        init = requests.get(
            _HLTB_BASE + search_url.lstrip("/") + "/init",
            params={"t": int(time.time() * 1000)},
            headers=_HLTB_HEADERS, timeout=15,
        ).json()
    except Exception:  # noqa: BLE001
        return None
    token = init.get("token")
    hpkey = init.get("hpKey")
    hpval = init.get("hpVal")
    if not token:
        return None
    payload = {
        "searchType": "games",
        "searchTerms": search_name.split(),
        "searchPage": 1,
        "size": 20,
        "searchOptions": {
            "games": {
                "userId": 0, "platform": "", "sortCategory": "popular",
                "rangeCategory": "main", "rangeTime": {"min": 0, "max": 0},
                "gameplay": {"perspective": "", "flow": "", "genre": "", "difficulty": ""},
                "rangeYear": {"max": "", "min": ""}, "modifier": "",
            },
            "users": {"sortCategory": "postcount"},
            "lists": {"sortCategory": "follows"},
            "filter": "", "sort": 0, "randomizer": 0,
        },
        "useCache": True,
    }
    # HLTB's anti-bot hp token must also be present as a top-level body field.
    payload[hpkey] = hpval
    hdr = dict(_HLTB_HEADERS)
    hdr.update({
        "Origin": _HLTB_BASE, "Content-Type": "application/json", "Accept": "*/*",
        "x-auth-token": token, "x-hp-key": hpkey, "x-hp-val": hpval,
    })
    try:
        resp = requests.post(_HLTB_BASE + search_url.lstrip("/"),
                             headers=hdr, data=json.dumps(payload), timeout=20)
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:  # noqa: BLE001
        return None
    results = data.get("data") or []
    if not results:
        return None
    target_id = hltb_match.get("id")
    if target_id is not None:
        best = next((r for r in results
                     if str(r.get("game_id")) == str(target_id)), None)
        if best is None:
            logger.warning("HLTB game id %s not found for %r", target_id, query)
            return None
    else:
        best = results[0]
    main = best.get("comp_main")
    main_plus = best.get("comp_plus")
    gid = best.get("game_id")
    if main is None or main_plus is None:
        return None
    return {
        "main": round(main / 3600, 2),
        "mainPlus": round(main_plus / 3600, 2),
        "url": f"https://howlongtobeat.com/game/{gid}",
    }


def _slugify(name):
    s = re.sub(r"[^0-9a-zA-Z]+", "-", name.lower())
    return re.sub(r"-+", "-", s).strip("-")


def _opencritic_lookup(name, match=None):
    """Return {score, url} from OpenCritic, or None."""
    oc_match = (match or {}).get("opencritic") or {}
    query = oc_match.get("query") or name
    search_name = _search_name(query)
    if not search_name:
        return None
    try:
        import requests
        gid = oc_match.get("id")
        best = None
        if gid is None:
            r = requests.get(
                _OPCRITIC_BASE + "/api/game/search?criteria=" + urllib.parse.quote(search_name),
                headers={"Authorization": _OPCRITIC_AUTH, "Accept": "application/json"},
                timeout=15,
            )
            results = r.json()
            if not isinstance(results, list) or not results:
                return None
            best = min(results, key=lambda x: x.get("dist", 1))
            gid = best.get("id")
            if not gid:
                return None
        d = requests.get(
            f"{_OPCRITIC_BASE}/api/game/{gid}",
            headers={"Authorization": _OPCRITIC_AUTH, "Accept": "application/json"},
            timeout=15,
        ).json()
    except Exception:  # noqa: BLE001
        return None
    score = d.get("topCriticScore")
    if score is None:
        return None
    slug = _slugify(d.get("name") or (best.get("name") if best else None) or search_name)
    first_release = d.get("firstReleaseDate")
    release_date = str(first_release)[:10] if first_release else None
    return {"score": round(score),
            "url": f"https://opencritic.com/game/{gid}/{slug}",
            "releaseDate": release_date}


# --- Storage ----------------------------------------------------------------

def _ensure_schema(conn):
    conn.executescript(_SCHEMA)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(title_meta)")}
    if "opencritic_release_date" not in cols:
        conn.execute(
            "ALTER TABLE title_meta ADD COLUMN opencritic_release_date TEXT"
        )
    conn.commit()


def _connect():
    """Open metadata.db, creating its directory and schema if needed."""
    global _schema_path
    path = settings.METADATA_DB
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    if _schema_path != path or os.path.getsize(path) == 0:
        with _schema_lock:
            if _schema_path != path or os.path.getsize(path) == 0:
                try:
                    _ensure_schema(conn)
                except Exception:
                    conn.close()
                    raise
                _schema_path = path
    return conn


def _upsert_game(conn, source, key, name):
    """Record which title a game currently uses. Returns the normalized title."""
    name_key = util.norm_name(name)
    if source and key:
        row = conn.execute(
            "SELECT name, name_key FROM game_meta "
            "WHERE source = ? AND game_key = ?",
            (str(source), str(key)),
        ).fetchone()
        if (row is None or row["name"] != name
                or row["name_key"] != name_key):
            conn.execute(
                "INSERT INTO game_meta (source, game_key, name, name_key) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(source, game_key) DO UPDATE SET "
                "name = excluded.name, name_key = excluded.name_key",
                (str(source), str(key), name, name_key),
            )
    return name_key


def _read_row(conn, name_key):
    return conn.execute(
        "SELECT * FROM title_meta WHERE name_key = ?", (name_key,)
    ).fetchone()


def _row_to_data(row):
    if row is None:
        return {"main": None, "mainPlus": None, "hltbUrl": None,
                "opencritic": None, "opencriticUrl": None}
    return {
        "main": row["hltb_main"],
        "mainPlus": row["hltb_main_plus"],
        "hltbUrl": row["hltb_url"],
        "opencritic": row["opencritic_score"],
        "opencriticUrl": row["opencritic_url"],
    }


def _has_data(data):
    return (data.get("main") is not None
            or data.get("mainPlus") is not None
            or data.get("opencritic") is not None)


def _needs_lazy(row, service):
    """True only if the service has never been attempted for this title."""
    if row is None:
        return True
    return (row[service + "_attempted_at"] is None
            and row[service + "_fetched_at"] is None)


def _service_need(row, service, mode):
    """Decide whether a batch mode should fetch one service."""
    if mode == "all":
        return True
    fetched = row[service + "_fetched_at"] if row is not None else None
    attempted = row[service + "_attempted_at"] if row is not None else None
    if fetched is not None:
        return False          # successful data is kept indefinitely
    if mode == "missing":
        return attempted is None
    if mode == "stale":
        return attempted is not None
    return True               # sync: missing + previously unsuccessful


def _start_fetch(name_key, name, services, match=None):
    services = set(services)
    if not services:
        return
    with _inflight_lock:
        new = {s for s in services if (name_key, s) not in _meta_inflight}
        if not new:
            return
        _meta_inflight.update((name_key, s) for s in new)
    threading.Thread(target=_fetch_worker, args=(name_key, name, new, match),
                     daemon=True).start()


def _any_inflight(name_key):
    with _inflight_lock:
        return any(key == name_key for key, _service in _meta_inflight)


def _fetch_worker(name_key, name, services, match=None):
    try:
        _fetch_game_meta(name_key, name, services, match)
    except Exception:  # noqa: BLE001
        logger.exception("Metadata fetch failed for %s", name)
    finally:
        with _inflight_lock:
            for service in services:
                _meta_inflight.discard((name_key, service))


def _is_refreshing(name_key):
    with _force_lock:
        return name_key in _force_refresh


def _refresh_worker(name_key, name, match=None, source=None, key=None,
                    service=None, service_id=None):
    try:
        _fetch_game_meta(name_key, name, {"hltb", "opencritic"}, match)
    except Exception:  # noqa: BLE001
        logger.exception("Metadata refresh failed for %s", name)
    try:
        ensure_release(source, key, name, service, service_id, force=True)
    except Exception:  # noqa: BLE001
        logger.exception("Release date refresh failed for %s", name)
    finally:
        with _force_lock:
            _force_refresh.discard(name_key)


def _release_worker(source, key, name):
    try:
        ensure_release(source, key, name)
    except Exception:  # noqa: BLE001
        logger.exception("Release date fetch failed for %s", name)


def _fetch_game_meta(name_key, name, services, match=None):
    """Fetch the requested services and persist their results/status."""
    results = {}
    if "hltb" in services:
        try:
            results["hltb"] = _hltb_lookup(name, match)
        except Exception:  # noqa: BLE001
            logger.exception("HowLongToBeat lookup failed for %s", name)
            results["hltb"] = None
    if "opencritic" in services:
        try:
            results["opencritic"] = _opencritic_lookup(name, match)
        except Exception:  # noqa: BLE001
            logger.exception("OpenCritic lookup failed for %s", name)
            results["opencritic"] = None
    _write_results(name_key, name, results)
    return results


def _write_results(name_key, query_name, results):
    if not results:
        return
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO title_meta (name_key, query_name) VALUES (?, ?) "
            "ON CONFLICT(name_key) DO UPDATE SET query_name = excluded.query_name",
            (name_key, query_name),
        )
        now = int(time.time())
        if "hltb" in results:
            data = results["hltb"]
            if data:
                conn.execute(
                    "UPDATE title_meta SET hltb_main = ?, hltb_main_plus = ?, "
                    "hltb_url = ?, hltb_status = 'ok', hltb_fetched_at = ?, "
                    "hltb_attempted_at = ? WHERE name_key = ?",
                    (data.get("main"), data.get("mainPlus"), data.get("url"),
                     now, now, name_key),
                )
            else:
                conn.execute(
                    "UPDATE title_meta SET hltb_attempted_at = ?, "
                    "hltb_status = CASE WHEN hltb_fetched_at IS NULL "
                    "THEN 'not_found' ELSE hltb_status END "
                    "WHERE name_key = ?",
                    (now, name_key),
                )
        if "opencritic" in results:
            data = results["opencritic"]
            if data:
                conn.execute(
                    "UPDATE title_meta SET opencritic_score = ?, "
                    "opencritic_url = ?, opencritic_status = 'ok', "
                    "opencritic_fetched_at = ?, opencritic_attempted_at = ?, "
                    "opencritic_release_date = COALESCE(?, opencritic_release_date) "
                    "WHERE name_key = ?",
                    (data.get("score"), data.get("url"), now, now,
                     data.get("releaseDate"), name_key),
                )
            else:
                conn.execute(
                    "UPDATE title_meta SET opencritic_attempted_at = ?, "
                    "opencritic_status = CASE WHEN opencritic_fetched_at IS NULL "
                    "THEN 'not_found' ELSE opencritic_status END "
                    "WHERE name_key = ?",
                    (now, name_key),
                )
        conn.commit()
    finally:
        conn.close()


def _parse_steam_date(raw):
    """Parse Steam's English release-date string without locale dependence."""
    parts = str(raw).replace(",", " ").split()
    if len(parts) != 3:
        return None
    if parts[0].lower() in _STEAM_MONTHS:
        month, day, year = parts[0], parts[1], parts[2]
    elif parts[1].lower() in _STEAM_MONTHS:
        day, month, year = parts[0], parts[1], parts[2]
    else:
        return None
    try:
        return date(int(year), _STEAM_MONTHS[month.lower()], int(day)).isoformat()
    except ValueError:
        return None


def _steam_release_date(appid):
    """Return the Steam store release date for an appid as ISO, or None."""
    key = str(appid)
    if key in _steam_release_cache:
        return _steam_release_cache[key]
    try:
        import requests
        r = requests.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": key, "l": "english"},
            timeout=15,
        )
        payload = r.json().get(key) or {}
        if not payload.get("success"):
            return None
        data = payload.get("data") or {}
        raw = (data.get("release_date") or {}).get("date")
        if not raw:
            return None
        value = _parse_steam_date(raw)
        if value:
            _steam_release_cache[key] = value
            return value
    except Exception:  # noqa: BLE001
        logger.exception("Steam release date lookup failed for %s", appid)
    return None


def _write_release(source, key, appid, match_source, release_date, release_source):
    now = int(time.time())
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO game_release (source, game_key, steam_appid, match_source, "
            "match_attempted_at, release_date, release_source, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(source, game_key) DO UPDATE SET "
            "steam_appid = COALESCE(excluded.steam_appid, game_release.steam_appid), "
            "match_source = COALESCE(excluded.match_source, game_release.match_source), "
            "match_attempted_at = excluded.match_attempted_at, "
            "release_date = COALESCE(excluded.release_date, game_release.release_date), "
            "release_source = COALESCE(excluded.release_source, game_release.release_source), "
            "fetched_at = excluded.fetched_at",
            (str(source), str(key), appid, match_source, now, release_date,
             release_source, now),
        )
        conn.commit()
    finally:
        conn.close()


def ensure_release(source, key, name, service=None, service_id=None, force=False):
    """Resolve and persist a release date for one game."""
    name = (name or "").strip()
    if not name or not source or not key:
        return None
    source = str(source)
    key = str(key)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM game_release WHERE source = ? AND game_key = ?",
            (source, key),
        ).fetchone()
    finally:
        conn.close()
    if row and row["release_date"] and row["steam_appid"] and not force:
        return dict(row)

    appid = row["steam_appid"] if row else None
    match_source = row["match_source"] if row else None
    if not appid or force:
        match = cover_art.resolve_steam_appid(
            name, source=source, key=key, service=service,
            service_id=service_id,
        )
        if match:
            appid = match.get("steam_appid")
            match_source = match.get("match_source")
        elif row and row["steam_appid"]:
            appid = row["steam_appid"]
            match_source = row["match_source"]

    release_date = None
    release_source = None
    if appid:
        release_date = _steam_release_date(appid)
        if release_date:
            release_source = "steam"

    if not release_date:
        name_key = util.norm_name(name)
        conn = _connect()
        try:
            tm = conn.execute(
                "SELECT opencritic_release_date FROM title_meta WHERE name_key = ?",
                (name_key,),
            ).fetchone()
        finally:
            conn.close()
        cached = tm["opencritic_release_date"] if tm else None
        if force or not cached:
            oc = _opencritic_lookup(name, _match_for(source, key))
            if oc:
                if oc.get("releaseDate"):
                    cached = oc["releaseDate"]
                _write_results(name_key, name, {"opencritic": oc})
        if cached:
            release_date = cached
            release_source = "opencritic"

    _write_release(source, key, appid, match_source, release_date, release_source)
    return {"release_date": release_date, "release_source": release_source,
            "steam_appid": appid, "match_source": match_source}


def attach_release_dates(games):
    """Attach release fields for display/sorting from metadata.db."""
    if not games:
        return
    for game in games:
        game["releaseDate"] = None
        game["releaseTimestamp"] = int(game.get("addedAtRaw") or 0)
        game["releaseSource"] = None
    if not os.path.isfile(settings.METADATA_DB):
        return
    try:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT source, game_key, release_date, release_source "
                "FROM game_release"
            ).fetchall()
            oc_rows = conn.execute(
                "SELECT gm.source, gm.game_key, tm.opencritic_release_date "
                "FROM game_meta gm "
                "JOIN title_meta tm ON tm.name_key = gm.name_key "
                "WHERE tm.opencritic_release_date IS NOT NULL"
            ).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("Cannot read release dates")
        return
    by_game = {(r["source"], str(r["game_key"])): r for r in rows}
    oc_by_game = {(r["source"], str(r["game_key"])): r["opencritic_release_date"]
                  for r in oc_rows}
    for game in games:
        key = (game.get("source"), str(game.get("key")))
        row = by_game.get(key)
        date = row["release_date"] if row else None
        source = row["release_source"] if row else None
        if not date:
            date = oc_by_game.get(key)
            if date:
                source = "opencritic"
        if date:
            game["releaseDate"] = util.parse_iso_date(date)
            ts = util.iso_date_timestamp(date)
            if ts is not None:
                game["releaseTimestamp"] = ts
            game["releaseSource"] = source


# --- Public API -------------------------------------------------------------

def lookup(name, source=None, key=None, force_pending=False):
    """Return {'status': 'ready'|'pending', 'data': {...}} for a game."""
    name = (name or "").strip()
    if not name:
        return {"status": "ready", "data": {}}
    name_key = util.norm_name(name)
    match = _match_for(source, key)
    if force_pending and _is_refreshing(name_key):
        return {"status": "pending"}
    conn = _connect()
    try:
        _upsert_game(conn, source, key, name)
        conn.commit()
        row = _read_row(conn, name_key)
    finally:
        conn.close()

    services = set()
    if _needs_lazy(row, "hltb"):
        services.add("hltb")
    if _needs_lazy(row, "opencritic"):
        services.add("opencritic")
    if services:
        _start_fetch(name_key, name, services, match)

    data = _row_to_data(row)
    if _has_data(data):
        return {"status": "ready", "data": data}
    if services or _any_inflight(name_key):
        return {"status": "pending"}
    return {"status": "ready", "data": data}


def ensure_async(source, key, name):
    """Link a game to its title and prefetch missing services in the background."""
    name = (name or "").strip()
    if not name:
        return
    name_key = util.norm_name(name)
    match = _match_for(source, key)
    try:
        conn = _connect()
        try:
            _upsert_game(conn, source, key, name)
            conn.commit()
            row = _read_row(conn, name_key)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("Cannot record metadata for %s", name)
        return

    services = set()
    if _needs_lazy(row, "hltb"):
        services.add("hltb")
    if _needs_lazy(row, "opencritic"):
        services.add("opencritic")
    if services:
        _start_fetch(name_key, name, services, match)
    threading.Thread(target=_release_worker, args=(source, key, name),
                     daemon=True).start()


def refresh_async(source, key, name, service=None, service_id=None):
    """Force HLTB, OpenCritic, and release-date refreshes for a game."""
    name = (name or "").strip()
    if not name:
        return False
    name_key = util.norm_name(name)
    match = _match_for(source, key)
    try:
        conn = _connect()
        try:
            _upsert_game(conn, source, key, name)
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("Cannot record metadata for %s", name)
        return False
    with _force_lock:
        if name_key in _force_refresh:
            return True
        _force_refresh.add(name_key)
    threading.Thread(target=_refresh_worker,
                     args=(name_key, name, match, source, key,
                           service, service_id),
                     daemon=True).start()
    return True


def attach_scores(games):
    """Attach hltbMain/opencritic fields to game dicts for UI sorting."""
    if not games:
        return
    for game in games:
        game["hltbMain"] = None
        game["opencritic"] = None
    if not os.path.isfile(settings.METADATA_DB):
        return
    try:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT gm.source, gm.game_key, tm.hltb_main, "
                "tm.opencritic_score "
                "FROM game_meta gm "
                "JOIN title_meta tm ON tm.name_key = gm.name_key"
            ).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("Cannot read metadata scores")
        return
    by_game = {(r["source"], str(r["game_key"])): r for r in rows}
    for game in games:
        row = by_game.get((game.get("source"), str(game.get("key"))))
        if row is not None:
            game["hltbMain"] = row["hltb_main"]
            game["opencritic"] = row["opencritic_score"]


# --- Batch CLI --------------------------------------------------------------

def setup_logging(verbose=False):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=settings.LOG_FORMAT,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Fill and refresh HLTB/OpenCritic metadata and release dates "
                    "in metadata.db.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sync", action="store_true",
                      help="Fetch missing data and retry unsuccessful attempts "
                           "(default).")
    mode.add_argument("--missing", action="store_true",
                      help="Only services never attempted.")
    mode.add_argument("--stale", action="store_true",
                      help="Only services with a previous unsuccessful attempt.")
    mode.add_argument("--all", "--force", dest="all", action="store_true",
                      help="Re-fetch every service, including successful data.")
    parser.add_argument("-ld", "--lutris-database", default=settings.LUTRIS_DATABASE,
                        help="Path to the Lutris SQLite database "
                             "(default: %(default)s).")
    parser.add_argument("--source", choices=("lutris", "steam", "emulator"),
                        help="Limit games to one source.")
    parser.add_argument("--limit", type=int,
                        help="Process at most N titles/games.")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="Seconds between titles (default: 1).")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be fetched without network or "
                             "metadata updates.")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    if args.delay < 0:
        parser.error("--delay must be >= 0")
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be >= 0")

    setup_logging(args.verbose)
    settings.LUTRIS_DATABASE = args.lutris_database
    mode_name = ("all" if args.all else
                 "missing" if args.missing else
                 "stale" if args.stale else "sync")

    import library
    try:
        games = library.get_all() or []
    except Exception:  # noqa: BLE001
        logger.exception("Could not build the game library")
        return 1
    if args.source:
        games = [g for g in games if g.get("source") == args.source]

    titles = {}
    for g in games:
        name = (g.get("name") or "").strip()
        if not name:
            continue
        name_key = util.norm_name(name)
        entry = titles.setdefault(name_key, {"name": name, "games": []})
        entry["games"].append(g)

    if not titles:
        print("No games found.")
        return 0

    try:
        conn = _connect()
        try:
            rows = {r["name_key"]: r
                    for r in conn.execute("SELECT * FROM title_meta")}
            release_rows = {(r["source"], str(r["game_key"])): r
                            for r in conn.execute("SELECT * FROM game_release")}
            if not args.dry_run:
                for entry in titles.values():
                    for g in entry["games"]:
                        _upsert_game(conn, g.get("source"), g.get("key"),
                                     g.get("name"))
                conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Cannot open metadata database")
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    planned = []
    for name_key, entry in sorted(titles.items(),
                                  key=lambda item: item[1]["name"].lower()):
        services = {service for service in ("hltb", "opencritic")
                    if _service_need(rows.get(name_key), service, mode_name)}
        if services:
            planned.append((name_key, entry, services))
    if args.limit is not None:
        planned = planned[:args.limit]

    release_planned = []
    for g in games:
        name = (g.get("name") or "").strip()
        if not name:
            continue
        row = release_rows.get((str(g.get("source")), str(g.get("key"))))
        needs_date = row is None or not row["release_date"]
        needs_match = (g.get("source") == "lutris"
                       and (row is None or not row["steam_appid"]))
        if args.all or needs_date or needs_match:
            release_planned.append(g)
    if args.limit is not None:
        release_planned = release_planned[:args.limit]

    print(f"Metadata DB: {settings.METADATA_DB}")
    print(f"Mode: {mode_name}; games: {len(games)}; unique titles: {len(titles)}; "
          f"titles to fetch: {len(planned)}; release dates to fetch: "
          f"{len(release_planned)}")

    if args.dry_run:
        for _name_key, entry, services in planned:
            print(f"  {entry['name']}: {', '.join(sorted(services))}")
        for g in release_planned:
            print(f"  release: {g.get('name')} ({g.get('source')})")
        return 0

    if not planned and not release_planned:
        print("Nothing to fetch.")
        return 0

    counts = {"hltb": {"ok": 0, "not_found": 0},
              "opencritic": {"ok": 0, "not_found": 0}}
    for index, (name_key, entry, services) in enumerate(planned, 1):
        print(f"[{index}/{len(planned)}] {entry['name']}: "
              f"{', '.join(sorted(services))}")
        match = None
        for game in entry["games"]:
            match = _match_for(game.get("source"), game.get("key"))
            if match:
                break
        try:
            results = _fetch_game_meta(name_key, entry["name"], services, match)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to store metadata for %s", entry["name"])
            continue
        for service, data in results.items():
            counts[service]["ok" if data else "not_found"] += 1
        if args.delay and index < len(planned):
            time.sleep(args.delay)

    for service in ("hltb", "opencritic"):
        result = counts[service]
        print(f"{service}: {result['ok']} ok, {result['not_found']} not found")

    release_counts = {"steam": 0, "opencritic": 0, "none": 0}
    for index, game in enumerate(release_planned, 1):
        print(f"[release {index}/{len(release_planned)}] {game.get('name')}")
        try:
            result = ensure_release(
                game.get("source"), game.get("key"), game.get("name"),
                service=game.get("service"),
                service_id=game.get("service_id"),
                force=args.all,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Failed to store release date for %s",
                             game.get("name"))
            release_counts["none"] += 1
            continue
        source = (result or {}).get("release_source")
        release_counts[source if source in release_counts else "none"] += 1
        if args.delay and index < len(release_planned):
            time.sleep(args.delay)

    if release_planned:
        print(f"release dates: {release_counts['steam']} steam, "
              f"{release_counts['opencritic']} opencritic, "
              f"{release_counts['none']} missing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
