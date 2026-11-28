#!/usr/bin/env python3
"""Small shared helpers: value formatting, name normalization and SQLite checks."""

import re
from datetime import date, datetime, timezone


def parse_playtime(raw):
    """Lutris stores playtime as decimal hours. Return a readable string."""
    if raw is None:
        return None
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        return None
    if hours < 0:
        return None
    total_min = int(round(hours * 60))
    if total_min < 1:
        return "< 1 min"
    if total_min < 60:
        return f"{total_min} min"
    h, m = divmod(total_min, 60)
    if m:
        return f"{h} h {m} m"
    return f"{h} h"


def minutes_to_hours(minutes):
    """Convert Steam-style minutes to Lutris-style decimal hours."""
    if minutes is None:
        return None
    try:
        return float(minutes) / 60.0
    except (TypeError, ValueError):
        return None


def parse_lastplayed(raw):
    """Format a unix timestamp as e.g. 'May 12, 2026' (or None)."""
    if not raw:
        return None
    try:
        ts = int(raw)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    dt = datetime.fromtimestamp(ts)
    # e.g. "May 12, 2026" (no leading zero on the day)
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"


def parse_iso_date(raw):
    """Format an ISO date (YYYY-MM-DD...) as e.g. 'May 12, 2026'."""
    if not raw:
        return None
    try:
        d = date.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError):
        return None
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def iso_date_timestamp(raw):
    """Return midnight UTC for an ISO date as a unix timestamp."""
    if not raw:
        return None
    try:
        d = date.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError):
        return None
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def parse_size(size_bytes):
    """Return a human-readable size from a byte count."""
    if size_bytes is None:
        return None
    try:
        b = int(size_bytes)
    except (TypeError, ValueError):
        return None
    if b < 0:
        return None
    if b < 1024:
        return f"{b} B"
    if b < 1024 ** 2:
        return f"{b / 1024:.1f} KB"
    if b < 1024 ** 3:
        return f"{b / 1024 ** 2:.1f} MB"
    if b < 1024 ** 4:
        return f"{b / 1024 ** 3:.1f} GB"
    return f"{b / 1024 ** 4:.2f} TB"


def norm_name(s):
    """Normalize a name for fuzzy matching."""
    s = s.lower()
    s = re.sub(r"[^0-9a-z]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_SMALL_WORDS = {"of", "the", "and", "a", "an", "in", "on", "for", "at", "to"}

# Multi-letter gaming acronyms that should stay uppercase (e.g. AAA, VR, RPG).
_ACRONYMS = {
    "aaa", "vr", "rpg", "jrpg", "mmo", "rts", "fps", "goty", "moba", "dlc",
    "dlcs", "nsfw", "pc", "dnd", "crt", "hdr", "4k", "2d", "3d", "gb", "gba",
    "gbc", "nds", "3ds", "n64", "nes", "snes", "psx", "ps2", "ps3", "ps4",
    "ps5", "xbox", "switch", "nsp", "wii", "gcn", "dc", "sat", "md", "sms",
    "app", "api", "id", "url", "ui", "ux",
}


def title_case_category(name):
    """Normalize a collection name to Category case.

    Short/acronym forms (e.g. ``AAA``, ``VR``, ``RPG``) are kept uppercase;
    everything else is Title Cased (e.g. ``ROGUELIKE`` -> ``Roguelike``).
    """
    words = re.split(r"\s+", name.strip())
    out = []
    for idx, w in enumerate(words):
        if not w:
            continue
        low = w.lower()
        if idx > 0 and low in _SMALL_WORDS:
            out.append(low)
        elif (len(w) <= 3 and w.isalpha() and w.upper() == w) or low in _ACRONYMS:
            out.append(w.upper())
        else:
            out.append(w[0].upper() + w[1:].lower())
    return " ".join(out)


def match_category(collection_name, lutris_cats):
    """Best-match a Steam collection name to a Lutris category (or None)."""
    cn = norm_name(collection_name)
    best, best_score = None, 0.0
    for cat in lutris_cats:
        cand = norm_name(cat)
        if cand == cn:
            return cat
        c, g = set(cn.split()), set(cand.split())
        union = len(c | g)
        if not union:
            continue
        score = len(c & g) / union
        if score > best_score:
            best, best_score = cat, score
    return best if best_score >= 0.6 else None


def column_exists(conn, table, column):
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    return column in cols


def table_exists(conn, table):
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (table,)
    ).fetchone()
    return row is not None
