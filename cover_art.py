import os
import requests
import sqlite3

import config as cfg

def get_api_key():
    if os.path.isfile(cfg.API_KEY_FILE):
        with open(cfg.API_KEY_FILE, 'r') as f:
            key = f.read().rstrip('\n')
            return {'Authorization': 'Bearer ' + key}
    return None

def set_api_key(api):
    auth = {'Authorization': 'Bearer ' + api}
    r = requests.get('https://www.steamgriddb.com/api/v2/grids/game/1?dimensions=' + cfg.COVER_DIM, headers=auth)
    if r.status_code == 200:
        with open(cfg.API_KEY_FILE, 'w') as f:
            f.write(api)
        return True
    return False

def search_game(game, auth):
    res = requests.get('https://www.steamgriddb.com/api/v2/search/autocomplete/' + game, headers=auth).json()
    if len(res.get("data", [])) == 0:
        return None
    return res["data"][0]["id"]

def download_cover(slug, auth, verbose=True):
    if not os.path.isdir(cfg.COVER_PATH):
        os.makedirs(cfg.COVER_PATH, exist_ok=True)
    
    cover_file = os.path.join(cfg.COVER_PATH, slug + '.jpg')
    if os.path.isfile(cover_file):
        if verbose:
            print("  Cover for {} already exists".format(slug.replace('-', ' ').title()))
        return False
    
    gameid = search_game(slug, auth)
    if not gameid:
        if verbose:
            print("  Could not find cover for {}".format(slug.replace('-', ' ').title()))
        return False
    
    grids = requests.get(
        'https://www.steamgriddb.com/api/v2/grids/game/' + str(gameid) + '?dimensions=' + cfg.COVER_DIM,
        headers=auth
    ).json()
    
    try:
        url = grids["data"][0]["url"]
    except (KeyError, IndexError):
        if verbose:
            print("  Could not find cover for {}".format(slug.replace('-', ' ').title()))
        return False
    
    r = requests.get(url)
    with open(cover_file, 'wb') as f:
        f.write(r.content)
    
    if verbose:
        print("  Downloaded cover for {}".format(slug.replace('-', ' ').title()))
    return True

def fetch_all_missing_covers(dbpath, verbose=True):
    auth = get_api_key()
    if not auth:
        if verbose:
            print("No SteamGridDB API key found in {}".format(cfg.API_KEY_FILE))
        return 0
    
    conn = sqlite3.connect(dbpath)
    c = conn.execute('SELECT slug FROM games')
    games = c.fetchall()
    conn.close()
    
    count = 0
    for entry in games:
        if download_cover(entry[0], auth, verbose):
            count += 1
    return count
