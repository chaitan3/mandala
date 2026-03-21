#!/usr/bin/env python3

import re
import os
import sys
import argparse
import yaml
import sqlite3
from datetime import datetime
from pathlib import Path

import config as cfg
import cover_art

def option_list(options):
    """Option list type for argparse

    Args:
        options: String containing space-delimited key-value pairs in the form <name>=<value>
    
    Returns:
        dictionary containing parsed options

    Raises:
        argparse.ArgumentTypeError: Argument is formatted incorrectly
    """

    pairs_raw = re.split(r"\s+", options)
    pairs = {}
    for pair in pairs_raw:
        parsed = pair.split('=', maxsplit=1)
        if len(parsed) < 2:
            raise argparse.ArgumentTypeError("Option \"{}\" is not formatted correctly".format(pair))
        
        pairs.update({parsed[0]: parsed[1]})
    
    return(pairs)


def directory(path):
    """Directory type for argparse

    Args:
        path: directory path
    
    Returns:
        directory path

    Raises:
        argparse.ArgumentTypeError: Argument is not a directory
    """
    if not os.path.isdir(path):
        raise argparse.ArgumentTypeError("{} is not a directory".format(path))
    else:
        return path

def get_or_create_category(conn, cur, category_name):
    cur.execute("SELECT id FROM categories WHERE name = ?", (category_name,))
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute("INSERT INTO categories (name) VALUES (?)", (category_name,))
    conn.commit()
    return cur.lastrowid

def main():
    parser = argparse.ArgumentParser(description='Scan a directory for ROMs to add to Lutris.')
    
    # Required arguments
    parser.add_argument('-l', '--game_list', default=cfg.GAMES_LIST,
                        help='Directory to scan for games.')

    # Lutris paths
    parser.add_argument('-ld', '--lutris-database', type=str,
                        default=cfg.LUTRIS_DATABASE,
                        help='Path to the Lutris SQLite database.')
    parser.add_argument('-ly', '--lutris-yml-dir', type=directory,
                        default=cfg.LUTRIS_YML_DIR,
                        help='Directory containing Lutris yml files.')
    parser.add_argument('-lg', '--lutris-game-dir', type=directory,
                        default=cfg.LUTRIS_GAME_DIR,
                        help='Lutris games install dir.')
    parser.add_argument('-n', '--no-write', action='store_true',
                        help="")
    parser.add_argument('--no-cover', action='store_true',
                        help="Skip fetching cover art from SteamGridDB.")

    args = parser.parse_args()

    # Lutris SQLite db
    if os.path.isfile(args.lutris_database):
        conn = sqlite3.connect(args.lutris_database)
        cur = conn.cursor()
    else:
        print("Error opening database {}".format(args.lutris_database))
        sys.exit(1)

    # Get max game ID to increment from
    try:
        cur.execute("select max(id) from games")
    except sqlite3.OperationalError:
        print("SQLite error, is {} a valid Lutris database?".format(args.lutris_database))
        sys.exit(1)
    game_id = cur.fetchone()[0] + 1
    c = cur.execute('SELECT slug FROM games')
    exist_games = [x[0] for x in c.fetchall()]
    
    # Scan dir for ROMs
    with open(args.game_list, 'r') as f:
        exes = [x.rstrip('\n') for x in f.readlines()]
    root_dir = Path(args.game_list).parents[0]
    for entry in exes:
        ts = int(datetime.utcnow().timestamp())
        exe = os.path.join(root_dir, entry)
        working_dir = str(Path(exe).parents[0])
        folder = Path(entry).parts[0]

        # Generate game name and slug from filename
        game = re.sub(r"\..*", "", os.path.basename(folder))  # Strip extension
        #for token in args.strip_filename:
        #    game = game.replace(token, "")                  # Strip tokens
        game = re.sub(r"\s+", " ", game).strip(" ")         # Remove excess whitespace

        slug = re.sub(r"[^0-9A-Za-z']", " ", game)          # Split on nonword characters
        slug = slug.replace("'", "")                        # Strip apostrophe
        slug = re.sub(r"\s+", "-", slug).strip("-").lower() # Replace whitespace with dashes
        if slug in exist_games:
            continue

        # Data for YML file
        config_file = '{slug}-{ts}'.format(slug=slug, ts=ts)
        config_file_path = os.path.join(args.lutris_yml_dir, "{}.yml".format(config_file))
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

        # Data for Lutris DB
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
            "hidden": 0,
            "service": None,
            "service_id": None
        }

        # Output to console
        if args.no_write:
            print("file: {}".format(folder))
            print("SQLite:\n{}".format(values)),
            print("YML at {ymlfile}:\n{config}\n".format(ymlfile=config_file_path,
                                                         config=yaml.dump(config, default_flow_style=False)))
        
        # Write to DB/filesystem
        else:
            with open(config_file_path, 'w') as f:
                yaml.dump(config, f, default_flow_style=False)
            
            query = "INSERT INTO games ({columns}) VALUES ({placeholders})".format(
                columns = ','.join(values.keys()),
                placeholders = ','.join('?' * len(values))
            )
            cur.execute(query, list(values.values()))
            conn.commit()

            if not args.no_cover and cfg.FETCH_COVER_ART:
                auth = cover_art.get_api_key()
                if auth:
                    cover_art.download_cover(slug, auth)
                else:
                    print("Warning: No SteamGridDB API key found, skipping cover art")

            if cfg.DEFAULT_CATEGORY:
                category_id = get_or_create_category(conn, cur, cfg.DEFAULT_CATEGORY)
                cur.execute("INSERT INTO games_categories (game_id, category_id) VALUES (?, ?)",
                            (game_id, category_id))
                conn.commit()

        game_id += 1


if __name__ == '__main__':
    main()
