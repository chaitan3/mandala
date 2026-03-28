#!/usr/bin/env python3

import re
import os
import sys
import argparse
import logging
import yaml
import sqlite3
from datetime import datetime
from pathlib import Path

import config as cfg
import cover_art

logger = logging.getLogger(__name__)

def setup_logging(verbose=True):
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format=cfg.LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)]
    )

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
        logger.debug("Found existing category '%s' with ID %d", category_name, row[0])
        return row[0]
    cur.execute("INSERT INTO categories (name) VALUES (?)", (category_name,))
    conn.commit()
    logger.info("Created new category '%s' with ID %d", category_name, cur.lastrowid)
    return cur.lastrowid

def main():
    parser = argparse.ArgumentParser(description='Scan a directory for ROMs to add to Lutris.')
    parser.add_argument('-l', '--game_list', default=cfg.GAMES_LIST,
                        help='Directory to scan for games.')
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
    parser.add_argument('-v', '--verbose', action='store_true',
                        help="Enable verbose output.")

    args = parser.parse_args()
    
    setup_logging(verbose=args.verbose)
    
    logger.info("Starting batch_add.py")
    logger.debug("Game list: %s", args.game_list)
    logger.debug("Lutris database: %s", args.lutris_database)
    logger.debug("Lutris YML dir: %s", args.lutris_yml_dir)

    if os.path.isfile(args.lutris_database):
        conn = sqlite3.connect(args.lutris_database)
        cur = conn.cursor()
        logger.info("Connected to Lutris database")
    else:
        logger.error("Cannot open database: %s", args.lutris_database)
        sys.exit(1)

    try:
        cur.execute("select max(id) from games")
    except sqlite3.OperationalError:
        logger.error("SQLite error: %s is not a valid Lutris database", args.lutris_database)
        sys.exit(1)
    game_id = cur.fetchone()[0] + 1
    logger.info("Next game ID will be %d", game_id)
    
    c = cur.execute('SELECT slug FROM games')
    exist_games = [x[0] for x in c.fetchall()]
    logger.debug("Found %d existing games in database", len(exist_games))
    
    with open(args.game_list, 'r') as f:
        exes = [x.rstrip('\n') for x in f.readlines()]
    logger.info("Read %d entries from game list", len(exes))
    
    root_dir = Path(args.game_list).parents[0]
    added_count = 0
    skipped_count = 0
    
    for entry in exes:
        ts = int(datetime.utcnow().timestamp())
        exe = os.path.join(root_dir, entry)
        working_dir = str(Path(exe).parents[0])
        folder = Path(entry).parts[0]

        game = re.sub(r"\..*", "", os.path.basename(folder))
        game = re.sub(r"\s+", " ", game).strip(" ")

        slug = re.sub(r"[^0-9A-Za-z']", " ", game)
        slug = slug.replace("'", "")
        slug = re.sub(r"\s+", "-", slug).strip("-").lower()
        
        if slug in exist_games:
            logger.debug("Skipping existing game: %s (%s)", game, slug)
            skipped_count += 1
            continue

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

        if args.no_write:
            logger.info("[DRY RUN] Would add game: %s (%s)", game, slug)
            logger.debug("  Executable: %s", exe)
            logger.debug("  YML file: %s", config_file_path)
        else:
            with open(config_file_path, 'w') as f:
                yaml.dump(config, f, default_flow_style=False)
            logger.debug("Wrote YML config to %s", config_file_path)
            
            query = "INSERT INTO games ({columns}) VALUES ({placeholders})".format(
                columns = ','.join(values.keys()),
                placeholders = ','.join('?' * len(values))
            )
            cur.execute(query, list(values.values()))
            conn.commit()
            
            logger.info("Added game to database: %s (%s) with ID %d", game, slug, game_id)
            added_count += 1

            if not args.no_cover:
                auth = cover_art.get_api_key()
                if auth:
                    if cfg.FETCH_COVER_ART:
                        cover_art.download_cover(slug, auth)
                    if cfg.FETCH_BANNER_ART:
                        cover_art.download_banner(slug, auth)
                else:
                    logger.warning("No SteamGridDB API key found, skipping cover art")

            if cfg.DEFAULT_CATEGORY:
                category_id = get_or_create_category(conn, cur, cfg.DEFAULT_CATEGORY)
                cur.execute("INSERT INTO games_categories (game_id, category_id) VALUES (?, ?)",
                            (game_id, category_id))
                conn.commit()
                logger.debug("Added game %s to category '%s'", slug, cfg.DEFAULT_CATEGORY)

        game_id += 1

    logger.info("Batch add complete. Added: %d, Skipped: %d", added_count, skipped_count)

if __name__ == '__main__':
    main()
