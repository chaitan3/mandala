#!/usr/bin/env python3
"""HowLongToBeat / OpenCritic metadata lookups, cached in memory.

No disk persistence: results live for the lifetime of the server process. The
public entry point is :func:`lookup`, which returns a ready/pending result and
starts a background fetch on a miss.
"""

import re
import json
import time
import base64
import logging
import threading
import urllib.parse

import util

logger = logging.getLogger(__name__)

_meta_cache = {}          # normalized name -> data dict
_meta_inflight = set()    # normalized names currently being fetched (dedup)
_hltb_search_url = None   # HLTB's search endpoint, discovered from its JS (cached)

# OpenCritic's public client API key (as embedded in the opencritic.com SPA).
_OPCRITIC_API_KEY = "GkAFGoQOVHzhQzZIuXkh9pe94AlYH2yt"
_OPCRITIC_BASE = "https://api.opencritic.com"
_OPCRITIC_AUTH = "Bearer " + base64.b64encode(_OPCRITIC_API_KEY.encode()).decode()

_HLTB_BASE = "https://howlongtobeat.com/"
_HLTB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
_HLTB_HEADERS = {"User-Agent": _HLTB_UA, "Referer": _HLTB_BASE}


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


def _hltb_lookup(name):
    """Return {main, mainPlus, url} from HowLongToBeat, or None."""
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
        "searchTerms": name.split(),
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


def _opencritic_lookup(name):
    """Return {score, url} from OpenCritic, or None."""
    try:
        import requests
        r = requests.get(
            _OPCRITIC_BASE + "/api/game/search?criteria=" + urllib.parse.quote(name),
            headers={"Authorization": _OPCRITIC_AUTH, "Accept": "application/json"},
            timeout=15,
        )
        results = r.json()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(results, list) or not results:
        return None
    best = min(results, key=lambda x: x.get("dist", 1))
    gid = best.get("id")
    if not gid:
        return None
    try:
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
    slug = _slugify(d.get("name") or best.get("name") or name)
    return {"score": round(score), "url": f"https://opencritic.com/game/{gid}/{slug}"}


def _fetch_game_meta(norm, name):
    """Fetch HLTB + OpenCritic for a game and cache the result (background thread)."""
    data = {"main": None, "mainPlus": None, "hltbUrl": None,
            "opencritic": None, "opencriticUrl": None}
    try:
        hltb = _hltb_lookup(name)
        if hltb:
            data["main"] = hltb.get("main")
            data["mainPlus"] = hltb.get("mainPlus")
            data["hltbUrl"] = hltb.get("url")
    except Exception:  # noqa: BLE001
        logger.exception("HowLongToBeat lookup failed for %s", name)
    try:
        oc = _opencritic_lookup(name)
        if oc:
            data["opencritic"] = oc.get("score")
            data["opencriticUrl"] = oc.get("url")
    except Exception:  # noqa: BLE001
        logger.exception("OpenCritic lookup failed for %s", name)
    _meta_cache[norm] = data
    _meta_inflight.discard(norm)


def lookup(name):
    """Return {'status': 'ready'|'pending', 'data': {...}} for a game name."""
    name = (name or "").strip()
    if not name:
        return {"status": "ready", "data": {}}
    norm = util.norm_name(name)
    if norm in _meta_cache:
        return {"status": "ready", "data": _meta_cache[norm]}
    if norm not in _meta_inflight:
        _meta_inflight.add(norm)
        threading.Thread(target=_fetch_game_meta, args=(norm, name), daemon=True).start()
    return {"status": "pending"}
