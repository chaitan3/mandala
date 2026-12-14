#!/usr/bin/env python3
"""Mandala: Lutris/Steam/emulator game library web viewer (application entry point).

Logic lives in dedicated modules: :mod:`library` (merge + cache),
:mod:`api` (JSON/asset routes), :mod:`metadata` (HLTB/OpenCritic), :mod:`assets`
(artwork) and the per-source readers (``lutris_source``, ``steam_source``,
``emulator_source``). This file wires them into a Flask app and serves the UI.
"""

import os
import sys
import logging
import argparse
import threading

from flask import Flask, jsonify, render_template, send_from_directory

import settings
import library
import auth
from api import bp as api_bp

app = Flask(__name__)
app.register_blueprint(api_bp)

logger = logging.getLogger(__name__)


def setup_logging():
    """Configure root logging so module timing/INFO logs reach the console."""
    level = getattr(logging, str(settings.LOG_LEVEL).upper(), logging.INFO)
    logging.basicConfig(level=level, format=settings.LOG_FORMAT)


def _warn_legacy_data():
    """Warn once if data still lives in the old lutris-sync folder."""
    legacy_dir = os.path.join(settings.DATA_HOME, 'lutris-sync')
    if os.path.exists(settings.CONFIG_FILE) or not os.path.isdir(legacy_dir):
        return
    migrator = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'migrate_data.py')
    logger.warning("Legacy data found at %s", legacy_dir)
    logger.warning("Move it, then restart: %s %s "
                   "--old-name lutris-sync --new-name mandala",
                   sys.executable, migrator)


@app.route("/")
def index():
    return render_template("index.html",
                           auth_enabled=settings.AUTH_ENABLED,
                           arsa_enabled=bool(settings.ARSA_URL),
                           csrf_token=auth.csrf_token())


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "Mandala",
        "short_name": "Mandala",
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
    return send_from_directory(app.static_folder, "sw.js",
                               mimetype="application/javascript")


def main():
    parser = argparse.ArgumentParser(
        prog='mandala',
        description='Mandala - unified Lutris, Steam, and emulator game library viewer.')
    parser.add_argument('-ld', '--lutris-database', default=settings.LUTRIS_DATABASE,
                        help='Path to the Lutris SQLite database.')
    parser.add_argument('-H', '--host', default='127.0.0.1', help='Host to bind.')
    parser.add_argument('-p', '--port', type=int, default=5000, help='Port to bind.')
    parser.add_argument('--set-password', action='store_true',
                        help='Set the web login password and enable authentication.')
    args = parser.parse_args()

    settings.LUTRIS_DATABASE = args.lutris_database
    setup_logging()
    _warn_legacy_data()

    if args.set_password:
        raise SystemExit(0 if auth.prompt_and_set_password() else 1)

    if not os.path.isfile(settings.LUTRIS_DATABASE):
        print(f"Warning: Lutris database not found at {settings.LUTRIS_DATABASE}")
        print("Lutris games will be skipped; pass --lutris-database to override")

    # Our sidecar databases, art caches and API key live under APP_DATA_DIR.
    os.makedirs(settings.APP_DATA_DIR, exist_ok=True)
    auth.init_app(app)
    logger.info("App data dir: %s", settings.APP_DATA_DIR)

    # Build the library off the request path and keep it fresh in the background.
    threading.Thread(target=library.warm, daemon=True).start()
    library.start_background_refresh()

    print(f"Serving at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == '__main__':
    main()
