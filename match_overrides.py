#!/usr/bin/env python3
"""Shared hardcoded overrides for ambiguous game matches.

Entries are keyed either by source/key or by normalized display name. Each
consumer reads the keys it understands (``hltb``, ``opencritic``, ``art``,
``art_urls``), so the same table can serve metadata, release dates and artwork
lookups.

Name keys are matched with :func:`util.norm_name`, making lookups insensitive to
case, punctuation and repeated whitespace.
"""

import util


MATCH_OVERRIDES = {
    # Steam 207610 is the 2012 Season One game. HLTB has the exact entry (10250);
    # OpenCritic's available entry is the Definitive Series (8244), used as the
    # closest available proxy.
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
    # Emulator ROM names are often shortened. Use the full title for artwork.
    ("name", "tears of the kingdom"): {
        "art": "The Legend of Zelda: Tears of the Kingdom",
    },
    # HLTB search conflates the 2005 and 2018 God of War games.
    ("name", "god of war 2018"): {
        "hltb": {
            "query": "God of War",
            "id": 38050,
        },
    },
    # Halo Infinite's Steam base app uses multiplayer-branded cover art, while
    # the campaign DLC has no portrait library image. Use campaign key art for
    # this Lutris entry so it does not inherit the multiplayer cover.
    ("lutris", "halo-infinite"): {
        "art_urls": {
            "cover": "https://cdn2.steamgriddb.com/grid/5e6f4ecb84c2cef4254267d8479a3fb4.png",
            "banner": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1708091/capsule_616x353.jpg",
        },
    },
}


def by_source_key(source, key):
    """Return an override for a source/key pair, or None."""
    if not source or not key:
        return None
    return MATCH_OVERRIDES.get((str(source), str(key)))


def by_name(name):
    """Return an override for a display name, matched case-insensitively."""
    if not name:
        return None
    return MATCH_OVERRIDES.get(("name", util.norm_name(name)))


def lookup(source=None, key=None, name=None):
    """Return the most specific override available."""
    return by_source_key(source, key) or by_name(name)


def art_name(name):
    """Return the artwork search name for a title, or the title unchanged."""
    entry = by_name(name) or {}
    return entry.get("art") or name


def art_urls(source, key):
    """Return direct artwork URL overrides for a source/key pair."""
    entry = by_source_key(source, key) or {}
    urls = entry.get("art_urls")
    return urls if isinstance(urls, dict) else {}
