#!/usr/bin/env python3
"""Resolve cover/banner artwork for each source.

Each resolver returns a local file path when the art is available. When it is
missing, the resolver kicks off a background download (for Steam/emulator) and
returns None so the caller can serve a placeholder. ``kind`` is "cover" or
"banner"; callers validate it.
"""

import os

import settings
import steam_source
import emulator_source


def lutris(slug, kind):
    """Path to a Lutris cover/banner, or None."""
    base = settings.COVER_PATH if kind == "cover" else settings.BANNER_PATH
    filepath = os.path.join(base, slug + ".jpg")
    return filepath if os.path.isfile(filepath) else None


def steam(appid, kind, name=None):
    """Path to Steam art (librarycache or steamcache), or None (triggers fetch)."""
    art = steam_source.find_steam_art(settings.STEAM_ROOT, appid, kind)
    if art:
        return art
    steam_source.ensure_steam_art_async(settings.STEAM_ROOT, appid, kind, name)
    return None


def emulator(key, kind, name):
    """Path to cached emulator art, or None (triggers a SteamGridDB fetch)."""
    art = emulator_source.find_emulator_art(key, kind)
    if art:
        return art
    emulator_source.ensure_emulator_art_async(key, name, kind)
    return None
