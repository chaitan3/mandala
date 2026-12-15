#!/usr/bin/env python3
"""JSON API and asset routes (Flask blueprint)."""

import os
import logging
import sqlite3
from pathlib import Path
from urllib.parse import urlencode

import requests
from flask import Blueprint, jsonify, request, send_from_directory, send_file, abort

import settings
import library
import metadata
import assets
import lutris_source
import steam_source
import emulator_source

logger = logging.getLogger(__name__)

bp = Blueprint("api", __name__)


# --- Metadata ---------------------------------------------------------------

@bp.route("/api/meta")
def api_meta():
    """Return persisted HLTB/OpenCritic meta, or start a background fetch."""
    return jsonify(metadata.lookup(
        request.args.get("name"),
        source=request.args.get("source") or None,
        key=request.args.get("key") or None,
        force_pending=request.args.get("refresh") == "1",
    ))


@bp.route("/api/meta/refresh", methods=["POST"])
def api_meta_refresh():
    """Force a fresh HLTB + OpenCritic lookup for one game."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    if not metadata.refresh_async(
            data.get("source") or None,
            data.get("key") or None,
            name,
            service=data.get("service") or None,
            service_id=data.get("service_id") or None):
        return jsonify({"error": "Could not start metadata refresh"}), 500
    return jsonify({"status": "pending"})


@bp.route("/api/art/refresh", methods=["POST"])
def api_art_refresh():
    """Force-refresh cover and banner art for one game."""
    data = request.get_json(silent=True) or {}
    source = str(data.get("source") or "").strip()
    key = str(data.get("key") or "").strip()
    name = str(data.get("name") or "").strip()
    if source not in ("lutris", "steam", "emulator") or not key:
        return jsonify({"error": "A valid source and key are required"}), 400
    if Path(key).name != key:
        return jsonify({"error": "Invalid key"}), 400

    try:
        if source == "steam":
            results = steam_source.refresh_art(settings.STEAM_ROOT, key, name)
        elif source == "emulator":
            results = emulator_source.refresh_art(key, name or key)
        else:
            results = lutris_source.refresh_art(key, name or None)
    except Exception:  # noqa: BLE001
        logger.exception("Artwork refresh failed for %s/%s", source, key)
        return jsonify({"error": "Artwork refresh failed"}), 500

    if not any(results.values()):
        return jsonify({
            "error": "Could not refresh artwork",
            "results": results,
        }), 502
    return jsonify({"status": "ok", "results": results})


def _arsa_controller_launch(source, key, return_url):
    """Ask arsa's loopback controller for a single-use browser launch grant.

    Returns ``(grant, error, status_code)``.
    """
    token_path = Path(settings.ARSA_CONTROLLER_TOKEN_FILE).expanduser()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning("arsa controller token unavailable at %s: %s", token_path, exc)
        return None, (
            "arsa controller token unavailable; start arsa-server with "
            "--web --web-control"
        ), 503
    if not token:
        return None, (
            "arsa controller token is empty; restart arsa-server with --web-control"
        ), 503

    url = f"{settings.ARSA_CONTROLLER_URL}/controller/launch"
    try:
        response = requests.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json={"source": source, "key": key, "return": return_url},
            timeout=5,
            proxies={"http": None, "https": None},
        )
    except requests.RequestException:
        logger.exception("arsa controller request failed")
        return None, "Could not reach the arsa controller", 503

    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200:
        message = payload.get("error") if isinstance(payload, dict) else None
        message = message or f"arsa controller returned HTTP {response.status_code}"
        logger.warning("arsa controller launch rejected: %s", message)
        return None, message, 502
    grant = payload.get("grant") if isinstance(payload, dict) else None
    if not isinstance(grant, str) or not grant:
        return None, "arsa controller returned no launch grant", 502
    return grant, None, 200


@bp.route("/api/play", methods=["POST"])
def api_play():
    """Return a one-time arsa web URL that launches this Lutris/Steam game."""
    data = request.get_json(silent=True) or {}
    source = str(data.get("source") or "").strip()
    key = str(data.get("key") or "").strip()
    if source not in ("lutris", "steam") or not key:
        return jsonify({"error": "Only Lutris and Steam games can be launched"}), 400
    if Path(key).name != key:
        return jsonify({"error": "Invalid game key"}), 400
    if source == "steam" and not key.isdigit():
        return jsonify({"error": "Invalid Steam appid"}), 400
    if not settings.ARSA_URL:
        return jsonify({"error": "arsa is not configured"}), 503

    games = library.get_all() or []
    game = next(
        (g for g in games
         if g.get("source") == source and str(g.get("key")) == key),
        None,
    )
    if game is None:
        return jsonify({"error": "Game not found"}), 404

    # Preserve the public Mandala origin when running behind a reverse proxy,
    # and reopen this game (and its current category, when filtered) on return.
    proto = (request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
             or request.scheme)
    host = (request.headers.get("X-Forwarded-Host", "").split(",")[0].strip()
            or request.host)
    prefix = request.headers.get("X-Forwarded-Prefix", "").rstrip("/")
    return_params = {"game": f"{source}:{key}"}
    category = str(data.get("category") or "").strip()
    if category and category != "all":
        return_params["category"] = category
    return_url = f"{proto}://{host}{prefix}/?{urlencode(return_params)}"

    grant, error, status = _arsa_controller_launch(source, key, return_url)
    if error:
        return jsonify({"error": error}), status
    query = urlencode({"grant": grant})
    return jsonify({"url": f"{settings.ARSA_URL.rstrip('/')}/play?{query}"})


# --- Games ------------------------------------------------------------------

@bp.route("/api/games")
def api_games():
    name_filter = request.args.get("q") or None
    category = request.args.get("category") or None
    if category == "all":
        category = None

    games = library.query(name_filter, category)
    if games is not None:
        metadata.attach_scores(games)
        metadata.attach_release_dates(games)
    return jsonify(games)


@bp.route("/api/games/<slug>", methods=["POST"])
def api_update_game(slug):
    if not os.path.isfile(settings.LUTRIS_DATABASE):
        return jsonify({"error": "Lutris database not found"}), 404

    data = request.get_json(silent=True) or {}
    lastplayed = data.get("lastplayed")
    # Lutris stores playtime as decimal hours.
    playtime = data.get("playtime")
    has_completed = "completed_at" in data
    completed_at = data.get("completed_at")
    has_categories = "categories" in data
    categories = data.get("categories")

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
    if has_categories:
        if not isinstance(categories, list):
            return jsonify({"error": "categories must be a list of names"}), 400
        if any(not isinstance(c, str) for c in categories):
            return jsonify({"error": "category names must be strings"}), 400
        categories = list(dict.fromkeys(
            c.strip() for c in categories if c.strip()
        ))

    if (lastplayed is None and playtime is None
            and not has_completed and not has_categories):
        return jsonify({"error": "No fields to update"}), 400

    conn = sqlite3.connect(settings.LUTRIS_DATABASE)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT id FROM games WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            conn.close()
            return jsonify({"error": "Game not found"}), 404
        if has_categories:
            known = {r["name"]: r["id"]
                     for r in conn.execute("SELECT id, name FROM categories")}
            unknown = [c for c in categories if c not in known]
            if unknown:
                return jsonify({
                    "error": "Unknown Lutris category: " + ", ".join(unknown)
                }), 400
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
        if has_categories:
            conn.execute("DELETE FROM games_categories WHERE game_id = ?",
                         (row["id"],))
            for name in categories:
                conn.execute(
                    "INSERT INTO games_categories (game_id, category_id) VALUES (?, ?)",
                    (row["id"], known[name]),
                )
        conn.commit()
    finally:
        conn.close()

    if has_completed:
        lutris_source.set_completed(slug, completed_at)

    library.invalidate()
    return jsonify({"ok": True})


@bp.route("/api/steam/<appid>", methods=["POST"])
def api_update_steam(appid):
    """Update Steam-only override fields (currently completed_at)."""
    data = request.get_json(silent=True) or {}
    completed_at = data.get("completed_at")
    if completed_at is not None:
        try:
            completed_at = int(completed_at)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid completed_at value"}), 400

    try:
        steam_source.set_completed(appid, completed_at)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to update Steam game %s", appid)
        return jsonify({"error": str(exc)}), 500
    library.set_completed("steam", appid, completed_at)
    return jsonify({"ok": True})


@bp.route("/api/emulator/<key>", methods=["POST"])
def api_update_emulator(key):
    """Update emulator override fields."""
    data = request.get_json(silent=True) or {}
    has_completed = "completed_at" in data
    completed_at = data.get("completed_at")
    has_playtime = "playtime" in data
    playtime = data.get("playtime")
    has_lastplayed = "lastplayed" in data
    lastplayed = data.get("lastplayed")
    has_categories = "categories" in data
    categories = data.get("categories")

    if has_completed and completed_at is not None:
        try:
            completed_at = int(completed_at)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid completed_at value"}), 400
    if has_playtime and playtime is not None:
        try:
            playtime = float(playtime)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid playtime value"}), 400
        if playtime < 0:
            return jsonify({"error": "playtime cannot be negative"}), 400
    if has_lastplayed and lastplayed is not None:
        try:
            lastplayed = int(lastplayed)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid lastplayed value"}), 400
        if lastplayed < 0:
            return jsonify({"error": "lastplayed cannot be negative"}), 400
    if has_categories:
        if not isinstance(categories, list):
            return jsonify({"error": "categories must be a list"}), 400
        if any(not isinstance(c, str) for c in categories):
            return jsonify({"error": "category names must be strings"}), 400
        categories = list(dict.fromkeys(
            c.strip() for c in categories if c.strip()
        ))

    if not any((has_completed, has_playtime, has_lastplayed, has_categories)):
        return jsonify({"error": "No fields to update"}), 400

    try:
        if has_completed:
            emulator_source.set_completed(key, completed_at)
        if has_playtime:
            emulator_source.set_playtime(key, playtime)
        if has_lastplayed:
            emulator_source.set_lastplayed(key, lastplayed)
        if has_categories:
            emulator_source.set_categories(key, categories)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to update emulator game %s", key)
        return jsonify({"error": str(exc)}), 500
    library.invalidate()
    return jsonify({"ok": True})


@bp.route("/api/games/add", methods=["POST"])
def api_add_game():
    if not os.path.isfile(settings.LUTRIS_DATABASE):
        return jsonify({"error": "Lutris database not found"}), 404

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    exe_rel = (data.get("exe") or "").strip()
    category = (data.get("category") or "").strip() or settings.DEFAULT_CATEGORY

    if not name:
        return jsonify({"error": "Name is required"}), 400
    if not exe_rel:
        return jsonify({"error": "Executable path is required"}), 400

    root = lutris_source.games_root()
    if os.path.isabs(exe_rel):
        exe = exe_rel
    elif root is not None:
        # Resolve the relative exe path against the games root directory
        exe = os.path.join(str(root), exe_rel)
    else:
        return jsonify({"error": "games_root is not configured; provide an absolute exe path"}), 400

    conn = sqlite3.connect(settings.LUTRIS_DATABASE)
    cur = conn.cursor()
    try:
        slug, added = lutris_source.add_game(
            conn, cur, game_name=name, exe=exe, category=category,
            yml_dir=settings.LUTRIS_YML_DIR,
        )
    except Exception as exc:  # noqa: BLE001
        conn.close()
        logger.exception("Failed to add game")
        return jsonify({"error": str(exc)}), 500
    conn.close()

    if not added:
        return jsonify({"error": f"A game with slug '{slug}' already exists"}), 409

    # Compute the game's size in the background (does not block the response).
    lutris_source.compute_size_async(slug, exe_rel)
    # Prefetch HLTB/OpenCritic metadata and record the game->title link.
    metadata.ensure_async(source="lutris", key=slug, name=name)

    library.invalidate()
    return jsonify({"ok": True, "slug": slug, "name": name, "exe": exe_rel})


@bp.route("/api/paths")
def api_paths():
    """Autocomplete relative paths under the games root directory.

    Only directories and *.exe files are suggested.
    """
    q = request.args.get("q", "").strip()
    root = lutris_source.games_root()
    if root is None:
        return jsonify([])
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


@bp.route("/api/categories")
def api_categories():
    games = library.get_all()

    counts = {}
    for g in games:
        for c in g["categories"]:
            counts[c] = counts.get(c, 0) + 1

    console_names = set()
    if settings.EMULATOR_ENABLED:
        for console in emulator_source.list_consoles(settings.EMULATOR_ROOT):
            console_names.add(emulator_source.console_display_name(console))

    cats = [{"name": n, "count": c,
             "is_emulator_console": n in console_names}
            for n, c in sorted(counts.items(), key=lambda x: x[0].lower())]
    return jsonify({"categories": cats, "total": len(games)})


@bp.route("/api/lutris/categories")
def api_lutris_categories():
    """List existing Lutris categories for the edit dialog."""
    if not settings.LUTRIS_ENABLED:
        return jsonify({"categories": []})
    conn = lutris_source.connect_db()
    if conn is None:
        return jsonify({"categories": []})
    try:
        names = lutris_source.category_names(conn)
    except sqlite3.Error as exc:
        logger.exception("Failed to list Lutris categories")
        return jsonify({"error": str(exc)}), 500
    finally:
        conn.close()
    return jsonify({"categories": sorted(names, key=str.lower)})


# --- Assets -----------------------------------------------------------------

@bp.route("/assets/<asset_type>/<slug>")
def asset(asset_type, slug):
    if asset_type not in ("cover", "banner"):
        abort(404)
    source = request.args.get("source", "lutris")
    safe = Path(slug).name

    if source == "steam":
        name = request.args.get("name") or None
        path = assets.steam(safe, asset_type, name)
    elif source == "emulator":
        name = request.args.get("name") or safe
        path = assets.emulator(safe, asset_type, name)
    else:
        path = assets.lutris(safe, asset_type)

    if path:
        return send_file(path)
    return send_from_directory("static", f"placeholder_{asset_type}.svg")
