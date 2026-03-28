import os
import sys
import argparse
import logging
import requests
import sqlite3

import config as cfg

logger = logging.getLogger(__name__)

def setup_logging(verbose=True):
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format=cfg.LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)]
    )

def get_api_key():
    if os.path.isfile(cfg.API_KEY_FILE):
        with open(cfg.API_KEY_FILE, 'r') as f:
            key = f.read().rstrip('\n')
            logger.debug("Loaded API key from %s", cfg.API_KEY_FILE)
            return {'Authorization': 'Bearer ' + key}
    logger.warning("API key file not found: %s", cfg.API_KEY_FILE)
    return None

def set_api_key(api):
    auth = {'Authorization': 'Bearer ' + api}
    r = requests.get('https://www.steamgriddb.com/api/v2/grids/game/1?dimensions=' + cfg.COVER_DIM, headers=auth)
    if r.status_code == 200:
        with open(cfg.API_KEY_FILE, 'w') as f:
            f.write(api)
        logger.info("API key saved successfully")
        return True
    logger.error("Invalid API key")
    return False

def search_game(game, auth):
    logger.debug("Searching for game: %s", game)
    res = requests.get('https://www.steamgriddb.com/api/v2/search/autocomplete/' + game, headers=auth).json()
    if len(res.get("data", [])) == 0:
        logger.debug("No results found for game: %s", game)
        return None
    gameid = res["data"][0]["id"]
    logger.debug("Found game ID %d for: %s", gameid, game)
    return gameid

def download_asset(slug, auth, asset_type, dim, path, verbose=True):
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
        logger.debug("Created directory: %s", path)
    
    filename = slug + '.jpg'
    filepath = os.path.join(path, filename)
    if os.path.isfile(filepath):
        logger.debug("%s already exists for %s, skipping", asset_type, slug)
        return False
    
    logger.info("Searching for %s: %s", asset_type, slug)
    gameid = search_game(slug, auth)
    if not gameid:
        logger.warning("Could not find %s for %s", asset_type, slug)
        return False
    
    logger.debug("Fetching %s grid data for game ID %d", asset_type, gameid)
    grids = requests.get(
        'https://www.steamgriddb.com/api/v2/grids/game/' + str(gameid) + '?dimensions=' + dim,
        headers=auth
    ).json()
    
    try:
        url = grids["data"][0]["url"]
    except (KeyError, IndexError):
        logger.warning("No %s found for %s", asset_type, slug)
        return False
    
    logger.debug("Downloading %s from %s", asset_type, url)
    r = requests.get(url)
    with open(filepath, 'wb') as f:
        f.write(r.content)
    
    logger.info("Downloaded %s for %s to %s", asset_type, slug, filepath)
    return True

def download_cover(slug, auth, verbose=True):
    return download_asset(slug, auth, "Cover", cfg.COVER_DIM, cfg.COVER_PATH, verbose)

def download_banner(slug, auth, verbose=True):
    return download_asset(slug, auth, "Banner", cfg.BANNER_DIM, cfg.BANNER_PATH, verbose)

def fetch_all_missing(dbpath, asset_type, verbose=True):
    auth = get_api_key()
    if not auth:
        logger.error("No SteamGridDB API key found in %s", cfg.API_KEY_FILE)
        return 0
    
    if asset_type == "covers":
        download_func = download_cover
    elif asset_type == "banners":
        download_func = download_banner
    else:
        logger.error("Unknown asset type: %s", asset_type)
        return 0
    
    logger.info("Scanning database for games missing %s: %s", asset_type, dbpath)
    conn = sqlite3.connect(dbpath)
    c = conn.execute('SELECT slug FROM games')
    games = c.fetchall()
    conn.close()
    
    logger.info("Found %d games in database", len(games))
    count = 0
    for entry in games:
        if download_func(entry[0], auth, verbose):
            count += 1
    
    logger.info("Downloaded %d new %s", count, asset_type)
    return count

def main():
    parser = argparse.ArgumentParser(description='Download cover art and banners from SteamGridDB.')
    parser.add_argument('-ld', '--lutris-database', type=str,
                        default=cfg.LUTRIS_DATABASE,
                        help='Path to the Lutris SQLite database.')
    parser.add_argument('--covers', action='store_true', help='Download covers only')
    parser.add_argument('--banners', action='store_true', help='Download banners only')
    parser.add_argument('-q', '--quiet', action='store_true', help='Suppress verbose output')
    
    args = parser.parse_args()
    
    verbose = not args.quiet
    setup_logging(verbose)
    
    if args.covers:
        count = fetch_all_missing(args.lutris_database, "covers", verbose)
        print("\nDownloaded {} new cover(s)".format(count))
    elif args.banners:
        count = fetch_all_missing(args.lutris_database, "banners", verbose)
        print("\nDownloaded {} new banner(s)".format(count))
    else:
        print("Downloading covers...")
        count_covers = fetch_all_missing(args.lutris_database, "covers", verbose)
        print("\nDownloading banners...")
        count_banners = fetch_all_missing(args.lutris_database, "banners", verbose)
        print("\nDownloaded {} new cover(s) and {} new banner(s)".format(count_covers, count_banners))

if __name__ == '__main__':
    main()
