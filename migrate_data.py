#!/usr/bin/env python3
"""Move this app's data between data-folder names.

Our data (sidecar DBs, art caches, config file with the SteamGridDB key) lives
under ``$XDG_DATA_HOME/<APP_NAME>`` (default ``~/.local/share/lutris-sync``).
The sidecars used to live inside Lutris's own data folder, so the default run
consolidates them; later APP_NAME changes can use the same script.

The legacy ``apikey.txt`` (in the old folder or next to this script) is merged
into the new ``config.toml``.

Run with --dry-run first, and stop the app before running (it holds the DBs).
"""

import os
import re
import sys
import shutil
import argparse

import settings

# Everything this app owns inside its data directory (see settings.py).
APP_ITEMS = ["steam.db", "emulators.db", "steamcache", "emulatorcache", "config.toml"]
LEGACY_KEY = "apikey.txt"
SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))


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


def main():
    parser = argparse.ArgumentParser(
        description="Move the app's data folder from one name to another.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--old-name", default="lutris",
                        help="Data folder to move from (default: %(default)s).")
    parser.add_argument("--new-name", default=settings.APP_NAME,
                        help="Data folder to move to (default: %(default)s).")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would happen without changing anything.")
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
    new_config = os.path.join(new_base, "config.toml")
    legacy_key = find_legacy_key(old_base, new_base)
    key_value = None
    if legacy_key and not _config_has_key(new_config):
        with open(legacy_key, encoding="utf-8") as f:
            key_value = f.read().strip()

    if not planned and not key_value:
        print("\nNothing to move.")
        return 0

    verb = "Copy" if args.copy else "Move"
    if args.dry_run:
        print(f"\n{verb} (dry run):")
        for item, src, dst in planned:
            print(f"  {item}: {src} -> {dst}")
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
