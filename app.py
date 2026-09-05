#!/usr/bin/env python3

import os
import argparse
import logging
import sqlite3
import threading
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, render_template_string, abort

import config as cfg
import batch_add

logger = logging.getLogger(__name__)


def games_root():
    """Directory that relative exe paths are resolved against (mirrors batch_add)."""
    return Path(cfg.GAMES_LIST).parents[0]


app = Flask(__name__)


def connect_db():
    if not os.path.isfile(cfg.LUTRIS_DATABASE):
        return None
    conn = sqlite3.connect(f"file:{cfg.LUTRIS_DATABASE}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_playtime(raw):
    """Lutris stores playtime in minutes. Return a readable string."""
    if raw is None:
        return None
    try:
        minutes = float(raw)
    except (TypeError, ValueError):
        return None
    if minutes < 1:
        return "< 1 min"
    if minutes < 60:
        return f"{int(minutes)} min"
    hours = int(minutes // 60)
    mins = int(minutes % 60)
    if mins:
        return f"{hours} h {mins} m"
    return f"{hours} h"


def _parse_lastplayed(raw):
    if not raw:
        return None
    try:
        ts = int(raw)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    from datetime import datetime
    dt = datetime.fromtimestamp(ts)
    # e.g. "May 12, 2026" (no leading zero on the day)
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"


def column_exists(conn, table, column):
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    return column in cols


def table_exists(conn, table):
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def ensure_extra_table(conn):
    """Create the sidecar game_extra table if it does not already exist."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS game_extra ("
        "  game_id INTEGER PRIMARY KEY,"
        "  size_bytes INTEGER,"
        "  completed_at INTEGER"
        ")"
    )


def _parse_size(size_bytes):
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


def _dir_size(path):
    """Recursively sum the size of all files under a directory."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _game_root_dir(exe_rel):
    """Return the game's root folder (the first folder in the relative exe path)."""
    parts = Path(exe_rel).parts
    if not parts:
        return None
    candidate = Path(games_root()) / parts[0]
    return candidate if candidate.is_dir() else None


def _compute_size_async(game_id, exe_rel):
    """Compute a game's size in a background thread and store it in game_extra."""
    def worker():
        try:
            root_dir = _game_root_dir(exe_rel)
            if root_dir is None:
                logger.warning("Could not locate game root folder for %s", exe_rel)
                return
            size = _dir_size(root_dir)
            conn = sqlite3.connect(cfg.LUTRIS_DATABASE)
            try:
                ensure_extra_table(conn)
                conn.execute(
                    "INSERT INTO game_extra (game_id, size_bytes) VALUES (?, ?) "
                    "ON CONFLICT(game_id) DO UPDATE SET size_bytes = excluded.size_bytes",
                    (game_id, size),
                )
                conn.commit()
            finally:
                conn.close()
            logger.info("Computed size for game %s: %s bytes", game_id, size)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to compute size for game %s", game_id)
    threading.Thread(target=worker, daemon=True).start()


def get_games(conn, name_filter=None, category=None, hidden=False):
    """Return a list of games, optionally filtered by search name and category."""
    where = []
    params = []

    if column_exists(conn, "games", "hidden"):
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

    extra_join = ""
    extra_cols = ", NULL AS size_bytes, NULL AS completed_at"
    if table_exists(conn, "game_extra"):
        extra_join = " LEFT JOIN game_extra ge ON ge.game_id = g.id"
        extra_cols = ", ge.size_bytes, ge.completed_at"

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    sql = ("SELECT g.slug, g.name, g.playtime, g.lastplayed, g.year, g.platform"
           "{extra_cols} "
           "FROM games g {join}{extra_join}{where} ORDER BY g.name COLLATE NOCASE").format(
        join=join, extra_join=extra_join, extra_cols=extra_cols, where=where_sql)

    rows = conn.execute(sql, params).fetchall()
    return rows


@app.route("/api/games")
def api_games():
    conn = connect_db()
    if conn is None:
        return jsonify({"error": "Lutris database not found"}, 404)

    name_filter = request.args.get("q") or None
    category = request.args.get("category") or None
    if category == "all":
        category = None

    games = get_games(conn, name_filter=name_filter, category=category)
    conn.close()

    result = []
    for g in games:
        result.append({
            "slug": g["slug"],
            "name": g["name"],
            "playtime": _parse_playtime(g["playtime"]),
            "playtimeRaw": g["playtime"],
            "lastplayed": _parse_lastplayed(g["lastplayed"]),
            "lastplayedRaw": g["lastplayed"],
            "size": _parse_size(g["size_bytes"]),
            "sizeBytes": g["size_bytes"],
            "completedAt": _parse_lastplayed(g["completed_at"]),
            "completedAtRaw": g["completed_at"],
            "year": g["year"],
            "platform": g["platform"],
        })
    return jsonify(result)


@app.route("/api/games/<slug>", methods=["POST"])
def api_update_game(slug):
    if not os.path.isfile(cfg.LUTRIS_DATABASE):
        return jsonify({"error": "Lutris database not found"}), 404

    data = request.get_json(silent=True) or {}
    lastplayed = data.get("lastplayed")
    playtime = data.get("playtime")
    has_completed = "completed_at" in data
    completed_at = data.get("completed_at")

    # Validate inputs
    if lastplayed is not None:
        try:
            lastplayed = int(lastplayed)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid lastplayed value"}), 400
    if playtime is not None:
        try:
            playtime = float(playtime)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid playtime value"}), 400
        if playtime < 0:
            return jsonify({"error": "playtime cannot be negative"}), 400
    if has_completed and completed_at is not None:
        try:
            completed_at = int(completed_at)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid completed_at value"}), 400

    if lastplayed is None and playtime is None and not has_completed:
        return jsonify({"error": "No fields to update"}), 400

    conn = sqlite3.connect(cfg.LUTRIS_DATABASE)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT id FROM games WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            conn.close()
            return jsonify({"error": "Game not found"}), 404
        game_id = row["id"]

        sets = []
        params = []
        if lastplayed is not None:
            sets.append("lastplayed = ?")
            params.append(lastplayed)
        if playtime is not None:
            sets.append("playtime = ?")
            params.append(playtime)
        if sets:
            params.append(slug)
            conn.execute("UPDATE games SET " + ", ".join(sets) + " WHERE slug = ?", params)

        if has_completed:
            ensure_extra_table(conn)
            conn.execute(
                "INSERT INTO game_extra (game_id, completed_at) VALUES (?, ?) "
                "ON CONFLICT(game_id) DO UPDATE SET completed_at = excluded.completed_at",
                (game_id, completed_at),
            )
        conn.commit()
    finally:
        conn.close()

    return jsonify({"ok": True})


@app.route("/api/games/add", methods=["POST"])
def api_add_game():
    if not os.path.isfile(cfg.LUTRIS_DATABASE):
        return jsonify({"error": "Lutris database not found"}), 404

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    exe_rel = (data.get("exe") or "").strip()
    category = (data.get("category") or "").strip() or cfg.DEFAULT_CATEGORY

    if not name:
        return jsonify({"error": "Name is required"}), 400
    if not exe_rel:
        return jsonify({"error": "Executable path is required"}), 400

    root = games_root()
    # Resolve the relative exe path against the games root directory
    exe = os.path.join(str(root), exe_rel)

    conn = sqlite3.connect(cfg.LUTRIS_DATABASE)
    cur = conn.cursor()
    game_id = None
    try:
        slug, added = batch_add.add_game(
            conn, cur, game_name=name, exe=exe, category=category,
            yml_dir=cfg.LUTRIS_YML_DIR,
        )
        if added:
            row = conn.execute("SELECT id FROM games WHERE slug = ?", (slug,)).fetchone()
            game_id = row[0] if row else None
            if game_id is not None:
                ensure_extra_table(conn)
                conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.close()
        logger.exception("Failed to add game")
        return jsonify({"error": str(exc)}), 500
    conn.close()

    if not added:
        return jsonify({"error": f"A game with slug '{slug}' already exists"}), 409

    # Compute the game's size in the background (does not block the response).
    if game_id is not None:
        _compute_size_async(game_id, exe_rel)

    return jsonify({"ok": True, "slug": slug, "name": name, "exe": exe_rel})


@app.route("/api/paths")
def api_paths():
    """Autocomplete relative paths under the games root directory.

    Only directories and *.exe files are suggested.
    """
    q = request.args.get("q", "").strip()
    root = games_root()
    base, sep, partial = q.rpartition("/")
    search_dir = root if not base else root / base
    partial = partial or ""
    results = []

    if search_dir.is_dir():
        try:
            with os.scandir(search_dir) as it:
                for entry in it:
                    if entry.name.startswith("."):
                        continue
                    if partial and not entry.name.startswith(partial):
                        continue
                    rel = (Path(base) / entry.name).as_posix() if base else entry.name
                    if entry.is_dir():
                        results.append(rel + "/")
                    elif entry.name.lower().endswith(".exe"):
                        results.append(rel)
        except PermissionError:
            pass
        except OSError:
            pass

    # Directories first, then files, case-insensitive
    results.sort(key=lambda r: (not r.endswith("/"), r.lower()))
    return jsonify(results[:50])


@app.route("/api/categories")
def api_categories():
    conn = connect_db()
    if conn is None:
        return jsonify({"error": "Lutris database not found"}, 404)
    hidden_join = " AND g.hidden = 0" if column_exists(conn, "games", "hidden") else ""
    rows = conn.execute(
        "SELECT c.id, c.name, COUNT(gc.game_id) AS game_count "
        "FROM categories c "
        "LEFT JOIN games_categories gc ON gc.category_id = c.id "
        "LEFT JOIN games g ON g.id = gc.game_id" + hidden_join + " "
        "GROUP BY c.id ORDER BY c.name COLLATE NOCASE").fetchall()
    conn.close()
    return jsonify([{"id": r["id"], "name": r["name"], "count": r["game_count"]} for r in rows])


@app.route("/assets/<asset_type>/<slug>")
def asset(asset_type, slug):
    if asset_type == "cover":
        path = cfg.COVER_PATH
        fallback = "cover"
    elif asset_type == "banner":
        path = cfg.BANNER_PATH
        fallback = "banner"
    else:
        abort(404)

    safe = Path(slug).name
    filepath = os.path.join(path, safe + ".jpg")
    if os.path.isfile(filepath):
        return send_from_directory(path, safe + ".jpg")

    return send_from_directory("static", f"placeholder_{fallback}.svg")


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "Lutris Library",
        "short_name": "Lutris",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#10141c",
        "theme_color": "#10141c",
        "icons": [
            {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    })


@app.route("/sw.js")
def service_worker():
    return app.response_class(
        SW_JS, mimetype="application/javascript"
    )


SW_JS = r"""
const CACHE = 'lutris-library-v2';
const CORE = ['/', '/manifest.json'];

self.addEventListener('install', e => {
    e.waitUntil(caches.open(CACHE).then(c => c.addAll(CORE)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
    e.waitUntil(caches.keys().then(keys => Promise.all(
        keys.filter(k => k !== CACHE).map(k => caches.delete(k))
    )).then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
    const req = e.request;
    if (req.method !== 'GET') return;

    // API and asset requests: network-first with cache fallback
    if (req.url.includes('/api/') || req.url.includes('/assets/')) {
        e.respondWith(
            fetch(req).then(res => {
                const copy = res.clone();
                caches.open(CACHE).then(c => c.put(req, copy));
                return res;
            }).catch(() => caches.match(req).then(m => m || Response.error()))
        );
        return;
    }

    // Navigation (page load): network-first with cache fallback,
    // so the latest HTML is always shown when online.
    if (req.mode === 'navigate') {
        e.respondWith(
            fetch(req).then(res => {
                const copy = res.clone();
                caches.open(CACHE).then(c => c.put(req, copy));
                return res;
            }).catch(() => caches.match(req).then(m => m || caches.match('/')))
        );
        return;
    }

    // App shell: cache-first, then network
    e.respondWith(
        caches.match(req).then(cached => cached ||
            fetch(req).then(res => {
                const copy = res.clone();
                caches.open(CACHE).then(c => c.put(req, copy));
                return res;
            }))
    );
});
"""


@app.route("/")
def index():
    return render_template_string(INDEX_HTML)


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#10141c">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Lutris">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/static/icon-192.png">
<link rel="icon" href="/static/icon-192.png">
<title>Lutris Library</title>
<style>
:root {
    --bg: #10141c;
    --panel: #161c26;
    --panel2: #1e2632;
    --border: #2a3442;
    --text: #e8edf4;
    --muted: #8b97a8;
    --accent: #4f8cff;
}
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; }
body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text); display: flex; flex-direction: column;
}
header {
    display: flex; align-items: center; gap: 16px; padding: 12px 20px;
    background: var(--panel); border-bottom: 1px solid var(--border);
}
header h1 { font-size: 20px; margin: 0; white-space: nowrap; }
#menu-btn, #detail-close {
    display: none; background: var(--panel2); color: var(--text);
    border: 1px solid var(--border); border-radius: 8px; width: 40px; height: 40px;
    font-size: 20px; cursor: pointer; align-items: center; justify-content: center;
    flex-shrink: 0;
}
#search {
    flex: 1; max-width: 420px; padding: 9px 14px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--panel2); color: var(--text);
    font-size: 14px; outline: none;
}
#search:focus { border-color: var(--accent); }
.toggle { display: flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; flex-shrink: 0; }
.toggle button {
    background: var(--panel2); color: var(--text); border: none; padding: 9px 16px;
    cursor: pointer; font-size: 13px;
}
.toggle button.active { background: var(--accent); }
#add-btn {
    display: flex; align-items: center; gap: 6px;
    background: var(--accent); color: #fff; border: none;
    padding: 9px 14px; border-radius: 8px; cursor: pointer; font-size: 13px;
    white-space: nowrap; flex-shrink: 0;
}
#add-btn:hover { filter: brightness(1.1); }
#sortControls { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
#sortBy {
    padding: 9px 12px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel2); color: var(--text); font-size: 13px; outline: none;
    cursor: pointer;
}
#sortBy:focus { border-color: var(--accent); }
#sortDir {
    width: 38px; height: 38px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel2); color: var(--text); font-size: 16px; cursor: pointer;
    display: flex; align-items: center; justify-content: center; flex-shrink: 0;
}
#sortDir:hover { border-color: var(--accent); }
main { flex: 1; display: flex; overflow: hidden; }
aside#sidebar {
    width: 210px; background: var(--panel); border-right: 1px solid var(--border);
    padding: 14px; overflow-y: auto; flex-shrink: 0;
}
aside h2 { font-size: 12px; text-transform: uppercase; letter-spacing: .08em; color: var(--muted); margin: 6px 0 10px; }
aside ul { list-style: none; margin: 0; padding: 0; }
aside li button {
    width: 100%; text-align: left; background: none; border: none; color: var(--muted);
    padding: 8px 10px; border-radius: 6px; cursor: pointer; font-size: 14px;
    display: flex; justify-content: space-between; align-items: center;
}
aside li button:hover { background: var(--panel2); color: var(--text); }
aside li button.active { background: var(--accent); color: #fff; }
.count { font-size: 11px; opacity: .8; }
#content { flex: 1; overflow-y: auto; padding: 20px; }
#grid {
    display: grid; gap: 14px;
    grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
    align-content: start;
}
#grid.banner {
    grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
}
.card {
    background: var(--panel2); border: 2px solid transparent; border-radius: 8px;
    overflow: hidden; cursor: pointer; transition: transform .12s, border-color .12s;
    aspect-ratio: 2/3; position: relative;
}
.grid.banner .card { aspect-ratio: 460/215; }
.card img { width: 100%; height: 100%; object-fit: cover; display: block; }
.card .b num { }
.card:hover { transform: scale(1.03); border-color: var(--accent); }
.card.active { border-color: var(--accent); }
.card .name {
    position: absolute; left: 0; right: 0; bottom: 0; padding: 8px;
    background: linear-gradient(transparent, rgba(0,0,0,.85));
    font-size: 12px; font-weight: 600; line-height: 1.25; text-shadow: 0 1px 3px #000;
}
#detail {
    width: 280px; background: var(--panel); border-left: 1px solid var(--border);
    padding: 20px; overflow-y: auto; flex-shrink: 0;
}
#detail .detail-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; }
#detail .thumb {
    width: 100%; aspect-ratio: 2/3; object-fit: cover; border-radius: 8px; margin-bottom: 14px;
}
#detail h2 { margin: 4px 0 2px; font-size: 18px; }
#detail .year { color: var(--muted); font-size: 13px; margin-bottom: 14px; }
#detail .row { display: flex; justify-content: space-between; padding: 9px 0; border-top: 1px solid var(--border); font-size: 14px; }
#detail .row .k { color: var(--muted); }
#empty { text-align: center; color: var(--muted); padding: 60px 0; grid-column: 1 / -1; }
@media (max-width: 900px) {
    html, body { overflow-x: hidden; }
    header {
        display: grid;
        grid-template-columns: auto minmax(0, 1fr) auto;
        grid-template-areas: "menu title toggle" "search search add" "sort sort sort";
        gap: 10px; align-items: center; padding: 10px 12px;
    }
    #sortControls { grid-area: sort; width: 100%; }
    #sortBy { flex: 1; }
    header h1 {
        grid-area: title; font-size: 17px; margin: 0;
        min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    #menu-btn { grid-area: menu; }
    .toggle { grid-area: toggle; }
    #add-btn { grid-area: add; }
    #search { grid-area: search; width: 100%; max-width: none; }
    #menu-btn, #detail-close { display: flex; }
    #detail {
        position: fixed; top: 0; right: 0; bottom: 0; width: 85%;
        max-width: 340px; z-index: 40; box-shadow: -8px 0 30px rgba(0,0,0,.5);
        transform: translateX(110%); transition: transform .25s ease;
        border-left: 1px solid var(--border);
    }
    #detail.open { transform: translateX(0); }
    aside#sidebar {
        position: fixed; top: 0; left: 0; bottom: 0; width: 82%;
        max-width: 300px; z-index: 50; transition: transform .25s ease;
        box-shadow: 8px 0 30px rgba(0,0,0,.5);
        transform: translateX(-110%);
    }
    aside#sidebar.open { transform: translateX(0); }
    #overlay {
        position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 30;
        opacity: 0; pointer-events: none; transition: opacity .2s;
    }
    #overlay.show { opacity: 1; pointer-events: auto; }
}
/* On narrow phones there isn't room for the sort controls, so hide them.
   On wider screens (tablets/landscape) they're shown in their own row. */
@media (max-width: 640px) {
    header {
        grid-template-areas: "menu title toggle" "search search add";
    }
    #sortControls { display: none; }
}
#edit-btn {
    margin-top: 16px; width: 100%; padding: 10px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--panel2); color: var(--text);
    font-size: 14px; cursor: pointer;
}
#edit-btn:hover { border-color: var(--accent); }
.modal {
    display: none; position: fixed; inset: 0; z-index: 100;
    background: rgba(0,0,0,.6); align-items: center; justify-content: center; padding: 16px;
}
.modal.show { display: flex; }
.modal-content {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 20px; width: 100%; max-width: 480px; box-shadow: 0 10px 40px rgba(0,0,0,.5);
}
.modal-content h2 { margin: 0 0 16px; font-size: 18px; }
.modal-content label { display: block; font-size: 13px; color: var(--muted); margin: 12px 0 6px; }
.modal-content input[type="datetime-local"],
.modal-content input[type="number"],
.modal-content input[type="text"],
.modal-content select {
    width: 100%; padding: 12px 14px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel2); color: var(--text); font-size: 15px; box-sizing: border-box;
}
.modal-content select { cursor: pointer; }
.playtime-row { display: flex; align-items: center; gap: 8px; }
.playtime-row input { flex: 1; }
.playtime-row span { color: var(--muted); }
.modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 20px; }
.btn { padding: 9px 16px; border-radius: 8px; border: none; font-size: 14px; cursor: pointer; }
.btn.primary { background: var(--accent); color: #fff; }
.btn.secondary { background: var(--panel2); color: var(--text); border: 1px solid var(--border); }
.btn:hover { filter: brightness(1.1); }
.autocomplete { position: relative; }
.autocomplete-list {
    display: none; position: absolute; top: 100%; left: 0; right: 0; z-index: 10;
    max-height: 220px; overflow-y: auto; background: var(--panel2);
    border: 1px solid var(--border); border-radius: 8px; margin-top: 4px;
}
.autocomplete-list.show { display: block; }
.autocomplete-list div {
    padding: 8px 12px; cursor: pointer; font-size: 13px; white-space: nowrap;
    overflow: hidden; text-overflow: ellipsis;
}
.autocomplete-list div:hover, .autocomplete-list div.active { background: var(--accent); color: #fff; }
</style>
</head>
<body>
<header>
    <button id="menu-btn" aria-label="Open categories">☰</button>
    <h1>🎮 Lutris Library</h1>
    <input id="search" type="text" placeholder="Search games...">
    <button id="add-btn">＋ Add</button>
    <div class="toggle" id="viewToggle">
        <button data-view="cover" class="active">Cover</button>
        <button data-view="banner">Banner</button>
    </div>
    <div id="sortControls">
        <select id="sortBy" aria-label="Sort by">
            <option value="lastplayed">Last played</option>
            <option value="playtime">Playtime</option>
            <option value="size">Size</option>
            <option value="completed">Completed</option>
        </select>
        <button id="sortDir" aria-label="Sort direction">↓</button>
    </div>
</header>
<main>
    <div id="overlay"></div>
    <aside id="sidebar">
        <h2>Categories</h2>
        <ul id="catList"></ul>
    </aside>
    <div id="content">
        <div id="grid" class="grid"></div>
    </div>
    <div id="detail">
        <div class="detail-header">
            <h2 style="margin:0;font-size:16px">Game details</h2>
            <button id="detail-close" aria-label="Close details">✕</button>
        </div>
        <p class="row" style="color:var(--muted)">Select a game to see details</p>
    </div>
</main>
<div id="editModal" class="modal">
    <div class="modal-content">
        <h2 id="editTitle">Edit Game</h2>
        <label for="editLastplayed">Last played</label>
        <input type="datetime-local" id="editLastplayed">
        <label for="editHours">Playtime</label>
        <div class="playtime-row">
            <input type="number" id="editHours" min="0" step="1" placeholder="Hours">
            <span>h</span>
            <input type="number" id="editMins" min="0" max="59" step="1" placeholder="Min">
            <span>m</span>
        </div>
        <label for="editCompleted">Completed on</label>
        <input type="date" id="editCompleted">
        <div class="modal-actions">
            <button id="editCancel" class="btn secondary">Cancel</button>
            <button id="editSave" class="btn primary">Save</button>
        </div>
    </div>
</div>
<div id="addModal" class="modal">
    <div class="modal-content">
        <h2 id="addTitle">Add Game</h2>
        <label for="addName">Name</label>
        <input type="text" id="addName" placeholder="Game name">
        <label for="addExe">Executable path (relative)</label>
        <div class="autocomplete">
            <input type="text" id="addExe" placeholder="e.g. AAA/Game/game.exe" autocomplete="off">
            <div id="addExeList" class="autocomplete-list"></div>
        </div>
        <label for="addCategory">Category</label>
        <select id="addCategory"></select>
        <div class="modal-actions">
            <button id="addCancel" class="btn secondary">Cancel</button>
            <button id="addSave" class="btn primary">Add</button>
        </div>
    </div>
</div>
<script>
const grid = document.getElementById('grid');
const detail = document.getElementById('detail');
const content = document.getElementById('content');
const sidebar = document.getElementById('sidebar');
const overlay = document.getElementById('overlay');
let state = { view: 'cover', category: 'all', q: '', sort: 'lastplayed', sortDir: 'desc' };
let games = [];
let currentGame = null;
const isMobile = () => window.matchMedia('(max-width: 900px)').matches;

function openSidebar() {
    sidebar.classList.add('open');
    overlay.classList.add('show');
}
function closeSidebar() {
    sidebar.classList.remove('open');
    overlay.classList.remove('show');
}
function openDetail() {
    detail.classList.add('open');
    overlay.classList.add('show');
}
function closeDetail() {
    detail.classList.remove('open');
    overlay.classList.remove('show');
}
document.getElementById('menu-btn').addEventListener('click', () => sidebar.classList.contains('open') ? closeSidebar() : openSidebar());
document.getElementById('detail-close').addEventListener('click', closeDetail);
overlay.addEventListener('click', () => { closeSidebar(); closeDetail(); });

function assetUrl(slug, view) {
    return view === 'cover' ? `/assets/cover/${slug}` : `/assets/banner/${slug}`;
}

async function loadCategories() {
    const res = await fetch('/api/categories');
    const cats = await res.json();
    const list = document.getElementById('catList');
    list.innerHTML = '';
    const allBtn = document.createElement('li');
    allBtn.innerHTML = `<button data-cat="all" class="active">All Games <span class="count"></span></button>`;
    list.appendChild(allBtn);
    for (const c of cats) {
        const li = document.createElement('li');
        li.innerHTML = `<button data-cat="${c.name}">${esc(c.name)} <span class="count">${c.count}</span></button>`;
        list.appendChild(li);
    }
    list.querySelectorAll('button').forEach(b => b.addEventListener('click', () => {
        state.category = b.dataset.cat;
        list.querySelectorAll('button').forEach(x => x.classList.remove('active'));
        b.classList.add('active');
        loadGames();
        closeSidebar();
    }));
}

function sortValue(g) {
    const key = {
        lastplayed: 'lastplayedRaw',
        playtime: 'playtimeRaw',
        size: 'sizeBytes',
        completed: 'completedAtRaw'
    }[state.sort];
    const v = g[key];
    return v == null ? 0 : Number(v) || 0;
}

function sortGames() {
    const dir = state.sortDir === 'asc' ? 1 : -1;
    games.sort((a, b) => (sortValue(a) - sortValue(b)) * dir);
}

async function loadGames() {
    const params = new URLSearchParams();
    if (state.q) params.set('q', state.q);
    if (state.category && state.category !== 'all') params.set('category', state.category);
    const res = await fetch('/api/games?' + params.toString());
    games = await res.json();
    sortGames();
    render();
}

function render() {
    grid.classList.toggle('banner', state.view === 'banner');
    if (!games.length) {
        grid.innerHTML = '<div id="empty">No games found</div>';
        return;
    }
    grid.innerHTML = '';
    games.forEach((g, i) => {
        const card = document.createElement('div');
        card.className = 'card';
        card.dataset.index = i;
        card.innerHTML = `<img loading="lazy" src="${assetUrl(g.slug, state.view)}" alt="${esc(g.name)}"><div class="name">${esc(g.name)}</div>`;
        card.addEventListener('click', () => selectGame(i, card));
        grid.appendChild(card);
    });
}

function selectGame(i, card) {
    document.querySelectorAll('.card').forEach(c => c.classList.remove('active'));
    if (card) card.classList.add('active');
    const g = games[i];
    currentGame = g;
    detail.innerHTML = `
        <div class="detail-header">
            <h2 style="margin:0;font-size:16px">${esc(g.name)}</h2>
            <button id="detail-close" aria-label="Close details">✕</button>
        </div>
        <img class="thumb" src="${assetUrl(g.slug, 'cover')}" alt="${esc(g.name)}">
        <div class="year">${g.year || ''}${g.platform ? ' &middot; ' + esc(g.platform) : ''}</div>
        <div class="row"><span class="k">Last played</span><span>${g.lastplayed || 'Never'}</span></div>
        <div class="row"><span class="k">Play time</span><span>${g.playtime || '0 min'}</span></div>
        <div class="row"><span class="k">Size</span><span>${g.size || '—'}</span></div>
        <div class="row"><span class="k">Completed</span><span>${g.completedAt || 'No'}</span></div>
        <button id="edit-btn">✏️ Edit</button>`;
    document.getElementById('detail-close').addEventListener('click', closeDetail);
    document.getElementById('edit-btn').addEventListener('click', openEditModal);
    if (isMobile()) openDetail();
}

function esc(s) {
    if (s == null) return '';
    return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

// --- Edit modal ---
const editModal = document.getElementById('editModal');
const editLastplayed = document.getElementById('editLastplayed');
const editHours = document.getElementById('editHours');
const editMins = document.getElementById('editMins');
const editCompleted = document.getElementById('editCompleted');

function toLocalInput(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function toDateInput(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function openEditModal() {
    if (!currentGame) return;
    document.getElementById('editTitle').textContent = 'Edit ' + currentGame.name;
    editLastplayed.value = toLocalInput(currentGame.lastplayedRaw);
    const totalMin = Math.round(Number(currentGame.playtimeRaw) || 0);
    editHours.value = Math.floor(totalMin / 60);
    editMins.value = totalMin % 60;
    editCompleted.value = toDateInput(currentGame.completedAtRaw);
    editModal.classList.add('show');
}

function closeEditModal() {
    editModal.classList.remove('show');
}

editModal.addEventListener('click', e => { if (e.target === editModal) closeEditModal(); });
document.getElementById('editCancel').addEventListener('click', closeEditModal);
document.getElementById('editSave').addEventListener('click', async () => {
    if (!currentGame) return;
    const lastplayed = editLastplayed.value ? Math.floor(new Date(editLastplayed.value).getTime() / 1000) : 0;
    const hours = parseInt(editHours.value, 10) || 0;
    const mins = parseInt(editMins.value, 10) || 0;
    const playtime = hours * 60 + mins;
    const completed_at = editCompleted.value
        ? Math.floor(new Date(editCompleted.value + 'T00:00:00').getTime() / 1000)
        : null;
    const res = await fetch('/api/games/' + encodeURIComponent(currentGame.slug), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ lastplayed, playtime, completed_at })
    });
    if (res.ok) {
        closeEditModal();
        await loadGames();
        // reselect the same game to refresh the panel
        const idx = games.findIndex(g => g.slug === currentGame.slug);
        if (idx !== -1) selectGame(idx, grid.querySelectorAll('.card')[idx]);
    } else {
        alert('Failed to save changes');
    }
});

// --- Add game modal ---
const addModal = document.getElementById('addModal');
const addName = document.getElementById('addName');
const addExe = document.getElementById('addExe');
const addExeList = document.getElementById('addExeList');
const addCategory = document.getElementById('addCategory');

async function openAddModal() {
    addName.value = '';
    addExe.value = '';
    addExeList.innerHTML = '';
    addExeList.classList.remove('show');

    // Populate category selector, ensuring AAA is present and selected by default
    const res = await fetch('/api/categories');
    const cats = await res.json();
    const names = cats.map(c => c.name);
    if (!names.includes('AAA')) names.unshift('AAA');
    addCategory.innerHTML = names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
    addCategory.value = 'AAA';

    addModal.classList.add('show');
    // Don't open the exe dropdown automatically; it only appears when the
    // executable field has keyboard focus.
    addName.focus();
}

function closeAddModal() {
    addModal.classList.remove('show');
    addExeList.classList.remove('show');
}

addModal.addEventListener('click', e => { if (e.target === addModal) closeAddModal(); });
document.getElementById('addCancel').addEventListener('click', closeAddModal);
document.getElementById('add-btn').addEventListener('click', openAddModal);

async function fetchSuggestions() {
    const q = addExe.value.trim();
    const res = await fetch('/api/paths?q=' + encodeURIComponent(q));
    const paths = await res.json();
    renderSuggestions(paths);
}

let addHighlightIndex = -1;

function hideSuggestions() {
    addExeList.innerHTML = '';
    addExeList.classList.remove('show');
    addHighlightIndex = -1;
}

function renderSuggestions(paths) {
    if (!paths.length) {
        hideSuggestions();
        return;
    }
    addExeList.innerHTML = '';
    paths.forEach((p, idx) => {
        const div = document.createElement('div');
        div.textContent = p;
        div.addEventListener('click', () => {
            addExe.value = p;
            hideSuggestions();
            // If a directory was chosen, list its contents for traversal
            if (p.endsWith('/')) fetchSuggestions();
        });
        // Highlight the first item by default
        if (idx === 0) div.classList.add('active');
        addExeList.appendChild(div);
    });
    addHighlightIndex = 0;
    addExeList.classList.add('show');
}

function setHighlight(index) {
    const items = addExeList.querySelectorAll('div');
    if (!items.length) return;
    addHighlightIndex = (index + items.length) % items.length;
    items.forEach((d, i) => d.classList.toggle('active', i === addHighlightIndex));
}

function highlightedSuggestion() {
    if (addHighlightIndex < 0) return null;
    const items = addExeList.querySelectorAll('div');
    return items[addHighlightIndex] ? items[addHighlightIndex].textContent : null;
}

addExe.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') {
        e.preventDefault();
        setHighlight(addHighlightIndex + 1);
    } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setHighlight(addHighlightIndex - 1);
    } else if (e.key === 'Enter') {
        // Accept the highlighted suggestion but stay in the field
        if (addExeList.classList.contains('show')) {
            const p = highlightedSuggestion();
            if (p != null) {
                e.preventDefault();
                addExe.value = p;
                hideSuggestions();
                if (p.endsWith('/')) fetchSuggestions();
            }
        }
    } else if (e.key === 'Tab') {
        if (addExeList.classList.contains('show')) {
            const p = highlightedSuggestion();
            if (p != null) {
                e.preventDefault();
                addExe.value = p;
                if (p.endsWith('/')) {
                    // Directory: traverse into it, keep focus, expand contents
                    fetchSuggestions();
                } else {
                    // File: accept it, then move to the category field
                    hideSuggestions();
                    addCategory.focus();
                }
            }
        }
    }
});

let addDebounce;
addExe.addEventListener('input', () => {
    clearTimeout(addDebounce);
    addDebounce = setTimeout(fetchSuggestions, 200);
});
addExe.addEventListener('focus', fetchSuggestions);
// hide the list when clicking outside the autocomplete
document.addEventListener('click', e => {
    if (!e.target.closest('.autocomplete')) addExeList.classList.remove('show');
});

document.getElementById('addSave').addEventListener('click', async () => {
    const name = addName.value.trim();
    const exe = addExe.value.trim();
    const category = addCategory.value;
    if (!name) { alert('Name is required'); return; }
    if (!exe) { alert('Executable path is required'); return; }
    const res = await fetch('/api/games/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, exe, category })
    });
    if (res.ok) {
        closeAddModal();
        await loadCategories();
        await loadGames();
    } else {
        const err = await res.json();
        alert(err.error || 'Failed to add game');
    }
});

document.getElementById('viewToggle').addEventListener('click', e => {
    const btn = e.target.closest('button');
    if (!btn) return;
    state.view = btn.dataset.view;
    document.querySelectorAll('#viewToggle button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    render();
});

const sortBy = document.getElementById('sortBy');
const sortDir = document.getElementById('sortDir');
sortBy.addEventListener('change', e => {
    state.sort = e.target.value;
    sortGames();
    render();
});
sortDir.addEventListener('click', () => {
    state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
    sortDir.textContent = state.sortDir === 'desc' ? '↓' : '↑';
    sortGames();
    render();
});

let debounce;
document.getElementById('search').addEventListener('input', e => {
    clearTimeout(debounce);
    debounce = setTimeout(() => { state.q = e.target.value.trim(); loadGames(); }, 200);
});

// keyboard navigation
document.addEventListener('keydown', e => {
    if (!games.length) return;
    const idx = [...grid.querySelectorAll('.card')].findIndex(c => c.classList.contains('active'));
    let start = idx === -1 ? 0 : idx;
    if (e.key === 'ArrowRight') { e.preventDefault(); move(start, start + 1); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); move(start, start - 1); }
});
function move(from, to) {
    if (to < 0 || to >= games.length) return;
    selectGame(to, grid.querySelectorAll('.card')[to]);
}

loadCategories();
loadGames();

if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js'));
}
</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description='Lutris game library web viewer.')
    parser.add_argument('-ld', '--lutris-database', default=cfg.LUTRIS_DATABASE,
                        help='Path to the Lutris SQLite database.')
    parser.add_argument('-H', '--host', default='127.0.0.1', help='Host to bind.')
    parser.add_argument('-p', '--port', type=int, default=5000, help='Port to bind.')
    args = parser.parse_args()

    cfg.LUTRIS_DATABASE = args.lutris_database

    if not os.path.isfile(cfg.LUTRIS_DATABASE):
        print(f"Warning: Lutris database not found at {cfg.LUTRIS_DATABASE}")
        print("Set the correct path with --lutris-database or edit config.py")

    print(f"Serving at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == '__main__':
    main()
