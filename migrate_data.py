#!/usr/bin/env python3
"""Move this app's data between APP_DATA_DIR names.

The sidecar databases, art caches and the SteamGridDB key live under
``$XDG_DATA_HOME/<APP_NAME>`` (default ``~/.local/share/<APP_NAME>``). Renaming
``APP_NAME`` in config.py would orphan them, so this script moves them from the
old folder to the new one.

Examples:
    # Initial move: these files used to live inside Lutris's own data folder.
    python3 migrate_data.py --old-name lutris --new-name lutris-sync

    # A future APP_NAME rename.
    python3 migrate_data.py --old-name lutris-sync --new-name newname

Run with --dry-run first, and stop the app before running (it holds the DBs).
"""

import os
import sys
import shutil
import argparse

import config as cfg

# Everything this app owns inside its data directory (see config.py).
APP_ITEMS = ["steam.db", "steamcache", "emulators.db", "emulatorcache", "apikey.txt"]

# apikey.txt used to sit next to the source, so fall back to there.
SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))


def data_home():
    """Base directory that holds per-app data folders."""
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def app_dir(name):
    return os.path.join(data_home(), name)


def find_source(old_base, item):
    """Return the path to migrate ``item`` from, or None."""
    path = os.path.join(old_base, item)
    if os.path.exists(path):
        return path
    if item == "apikey.txt":
        legacy = os.path.join(SOURCE_DIR, item)
        if os.path.isfile(legacy):
            return legacy
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Move the app's data folder from one name to another.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--old-name", default="lutris",
                        help="Data folder to move from (default: %(default)s).")
    parser.add_argument("--new-name", default=cfg.APP_NAME,
                        help="Data folder to move to (default: %(default)s).")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would happen without moving anything.")
    parser.add_argument("--copy", action="store_true",
                        help="Copy instead of move, leaving the originals in place.")
    args = parser.parse_args()

    if args.old_name == args.new_name:
        parser.error("--old-name and --new-name must differ")

    old_base = app_dir(args.old_name)
    new_base = app_dir(args.new_name)
    print(f"from: {old_base}")
    print(f"to:   {new_base}")
    print()

    planned = []
    skipped = missing = 0
    for item in APP_ITEMS:
        src = find_source(old_base, item)
        dst = os.path.join(new_base, item)
        if src is None:
            missing += 1
            print(f"  - {item}: not found")
        elif os.path.exists(dst):
            skipped += 1
            print(f"  = {item}: already at destination, skipping")
        else:
            planned.append((item, src, dst))

    if not planned:
        print("\nNothing to move.")
        return 0

    verb = "Copy" if args.copy else "Move"
    if args.dry_run:
        print(f"\n{verb} (dry run):")
        for item, src, dst in planned:
            print(f"  {item}: {src} -> {dst}")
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

    print(f"\n{len(planned)} item(s) {verb.lower()}d"
          f" ({skipped} skipped, {missing} missing).")
    if not args.copy:
        print("Done. Start the app to use the new location.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
