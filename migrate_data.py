#!/usr/bin/env python3
"""Move this app's data between data-folder names and into the new layout.

Our data (sidecar DBs, metadata cache, art caches, config file with the
SteamGridDB key) lives under ``$XDG_DATA_HOME/<APP_NAME>`` (default
``~/.local/share/mandala``).
The sidecars used to live inside Lutris's own data folder, and Lutris overrides
(completion dates and sizes) used to be a ``game_extra`` table inside ``pga.db``;
this script consolidates everything.

By default the Lutris overrides are copied into ``lutris.db`` (keyed by slug),
``pga.db`` is backed up, and the ``game_extra`` table is dropped. Use --copy to
leave the originals (and ``game_extra``) untouched.

Run with --dry-run first, and stop the app before running (it holds the DBs).
"""

import os
import re
import sys
import time
import shutil
import sqlite3
import argparse

import settings

# Everything this app owns inside its data directory (see settings.py).
APP_ITEMS = [
    "steam.db", "lutris.db", "emulators.db", "metadata.db",
    "steamcache", "emulatorcache", "config.toml",
]
LEGACY_KEY = "apikey.txt"
SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))

# Migration defaults: from the old Lutris folder to the current app folder.
DEFAULT_OLD_NAME = "lutris"
DEFAULT_NEW_NAME = settings.APP_NAME  # "mandala"


def data_home():
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def app_dir(name):
    return os.path.join(data_home(), name)


def find_legacy_key(old_base, new_base):
    for path in (os.path.join(old_base, LEGACY_KEY),
                 os.path.join(new_base, LEGACY_KEY),
                 os.path.join(SOURCE_DIR, LEGACY_KEY)):
        if os.path.isfile(path):
            return path
    return None


def _config_has_key(path):
    if not os.path.isfile(path):
        return False
    with open(path, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r'(?m)^\s*api_key\s*=\s*"([^"]*)"', text)
    return bool(m and m.group(1))


def migrate_lutris_extras(pga_path, extra_path, dry_run=False, copy=False):
    """Move ``pga.db``'s ``game_extra`` table into the ``lutris.db`` sidecar.

    Returns ``(row_count, backup_path)``. With ``dry_run`` nothing is written;
    with ``copy`` the sidecar is written but ``pga.db`` is left untouched.
    """
    if not os.path.isfile(pga_path):
        return 0, None
    conn = sqlite3.connect(pga_path)
    conn.row_factory = sqlite3.Row
    try:
        has_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='game_extra'"
        ).fetchone()
        if not has_table:
            return 0, None
        rows = conn.execute(
            "SELECT g.slug AS slug, ge.size_bytes AS size_bytes, "
            "       ge.completed_at AS completed_at "
            "FROM game_extra ge JOIN games g ON g.id = ge.game_id"
        ).fetchall()
    finally:
        conn.close()

    if dry_run:
        return len(rows), None

    parent = os.path.dirname(extra_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    econn = sqlite3.connect(extra_path)
    try:
        econn.execute(
            "CREATE TABLE IF NOT EXISTS lutris_extra ("
            "  slug TEXT PRIMARY KEY,"
            "  size_bytes INTEGER,"
            "  completed_at INTEGER"
            ")"
        )
        for r in rows:
            econn.execute(
                "INSERT INTO lutris_extra (slug, size_bytes, completed_at) VALUES (?, ?, ?) "
                "ON CONFLICT(slug) DO UPDATE SET "
                "  size_bytes = excluded.size_bytes, completed_at = excluded.completed_at",
                (r["slug"], r["size_bytes"], r["completed_at"]),
            )
        econn.commit()
    finally:
        econn.close()

    if copy:
        return len(rows), None

    backup = f"{pga_path}.bak-{time.strftime('%Y%m%d%H%M%S')}"
    shutil.copy2(pga_path, backup)
    cconn = sqlite3.connect(pga_path)
    try:
        cconn.execute("DROP TABLE IF EXISTS game_extra")
        cconn.commit()
    finally:
        cconn.close()
    return len(rows), backup


def main():
    parser = argparse.ArgumentParser(
        description="Move the app's data between data-folder names and into the "
                    "new layout (for example lutris-sync -> mandala).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example: %(prog)s --old-name lutris-sync --new-name mandala",
    )
    parser.add_argument("--old-name", default=DEFAULT_OLD_NAME,
                        help="Data folder to move from (default: %(default)s).")
    parser.add_argument("--new-name", default=DEFAULT_NEW_NAME,
                        help="Data folder to move to (default: %(default)s).")
    parser.add_argument("--lutris-database", default=settings.LUTRIS_DATABASE,
                        help="Lutris pga.db to migrate overrides from "
                             "(default: %(default)s).")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would happen without changing anything.")
    parser.add_argument("--copy", action="store_true",
                        help="Copy instead of move, leaving originals in place "
                             "(and keeping the game_extra table).")
    args = parser.parse_args()

    if args.old_name == args.new_name:
        parser.error("--old-name and --new-name must differ")

    old_base = app_dir(args.old_name)
    new_base = app_dir(args.new_name)
    extra_path = os.path.join(new_base, "lutris.db")
    new_config = os.path.join(new_base, "config.toml")

    print(f"from: {old_base}")
    print(f"to:   {new_base}")
    print()

    planned = []
    skipped = missing = 0
    for item in APP_ITEMS:
        src = os.path.join(old_base, item)
        dst = os.path.join(new_base, item)
        if not os.path.exists(src):
            missing += 1
            print(f"  - {item}: not found")
        elif os.path.exists(dst):
            skipped += 1
            print(f"  = {item}: already at destination, skipping")
        else:
            planned.append((item, src, dst))

    # Legacy API key -> new config.toml
    legacy_key = find_legacy_key(old_base, new_base)
    key_value = None
    if legacy_key and not _config_has_key(new_config):
        with open(legacy_key, encoding="utf-8") as f:
            key_value = f.read().strip()

    # Lutris overrides currently living in pga.db
    extras_count, _ = migrate_lutris_extras(args.lutris_database, extra_path,
                                            dry_run=True)

    if not planned and not key_value and not extras_count:
        print("\nNothing to move.")
        return 0

    verb = "Copy" if args.copy else "Move"
    if args.dry_run:
        print(f"\n{verb} (dry run):")
        for item, src, dst in planned:
            print(f"  {item}: {src} -> {dst}")
        if extras_count:
            note = "" if args.copy else " (pga.db backed up, game_extra dropped)"
            print(f"  lutris overrides: {args.lutris_database} -> {extra_path} "
                  f"[{extras_count} row(s)]{note}")
        if key_value:
            print(f"  api_key: {legacy_key} -> {new_config}")
        print(f"\n{len(planned)} item(s) would be {verb.lower()}d.")
        return 0

    os.makedirs(new_base, exist_ok=True)
    for item, src, dst in planned:
        print(f"  {verb} {item}: {src} -> {dst}")
        if args.copy:
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        else:
            shutil.move(src, dst)

    extras_moved, backup = migrate_lutris_extras(
        args.lutris_database, extra_path, dry_run=False, copy=args.copy)
    if extras_moved:
        print(f"  migrated {extras_moved} Lutris override(s) -> {extra_path}")
    if backup:
        print(f"  backup: {backup}")

    if key_value:
        settings.write_api_key(key_value, path=new_config)
        print(f"  api_key -> {new_config}")
        if not args.copy:
            os.remove(legacy_key)

    print(f"\n{len(planned)} item(s) {verb.lower()}d"
          f" ({skipped} skipped, {missing} missing).")
    if not args.copy:
        print("Done. Start the app to use the new location.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
