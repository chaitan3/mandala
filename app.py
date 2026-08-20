#!/usr/bin/env python3

import os
import argparse
import sqlite3
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, render_template_string, abort

import config as cfg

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
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def column_exists(conn, table, column):
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    return column in cols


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

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    sql = ("SELECT g.slug, g.name, g.playtime, g.lastplayed, g.year, g.platform, g.runner "
           "FROM games g {join}{where} ORDER BY g.name COLLATE NOCASE").format(
        join=join, where=where_sql)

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
            "lastplayed": _parse_lastplayed(g["lastplayed"]),
            "year": g["year"],
            "platform": g["platform"],
            "runner": g["runner"],
        })
    return jsonify(result)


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


@app.route("/")
def index():
    return render_template_string(INDEX_HTML)


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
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
header h1 { font-size: 20px; margin: 0; }
#search {
    flex: 1; max-width: 420px; padding: 9px 14px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--panel2); color: var(--text);
    font-size: 14px; outline: none;
}
#search:focus { border-color: var(--accent); }
.toggle { display: flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.toggle button {
    background: var(--panel2); color: var(--text); border: none; padding: 9px 16px;
    cursor: pointer; font-size: 13px;
}
.toggle button.active { background: var(--accent); }
main { flex: 1; display: flex; overflow: hidden; }
aside {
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
#detail .thumb {
    width: 100%; aspect-ratio: 2/3; object-fit: cover; border-radius: 8px; margin-bottom: 14px;
}
#detail h2 { margin: 4px 0 2px; font-size: 18px; }
#detail .year { color: var(--muted); font-size: 13px; margin-bottom: 14px; }
#detail .row { display: flex; justify-content: space-between; padding: 9px 0; border-top: 1px solid var(--border); font-size: 14px; }
#detail .row .k { color: var(--muted); }
#empty { text-align: center; color: var(--muted); padding: 60px 0; grid-column: 1 / -1; }
#menu-mobile { display: none; }
@media (max-width: 900px) {
    #detail { display: none; }
    aside { display: none; }
}
</style>
</head>
<body>
<header>
    <h1>🎮 Lutris Library</h1>
    <input id="search" type="text" placeholder="Search games...">
    <div class="toggle" id="viewToggle">
        <button data-view="cover" class="active">Cover</button>
        <button data-view="banner">Banner</button>
    </div>
</header>
<main>
    <aside id="sidebar">
        <h2>Categories</h2>
        <ul id="catList"></ul>
    </aside>
    <div id="content">
        <div id="grid" class="grid"></div>
    </div>
    <div id="detail">
        <p class="row" style="color:var(--muted)">Select a game to see details</p>
    </div>
</main>
<script>
const grid = document.getElementById('grid');
const detail = document.getElementById('detail');
const content = document.getElementById('content');
let state = { view: 'cover', category: 'all', q: '' };
let games = [];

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
    }));
}

async function loadGames() {
    const params = new URLSearchParams();
    if (state.q) params.set('q', state.q);
    if (state.category && state.category !== 'all') params.set('category', state.category);
    const res = await fetch('/api/games?' + params.toString());
    games = await res.json();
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
    detail.innerHTML = `
        <img class="thumb" src="${assetUrl(g.slug, 'cover')}" alt="${esc(g.name)}">
        <h2>${esc(g.name)}</h2>
        <div class="year">${g.year || ''}${g.platform ? ' &middot; ' + esc(g.platform) : ''}</div>
        <div class="row"><span class="k">Last played</span><span>${g.lastplayed || 'Never'}</span></div>
        <div class="row"><span class="k">Play time</span><span>${g.playtime || '0 min'}</span></div>
        <div class="row"><span class="k">Runner</span><span>${esc(g.runner || '-')}</span></div>`;
}

function esc(s) {
    if (s == null) return '';
    return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

document.getElementById('viewToggle').addEventListener('click', e => {
    const btn = e.target.closest('button');
    if (!btn) return;
    state.view = btn.dataset.view;
    document.querySelectorAll('#viewToggle button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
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
