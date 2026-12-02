#!/usr/bin/env python3

import re
import os
import sys
import argparse
import logging
import threading
import sqlite3
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import settings
import cover_art
import match_overrides
import util

logger = logging.getLogger(__name__)


# --- Lutris library reading / serving ---------------------------------------

def connect_db():
    """Open the Lutris database read-only, or return None if it doesn't exist."""
    if not os.path.isfile(settings.LUTRIS_DATABASE):
        return None
    conn = sqlite3.connect(f"file:{settings.LUTRIS_DATABASE}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def games_root():
    """Directory that relative exe paths are resolved against, or None."""
    return Path(settings.GAMES_ROOT) if settings.GAMES_ROOT else None


def get_games(conn, name_filter=None, category=None, hidden=False):
    """Return a list of games, optionally filtered by search name and category."""
    where = []
    params = []

    if util.column_exists(conn, "games", "hidden"):
        where.append("g.hidden = ?")
        params.append(1 if hidden else 0)

    if name_filter:
        where.append("g.name LIKE ?")
        params.append(f"%{name_filter}%")

    join = ""
    if category is not None:
        join = ("JOIN games_categories gc ON gc.game_id = g.id "
                "JOIN categories c ON c.id = gc.category_id")
        where.append("c.name = ?")
        params.append(category)

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    installed_col = ("g.installed_at"
                     if util.column_exists(conn, "games", "installed_at")
                     else "NULL")
    sql = ("SELECT g.id, g.slug, g.name, g.playtime, g.lastplayed, g.year, g.platform, "
           "g.service, g.service_id, " + installed_col + " AS installed_at "
           "FROM games g {join}{where} ORDER BY g.name COLLATE NOCASE").format(
        join=join, where=where_sql)

    rows = conn.execute(sql, params).fetchall()
    return rows


def lutris_dict(g):
    """Map a Lutris games row to the normalized game dict."""
    return {
        "source": "lutris",
        "key": g["slug"],
        "slug": g["slug"],
        "name": g["name"],
        # Lutris stores playtime as decimal hours.
        "playtime": util.parse_playtime(g["playtime"]),
        "playtimeRaw": g["playtime"],
        "lastplayed": util.parse_lastplayed(g["lastplayed"]),
        "lastplayedRaw": g["lastplayed"],
        "size": None,
        "sizeBytes": None,
        "completedAt": None,
        "completedAtRaw": None,
        "year": g["year"],
        "platform": g["platform"],
        "service": g["service"],
        "service_id": g["service_id"],
        "addedAtRaw": g["installed_at"],
        "addedAt": util.parse_lastplayed(g["installed_at"]),
        "categories": [],
    }


def category_names(conn):
    rows = conn.execute("SELECT name FROM categories").fetchall()
    return [r["name"] for r in rows]


def load_lutris_games(conn, name_filter=None):
    """Return Lutris game dicts with categories and sidecar overrides."""
    rows = get_games(conn, name_filter=name_filter)
    cats_by_game = {}
    for r in conn.execute(
        "SELECT gc.game_id, c.name FROM games_categories gc "
        "JOIN categories c ON c.id = gc.category_id"
    ):
        cats_by_game.setdefault(r["game_id"], []).append(r["name"])
    completed = get_completed_map()
    sizes = get_size_map()
    result = []
    for g in rows:
        d = lutris_dict(g)
        d["categories"] = cats_by_game.get(g["id"], [])
        size = sizes.get(g["slug"])
        d["sizeBytes"] = size
        d["size"] = util.parse_size(size)
        ts = completed.get(g["slug"])
        d["completedAtRaw"] = ts
        d["completedAt"] = util.parse_lastplayed(ts)
        result.append(d)
    return result


def compute_size_async(slug, exe_rel):
    """Compute a game's size in a background thread and store it in lutris.db."""
    def worker():
        try:
            root_dir = _root_from_exe_rel(exe_rel, games_root())
            if root_dir is None:
                logger.warning("Could not locate game root folder for %s", exe_rel)
                return
            size = _dir_size(root_dir)
            set_size(slug, size)
            logger.info("Computed size for %s: %s bytes", slug, size)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to compute size for %s", slug)
    threading.Thread(target=worker, daemon=True).start()


def setup_logging(verbose=True):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format=settings.LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)]
    )


def get_or_create_category(conn, cur, category_name):
    cur.execute("SELECT id FROM categories WHERE name = ?", (category_name,))
    row = cur.fetchone()
    if row:
        logger.debug("Found existing category '%s' with ID %d", category_name, row[0])
        return row[0]
    cur.execute("INSERT INTO categories (name) VALUES (?)", (category_name,))
    conn.commit()
    logger.info("Created new category '%s' with ID %d", category_name, cur.lastrowid)
    return cur.lastrowid


def _column_exists(conn, table, column):
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any(row[1] == column for row in rows)
    except sqlite3.Error:
        return False


def slugify(game):
    """Convert a game name into a Lutris slug."""
    slug = re.sub(r"[^0-9A-Za-z']", " ", game)
    slug = slug.replace("'", "")
    slug = re.sub(r"\s+", "-", slug).strip("-").lower()
    return slug


def _fetch_cover_art(slug, name=None, force=False):
    """Download cover and banner art in a background thread (best-effort)."""
    auth = cover_art.get_api_key()
    overrides = match_overrides.art_urls("lutris", slug)
    if not auth and not overrides:
        logger.warning("No SteamGridDB API key found, skipping cover art")
        return {"cover": False, "banner": False}
    results = {"cover": False, "banner": False}
    if force or settings.FETCH_COVER_ART:
        if auth or overrides.get("cover"):
            results["cover"] = cover_art.download_cover(
                slug, auth, search_name=name, force=force)
    if force or settings.FETCH_BANNER_ART:
        if auth or overrides.get("banner"):
            results["banner"] = cover_art.download_banner(
                slug, auth, search_name=name, force=force)
    return results


def _db_game_name(slug):
    """Return the current Lutris display name for a slug, if available."""
    conn = connect_db()
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT name FROM games WHERE slug = ?", (slug,)).fetchone()
        return row["name"] if row else None
    except sqlite3.Error:
        logger.exception("Cannot read Lutris name for %s", slug)
        return None
    finally:
        conn.close()


def refresh_art(slug, name=None):
    """Force-refresh a Lutris game's art using its current display name."""
    # pga.db is authoritative; the client's cached name may be stale after a
    # rename made in Lutris.
    return _fetch_cover_art(slug, name=_db_game_name(slug) or name, force=True)


def add_game(conn, cur, game_name=None, exe=None, category=settings.DEFAULT_CATEGORY,
             yml_dir=settings.LUTRIS_YML_DIR, fetch_cover=True, logger=logger):
    """Add a single game to the Lutris database, mirroring Lutris's own import logic.

    Args:
        conn: sqlite3 connection (writable).
        cur: sqlite3 cursor.
        game_name: Display name for the game. If None, derived from exe filename.
        exe: Absolute path to the executable.
        category: Category name to assign (created if missing). Pass None/"" to skip.
        yml_dir: Directory to write the Lutris yml config.
        fetch_cover: Whether to fetch cover/banner art.

    Returns:
        (slug, added) where added is True if the game was inserted, False if it
        already existed.
    """
    ts = int(datetime.utcnow().timestamp())
    working_dir = str(Path(exe).parents[0])

    if not game_name:
        game_name = os.path.basename(exe)
    game = re.sub(r"\..*", "", game_name)
    game = re.sub(r"\s+", " ", game).strip(" ")
    slug = slugify(game)

    cur.execute("SELECT id FROM games WHERE slug = ?", (slug,))
    if cur.fetchone():
        logger.debug("Skipping existing game: %s (%s)", game, slug)
        return slug, False

    cur.execute("SELECT MAX(id) FROM games")
    game_id = (cur.fetchone()[0] or 0) + 1

    config_file = '{slug}-{ts}'.format(slug=slug, ts=ts)
    os.makedirs(yml_dir, exist_ok=True)
    config_file_path = os.path.join(yml_dir, "{}.yml".format(config_file))
    wine_prefix = os.path.expanduser("~/.wine/" + slug)
    config = {
        "wine": {},
        "game": {
            "exe": exe,
            "prefix": wine_prefix,
            "working_dir": working_dir
        },
        "system": {}
    }

    values = {
        "id": game_id,
        "name": game,
        "slug": slug,
        "installer_slug": None,
        "parent_slug": None,
        "platform": "Windows",
        "runner": "wine",
        "executable": None,
        "directory": "",
        "updated": None,
        "lastplayed": 0,
        "installed": 1,
        "installed_at": ts,
        "year": None,
        "configpath": config_file,
        "has_custom_banner": None,
        "has_custom_icon": None,
        "playtime": None,
        "service": None,
        "service_id": None
    }
    # 'hidden' may not exist in some Lutris schemas
    if _column_exists(conn, "games", "hidden"):
        values["hidden"] = 0

    try:
        import yaml
    except ImportError:
        raise RuntimeError(
            "PyYAML is required to add games. Install it with: pip install pyyaml"
        )
    with open(config_file_path, 'w') as f:
        yaml.dump(config, f, default_flow_style=False)
    logger.debug("Wrote YML config to %s", config_file_path)

    query = "INSERT INTO games ({columns}) VALUES ({placeholders})".format(
        columns=','.join(values.keys()),
        placeholders=','.join('?' * len(values))
    )
    cur.execute(query, list(values.values()))
    conn.commit()

    logger.info("Added game to database: %s (%s) with ID %d", game, slug, game_id)

    if fetch_cover:
        threading.Thread(target=_fetch_cover_art, args=(slug, game), daemon=True).start()

    if category:
        category_id = get_or_create_category(conn, cur, category)
        cur.execute("INSERT INTO games_categories (game_id, category_id) VALUES (?, ?)",
                    (game_id, category_id))
        conn.commit()
        logger.debug("Added game %s to category '%s'", slug, category)

    return slug, True


# --- Lutris overrides sidecar (lutris.db in the app data dir) ---------------

def _connect_extra():
    """Open the Lutris overrides sidecar, creating its directory if needed."""
    dbpath = settings.LUTRIS_EXTRA_DB
    parent = os.path.dirname(dbpath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        conn = sqlite3.connect(dbpath)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception as exc:  # noqa: BLE001
        logger.error("Cannot open Lutris extra db %s: %s", dbpath, exc)
        return None


def ensure_extra_table(conn):
    """Create the lutris_extra table if it does not already exist."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lutris_extra ("
        "  slug TEXT PRIMARY KEY,"
        "  size_bytes INTEGER,"
        "  completed_at INTEGER"
        ")"
    )


def get_completed_map():
    """Return {slug: completed_at} for all Lutris override rows."""
    conn = _connect_extra()
    if conn is None:
        return {}
    try:
        ensure_extra_table(conn)
        conn.commit()
        rows = conn.execute("SELECT slug, completed_at FROM lutris_extra").fetchall()
        return {r["slug"]: r["completed_at"] for r in rows}
    finally:
        conn.close()


def get_size_map():
    """Return {slug: size_bytes} for all Lutris override rows."""
    conn = _connect_extra()
    if conn is None:
        return {}
    try:
        ensure_extra_table(conn)
        conn.commit()
        rows = conn.execute("SELECT slug, size_bytes FROM lutris_extra").fetchall()
        return {r["slug"]: r["size_bytes"] for r in rows}
    finally:
        conn.close()


def set_completed(slug, ts):
    """Upsert completed_at (may be None) for a Lutris slug."""
    conn = _connect_extra()
    if conn is None:
        raise RuntimeError("Cannot open Lutris extra database")
    try:
        ensure_extra_table(conn)
        conn.execute(
            "INSERT INTO lutris_extra (slug, completed_at) VALUES (?, ?) "
            "ON CONFLICT(slug) DO UPDATE SET completed_at = excluded.completed_at",
            (slug, ts),
        )
        conn.commit()
    finally:
        conn.close()


def fix_lastplayed(database=None, dry_run=False):
    """Move Lutris lastplayed up to completed_at where missing or earlier."""
    database = database or settings.LUTRIS_DATABASE
    completed = get_completed_map()
    if not completed:
        logger.info("No completion overrides found")
        return 0
    if not os.path.isfile(database):
        logger.error("Cannot open database: %s", database)
        return 0

    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    updates = []
    try:
        for slug, ts in completed.items():
            if not ts or ts <= 0:
                continue
            row = conn.execute(
                "SELECT id, lastplayed FROM games WHERE slug = ?", (slug,)
            ).fetchone()
            if row is None:
                continue
            last = row["lastplayed"] or 0
            if last and last >= ts:
                continue
            updates.append((row["id"], slug, last, ts))

        if not updates:
            logger.info("No last-played dates need updating")
            return 0

        for _game_id, slug, last, ts in updates:
            logger.info(
                "%s: lastplayed %s -> %s", slug,
                (datetime.fromtimestamp(last).strftime("%Y-%m-%d")
                 if last else "never"),
                datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
            )
        if dry_run:
            logger.info("Dry run: %d game(s) would be updated", len(updates))
            return len(updates)

        backup = f"{database}.bak-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        shutil.copy2(database, backup)
        for game_id, _slug, _last, ts in updates:
            conn.execute(
                "UPDATE games SET lastplayed = ? WHERE id = ?",
                (ts, game_id),
            )
        conn.commit()
        logger.info("Updated %d last-played date(s); backup: %s",
                    len(updates), backup)
        return len(updates)
    finally:
        conn.close()


def set_size(slug, size):
    """Cache a computed size for a Lutris slug."""
    conn = _connect_extra()
    if conn is None:
        return
    try:
        ensure_extra_table(conn)
        conn.execute(
            "INSERT INTO lutris_extra (slug, size_bytes) VALUES (?, ?) "
            "ON CONFLICT(slug) DO UPDATE SET size_bytes = excluded.size_bytes",
            (slug, int(size) if size is not None else None),
        )
        conn.commit()
    finally:
        conn.close()


def _dir_size(path):
    """Recursively sum the size of all files under a directory."""
    total = 0
    for base, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


def _read_yml_exe(yml_dir, configpath):
    """Read the absolute exe path from a game's Lutris yml config."""
    if not configpath:
        return None
    yml_path = os.path.join(yml_dir, configpath + ".yml")
    if not os.path.isfile(yml_path):
        return None
    try:
        import yaml
        with open(yml_path) as f:
            data = yaml.safe_load(f)
        return (data or {}).get("game", {}).get("exe")
    except ImportError:
        # PyYAML unavailable: fall back to a simple line-based parse.
        try:
            with open(yml_path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("exe:"):
                        return line.split(":", 1)[1].strip().strip("'\"")
        except OSError:
            return None
    except Exception:  # noqa: BLE001
        return None


def _get_exe_rel(row, yml_dir, root):
    """Return the relative exe path (or directory) used to locate the game folder."""
    exe = _read_yml_exe(yml_dir, row["configpath"])
    if exe:
        return os.path.relpath(exe, root) if os.path.isabs(exe) else exe

    exe = row["executable"]
    if exe:
        if os.path.isabs(exe):
            return os.path.relpath(exe, root)
        # A bare filename: combine with the game's directory.
        directory = row["directory"]
        if directory and os.sep not in exe:
            combined = os.path.join(directory, exe)
            return os.path.relpath(combined, root) if os.path.isabs(combined) else combined
        return exe

    directory = row["directory"]
    if directory:
        return os.path.relpath(directory, root) if os.path.isabs(directory) else directory
    return None


def _root_from_exe_rel(exe_rel, root):
    """The game's root folder is the first folder in the relative exe path."""
    if not root:
        return None
    parts = Path(exe_rel).parts
    if not parts:
        return None
    candidate = Path(root) / parts[0]
    return candidate if candidate.is_dir() else None


def compute_size_for_game(row, yml_dir, root):
    """Compute a game's root-folder size and store it in the sidecar."""
    exe_rel = _get_exe_rel(row, yml_dir, root)
    if not exe_rel:
        logger.warning("No exe path for %s (%s); skipping size", row["name"], row["slug"])
        return False
    root_dir = _root_from_exe_rel(exe_rel, root)
    if root_dir is None:
        logger.warning("Game folder not found for %s (%s): %s", row["name"], row["slug"], exe_rel)
        return False
    size = _dir_size(root_dir)
    set_size(row["slug"], size)
    logger.info("Computed size for %s (%s): %s bytes", row["name"], row["slug"], size)
    return True


def backfill_sizes(dbpath, yml_dir, root):
    """Compute sizes for all games in the database that do not yet have one."""
    if not root:
        logger.error("No games root configured (set games_root); skipping sizes")
        return 0
    if not os.path.isfile(dbpath):
        logger.error("Cannot open database: %s", dbpath)
        return 0
    conn = sqlite3.connect(dbpath)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, name, slug, configpath, executable, directory FROM games"
        ).fetchall()
    finally:
        conn.close()
    logger.info("Found %d games to check for missing sizes", len(rows))
    sizes = get_size_map()
    count = 0
    for row in rows:
        if sizes.get(row["slug"]) is not None:
            continue
        if compute_size_for_game(row, yml_dir, root):
            count += 1
    return count


# --- Completion backfill ---------------------------------------------------

_ROMAN = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5,
    "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
}


def _strip_parentheticals(s):
    return re.sub(r"\([^)]*\)", " ", s)


def _norm(s):
    """Normalize a name for matching: lowercase, strip parens, roman->digits."""
    s = _strip_parentheticals(s)

    def _roman_repl(m):
        val = _ROMAN.get(m.group(0).upper())
        return str(val) if val is not None else m.group(0)

    s = re.sub(r"\b(X|IX|VIII|VII|VI|V|IV|III|II|I)\b", _roman_repl, s, flags=re.IGNORECASE)
    s = s.lower()
    s = re.sub(r"[^0-9a-z]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _numeric_tokens(tokens):
    return {t for t in tokens if t.isdigit()}


# Words that merely qualify a game (edition, remaster, GOTY, etc.) and should
# not prevent a match, but do NOT include numbers or "part" (which distinguish
# different games, e.g. "Bioshock" vs "Bioshock 2").
_QUALIFIER_TOKENS = {
    "remaster", "remastered", "enhanced", "edition", "definitive",
    "ultimate", "deluxe", "premium", "complete", "collection",
    "anniversary", "classic", "redux", "reforged", "remake",
    "revised", "reloaded", "resynced", "hd", "special", "original",
    "expanded", "rebalanced", "updated", "standard", "digital",
    "collectors", "collector", "directors", "director", "cut",
    "game", "year", "of", "the", "and", "a", "an", "goty",
}


def _name_score(cn, cand):
    """Similarity in [0, 1] for two normalized names; 0 means 'not the same game'."""
    if cn == cand:
        return 1.0
    c_tokens = set(cn.split())
    g_tokens = set(cand.split())
    if not c_tokens or not g_tokens:
        return 0.0

    # Same words but different numbers -> different game (Part 1 vs Part 2, Halo 2 vs Halo 3).
    if (_numeric_tokens(c_tokens) != _numeric_tokens(g_tokens)
            and c_tokens - _numeric_tokens(c_tokens) == g_tokens - _numeric_tokens(g_tokens)):
        return 0.0

    # One name is a strict subset of the other.
    if c_tokens < g_tokens or g_tokens < c_tokens:
        smaller, larger = (c_tokens, g_tokens) if c_tokens < g_tokens else (g_tokens, c_tokens)
        extra = larger - smaller
        if _numeric_tokens(extra):
            # Base game vs sequel (e.g. "Bioshock" vs "Bioshock 2").
            return 0.0
        if extra.issubset(_QUALIFIER_TOKENS):
            # Same game, just with an edition/remaster/GOTY-style qualifier.
            return 0.95
        # Otherwise fall through to token overlap below.

    union = len(c_tokens | g_tokens)
    if union == 0:
        return 0.0
    return len(c_tokens & g_tokens) / union


def _match_game(completion_name, games, matched_ids):
    """Find the best DB game for a completion-list entry."""
    cn = _norm(completion_name)
    best = None
    best_score = 0.0
    for g in games:
        if g["id"] in matched_ids:
            continue
        candidates = {_norm(g["name"]), _norm(g["slug"].replace("-", " "))}
        for cand in candidates:
            if not cand:
                continue
            score = _name_score(cn, cand)
            if score > best_score:
                best = g
                best_score = score
    return best if best_score >= 0.6 else None


def _completion_ts(year, pos, total):
    """Proxy completion date: spread completion events evenly across the year.

    date_in_year = 365 * game_pos_in_year_list / total_games_in_year
    """
    base = datetime(year, 1, 1)
    dt = base + timedelta(days=int(365 * pos / total))
    end = datetime(year, 12, 31)
    if dt > end:
        dt = end
    return int(dt.timestamp())


def parse_completion_file(path):
    """Parse a rough 'year: game list' document into {year: [game names]}."""
    years = {}
    current_year = None
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                m = re.match(r"^(\d{4})\s*:\s*$", line)
                if m:
                    current_year = int(m.group(1))
                    years.setdefault(current_year, [])
                    continue
                if current_year is not None:
                    years[current_year].append(line)
    except OSError as exc:
        logger.error("Cannot read completion list %s: %s", path, exc)
        return {}
    return years


def backfill_completions(dbpath, completion_path):
    """Populate completed_at for games listed in the completion document."""
    years = parse_completion_file(completion_path)
    if not years:
        logger.warning("No completion data found in %s", completion_path)
        return 0

    if not os.path.isfile(dbpath):
        logger.error("Cannot open database: %s", dbpath)
        return 0

    conn = sqlite3.connect(dbpath)
    conn.row_factory = sqlite3.Row
    try:
        games = conn.execute("SELECT id, name, slug FROM games").fetchall()
    finally:
        conn.close()

    existing_completed = get_completed_map()
    matched_ids = set()
    count = 0
    unmatched = []
    for year in sorted(years):
        names = years[year]
        total = len(names)
        for pos, name in enumerate(names, start=1):
            game = _match_game(name, games, matched_ids)
            if game is None:
                logger.debug("No game in the database matches '%s' (%d)", name, year)
                unmatched.append((year, name))
                continue
            matched_ids.add(game["id"])
            if existing_completed.get(game["slug"]) is not None:
                logger.debug("Skipping '%s' (%s): already completed", name, game["name"])
                continue
            completed_at = _completion_ts(year, pos, total)
            set_completed(game["slug"], completed_at)
            existing_completed[game["slug"]] = completed_at
            count += 1
            logger.info("Marked '%s' (%s) completed %s", name, game["name"],
                        datetime.fromtimestamp(completed_at).strftime("%Y-%m-%d"))

    if unmatched:
        summary = "; ".join(f"{name} ({year})" for year, name in unmatched)
        logger.warning("Could not match %d completion entry(ies): %s",
                       len(unmatched), summary)
    return count


def main():
    parser = argparse.ArgumentParser(
        description='Backfill missing cover art, banners, game sizes, and completion dates '
                    'for the Lutris library.'
    )
    parser.add_argument('-ld', '--lutris-database', type=str, default=settings.LUTRIS_DATABASE,
                        help='Path to the Lutris SQLite database.')
    parser.add_argument('-ly', '--lutris-yml-dir', type=str, default=settings.LUTRIS_YML_DIR,
                        help='Directory containing Lutris yml files.')
    parser.add_argument('-lg', '--lutris-game-dir', type=str, default=None,
                        help='Root directory containing game folders '
                             '(defaults to games_root from the config).')
    parser.add_argument('--covers', action='store_true',
                        help='Only download missing cover art.')
    parser.add_argument('--banners', action='store_true',
                        help='Only download missing banners.')
    parser.add_argument('--sizes', action='store_true',
                        help='Only compute missing game sizes.')
    parser.add_argument('--completion-list', type=str, default=None,
                        help='Path to a games completion list (one "YYYY:" header per year, '
                             'followed by the games completed that year) used to populate '
                             'completed_at.')
    parser.add_argument('--fix-lastplayed', action='store_true',
                        help='Set Lutris last played from completion overrides where '
                             'missing or earlier than the completion date.')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show what --fix-lastplayed would change.')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help="Enable verbose output.")

    args = parser.parse_args()

    setup_logging(verbose=args.verbose)

    if not os.path.isfile(args.lutris_database):
        logger.error("Cannot open database: %s", args.lutris_database)
        sys.exit(1)

    if args.fix_lastplayed:
        count = fix_lastplayed(args.lutris_database, dry_run=args.dry_run)
        logger.info("%d game(s) %s", count,
                    "would be updated" if args.dry_run else "updated")
        return

    root = Path(args.lutris_game_dir or settings.GAMES_ROOT) if (args.lutris_game_dir or settings.GAMES_ROOT) else None
    logger.info("Games root directory: %s", root)

    specified = args.covers or args.banners or args.sizes
    do_covers = args.covers or not specified
    do_banners = args.banners or not specified
    do_sizes = args.sizes or not specified

    if do_sizes:
        logger.info("Scanning for missing game sizes...")
        count = backfill_sizes(args.lutris_database, args.lutris_yml_dir, root)
        logger.info("Computed size for %d game(s)", count)

    if do_covers:
        logger.info("Scanning for missing cover art...")
        count = cover_art.fetch_all_missing(args.lutris_database, "covers", verbose=args.verbose)
        logger.info("Downloaded %d new cover(s)", count)

    if do_banners:
        logger.info("Scanning for missing banners...")
        count = cover_art.fetch_all_missing(args.lutris_database, "banners", verbose=args.verbose)
        logger.info("Downloaded %d new banner(s)", count)

    if args.completion_list:
        logger.info("Populating completion dates from %s...", args.completion_list)
        count = backfill_completions(args.lutris_database, args.completion_list)
        logger.info("Marked %d game(s) as completed", count)

    logger.info("Backfill complete.")


if __name__ == '__main__':
    main()
