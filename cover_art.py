import os
import re
import sys
import argparse
import logging
import sqlite3
import tempfile
import urllib.parse

import requests

import settings
import util
import match_overrides

logger = logging.getLogger(__name__)

STEAM_CDN_FILES = {
    "Cover": ["library_600x900_2x.jpg", "library_600x900.jpg"],
    "Banner": ["header_2x.jpg", "header.jpg"],
}

# App types on the Steam store that are treated as games (everything else, e.g.
# tools/apps/music/video, is skipped because only games have cover art).
STEAM_GAME_TYPES = {"game", "demo", "mod"}


def setup_logging(verbose=True):
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format=settings.LOG_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)]
    )


def get_api_key():
    key = settings.STEAMGRIDDB_API_KEY
    if key:
        logger.debug("Loaded SteamGridDB API key from %s", settings.CONFIG_FILE)
        return {'Authorization': 'Bearer ' + key}
    logger.warning("No SteamGridDB API key configured in %s", settings.CONFIG_FILE)
    return None


def set_api_key(api):
    auth = {'Authorization': 'Bearer ' + api}
    r = requests.get('https://www.steamgriddb.com/api/v2/grids/game/1?dimensions=' + settings.COVER_DIM, headers=auth)
    if r.status_code == 200:
        path = settings.write_api_key(api)
        logger.info("API key saved to %s", path)
        return True
    logger.error("Invalid API key")
    return False


def search_game(game, auth, exact_name=None):
    logger.debug("Searching for game: %s", game)
    res = requests.get(
        'https://www.steamgriddb.com/api/v2/search/autocomplete/' + game,
        headers=auth, timeout=15,
    ).json()
    data = res.get("data") or []
    if exact_name is not None:
        target = util.norm_name(exact_name)
        for item in data:
            if util.norm_name(item.get("name")) == target:
                return item
        return None
    if not data:
        logger.debug("No results found for game: %s", game)
        return None
    return data[0]


def _get_steam_app_id(game_id, auth):
    res = requests.get(
        f'https://www.steamgriddb.com/api/v2/games/id/{game_id}?platformdata=steam',
        headers=auth, timeout=15,
    ).json()
    platforms = res.get("data", {}).get("external_platform_data", {})
    steam = platforms.get("steam")
    if steam:
        try:
            return int(steam[0].get("id"))
        except (TypeError, ValueError):
            return None


def resolve_steam_appid(name, source=None, key=None, service=None,
                        service_id=None, auth=None, game_info=None):
    """Resolve a Steam appid for a game.

    Steam uses its key directly. Lutris uses service_id when the game is
    Steam-linked, otherwise an exact-name SteamGridDB match. Emulator games
    intentionally fall back to OpenCritic instead.
    """
    if source == "steam" and key:
        return {"steam_appid": str(key), "sgdb_game_id": None,
                "match_source": "steam"}
    if source == "lutris" and service == "steam" and service_id:
        return {"steam_appid": str(service_id), "sgdb_game_id": None,
                "match_source": "lutris-service"}
    if source != "lutris" or not name:
        return None
    if auth is None:
        api_key = settings.STEAMGRIDDB_API_KEY
        auth = {"Authorization": "Bearer " + api_key} if api_key else None
    if not auth:
        return None
    if game_info is None:
        game_info = search_game(urllib.parse.quote(name), auth, exact_name=name)
    elif util.norm_name(game_info.get("name")) != util.norm_name(name):
        return None
    if not game_info:
        return None
    game_id = game_info.get("id")
    if not game_id:
        return None
    appid = _get_steam_app_id(game_id, auth)
    if not appid:
        return None
    return {"steam_appid": str(appid), "sgdb_game_id": game_id,
            "match_source": "steamgriddb"}


def _get_steam_cdn_base(steam_app_id):
    url = f'https://store.steampowered.com/api/appdetails?appids={steam_app_id}'
    logger.debug("Fetching Steam app details for app ID %s", steam_app_id)
    try:
        r = requests.get(url, timeout=10)
    except requests.RequestException as exc:
        logger.warning("Steam store API request failed for app ID %s: %s", steam_app_id, exc)
        return None
    if r.status_code != 200:
        logger.warning("Steam store API returned %d for app ID %s", r.status_code, steam_app_id)
        return None
    try:
        data = r.json()
    except ValueError as exc:
        logger.warning("Steam store API returned invalid JSON for app ID %s: %s", steam_app_id, exc)
        return None
    app_data = data.get(str(steam_app_id), {}).get("data")
    if not app_data:
        logger.warning("No app data for Steam app ID %s", steam_app_id)
        return None
    app_type = str(app_data.get("type", "")).lower()
    if app_type and app_type not in STEAM_GAME_TYPES:
        logger.debug("Skipping non-game app ID %s (type=%s)", steam_app_id, app_type)
        return None
    header_image = app_data.get("header_image")
    if not header_image:
        logger.warning("No header_image for Steam app ID %s", steam_app_id)
        return None
    base = header_image.rsplit("/", 1)[0] + "/"
    logger.debug("Resolved Steam CDN base: %s", base)
    return base


def _last_path_segment(base):
    """Return the last non-empty path segment of a URL base (ignoring trailing /)."""
    return base.rstrip("/").rsplit("/", 1)[-1]


# Steam CDN content-hash folders are long hex strings (e.g. 40-char SHA-1).
_HASH_RE = re.compile(r'^[0-9a-fA-F]{16,}$')


def _base_has_hash_last_folder(base):
    """Whether a CDN base URL has a content hash as its last path segment."""
    return bool(_HASH_RE.match(_last_path_segment(base)))


def _parent_base(base):
    """Return the parent directory of a URL base (strip its last path segment)."""
    return base.rstrip("/").rsplit("/", 1)[0] + "/"


def _download_steam_official(steam_app_id, asset_type, filepath):
    filenames = STEAM_CDN_FILES.get(asset_type)
    if not filenames:
        return False
    base = _get_steam_cdn_base(steam_app_id)
    if not base:
        return False
    bases = [base]
    # Some CDN bases include a content-hash folder (e.g. .../<appid>/<hash>/).
    # If nothing is found there, also try the parent folder (the appid directory).
    if _base_has_hash_last_folder(base):
        parent = _parent_base(base)
        if parent != base:
            bases.append(parent)
            logger.debug("Steam CDN base has a hash folder; also trying parent %s", parent)
    for b in bases:
        for filename in filenames:
            url = b + filename
            logger.debug("Trying Steam official %s from %s", asset_type, url)
            try:
                r = requests.get(url, timeout=10)
            except requests.RequestException as exc:
                logger.warning("Steam CDN request failed for %s: %s", url, exc)
                continue
            if r.status_code == 200:
                with open(filepath, 'wb') as f:
                    f.write(r.content)
                return True
            logger.debug("Steam CDN returned %d for %s", r.status_code, url)
    logger.warning("Steam CDN failed for %s (app ID %s) - all sources exhausted", asset_type, steam_app_id)
    return False


def _log_download_result(game_name, game_id, steam_app_id, asset_type, source, filepath):
    if steam_app_id:
        logger.info(
            'Game: "%s" (SGDB ID: %d, Steam ID: %d) - using Steam %s %s -> %s',
            game_name, game_id, steam_app_id, source, asset_type, filepath
        )
    else:
        logger.info(
            'Game: "%s" (SGDB ID: %d) - using SGDB top %s -> %s',
            game_name, game_id, asset_type, filepath
        )


def _download_first_grid(grids, asset_type, filepath):
    """Download the first SteamGridDB grid URL to ``filepath``. Returns True on success."""
    try:
        url = grids["data"][0]["url"]
    except (KeyError, IndexError):
        logger.warning("No %s found", asset_type)
        return False
    logger.debug("Downloading %s from %s", asset_type, url)
    r = requests.get(url)
    with open(filepath, 'wb') as f:
        f.write(r.content)
    return True


def _download_url(url, filepath):
    """Download a direct artwork URL to ``filepath``. Returns True on success."""
    try:
        r = requests.get(url, timeout=30)
    except requests.RequestException as exc:
        logger.warning("Artwork download failed for %s: %s", url, exc)
        return False
    if r.status_code != 200 or not r.content:
        logger.warning("Artwork URL returned %d for %s", r.status_code, url)
        return False
    with open(filepath, 'wb') as f:
        f.write(r.content)
    return True


def _download_to_target(target, download):
    """Download via ``download(temp_path)`` and atomically replace ``target``.

    A failed refresh leaves the previous image in place instead of truncating it
    or leaving a partial JPEG behind.
    """
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, temp = tempfile.mkstemp(
        prefix=os.path.basename(target) + ".", suffix=".tmp",
        dir=parent or ".")
    os.close(fd)
    try:
        if not download(temp):
            return False
        try:
            mode = os.stat(target).st_mode & 0o777
        except OSError:
            mode = 0o644
        try:
            os.chmod(temp, mode)
        except OSError:
            pass
        os.replace(temp, target)
        return True
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass


def download_steam_asset(appid, asset_type, filepath, verbose=True, force=False):
    """Download official Steam CDN art for a Steam appid to ``filepath``.

    We already know the appid, so we query the Steam store ``appdetails`` API to
    resolve the CDN base (via :func:`_download_steam_official`) and download the
    image directly from the Steam CDN -- no SteamGridDB needed.
    """
    if os.path.isfile(filepath) and not force:
        logger.debug("%s already exists for appid %s, skipping", asset_type, appid)
        return False
    return _download_to_target(
        filepath,
        lambda temp: _download_steam_official(appid, asset_type, temp),
    )


def download_sgdb_asset(name, asset_type, filepath, auth=None, search_name=None,
                        force=False):
    """Download SteamGridDB art for a name directly to ``filepath``.

    Unlike :func:`download_asset` this stores to an explicit path (no Lutris
    slug needed). Used for emulator games, which have no official art source.
    ``search_name`` overrides the query while keeping the cache path stable.
    """
    if os.path.isfile(filepath) and not force:
        logger.debug("%s already exists for %s, skipping", asset_type, name)
        return False
    if auth is None:
        auth = get_api_key()
    if not auth:
        logger.warning("No SteamGridDB API key found, skipping %s", asset_type)
        return False

    query_name = (search_name or name or "").strip()
    if not query_name:
        logger.warning("No name available for %s", asset_type)
        return False
    query_name = match_overrides.art_name(query_name)
    query = urllib.parse.quote(query_name)
    game_info = search_game(query, auth)
    if not game_info:
        logger.warning("Could not find %s for %s", asset_type, query_name)
        return False

    game_id = game_info["id"]
    dim = settings.COVER_DIM if asset_type == "Cover" else settings.BANNER_DIM
    grids = requests.get(
        'https://www.steamgriddb.com/api/v2/grids/game/' + str(game_id) + '?dimensions=' + dim,
        headers=auth,
    ).json()
    if not _download_to_target(
            filepath,
            lambda temp: _download_first_grid(grids, asset_type, temp)):
        return False
    logger.info('Game: "%s" (SGDB ID: %d) - using SGDB top %s -> %s',
                game_info.get("name", query_name), game_id, asset_type, filepath)
    return True


def download_asset(slug, auth, asset_type, dim, path, official_only=False,
                   verbose=True, search_name=None, force=False):
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
        logger.debug("Created directory: %s", path)

    filename = slug + '.jpg'
    filepath = os.path.join(path, filename)
    if os.path.isfile(filepath) and not force:
        logger.debug("%s already exists for %s, skipping", asset_type, slug)
        return False

    override_url = match_overrides.art_urls("lutris", slug).get(asset_type.lower())
    if override_url:
        logger.info("Using %s artwork override for %s: %s",
                    asset_type, slug, override_url)
        if _download_to_target(
                filepath,
                lambda temp: _download_url(override_url, temp)):
            logger.info("Downloaded %s for %s from override -> %s",
                        asset_type, slug, filepath)
            return True
        logger.warning("Artwork override failed for %s; keeping existing art", slug)
        return False

    if not auth:
        logger.warning("No SteamGridDB API key; cannot fetch %s for %s",
                       asset_type, slug)
        return False

    # Lutris slugs are stable, but display names can be edited. Search by the
    # current display name while still storing under the stable slug.
    query_name = (search_name or slug).strip() or slug
    query_name = match_overrides.art_name(query_name)
    logger.info("Searching for %s: %s", asset_type, query_name)
    game_info = search_game(urllib.parse.quote(query_name), auth)
    if not game_info:
        logger.warning("Could not find %s for %s", asset_type, query_name)
        return False

    game_id = game_info["id"]
    game_name = game_info.get("name", query_name)
    used = {"steam_appid": None, "source": "SGDB"}

    def _download(temp):
        if official_only:
            steam_app_id = _get_steam_app_id(game_id, auth)
            if steam_app_id:
                if _download_steam_official(steam_app_id, asset_type, temp):
                    used["steam_appid"] = steam_app_id
                    used["source"] = "official"
                    return True
                logger.warning(
                    'Steam CDN failed for "%s" (app %d), falling back to SGDB',
                    game_name, steam_app_id
                )
            else:
                logger.info(
                    'Game: "%s" (SGDB ID: %d, no Steam ID) - no Steam official available, using SGDB top %s',
                    game_name, game_id, asset_type
                )

        logger.debug("Fetching %s grid data for game ID %d", asset_type, game_id)
        grids = requests.get(
            'https://www.steamgriddb.com/api/v2/grids/game/' + str(game_id) + '?dimensions=' + dim,
            headers=auth
        ).json()
        if not _download_first_grid(grids, asset_type, temp):
            return False
        used["steam_appid"] = None
        used["source"] = "SGDB"
        return True

    if not _download_to_target(filepath, _download):
        return False

    _log_download_result(game_name, game_id, used["steam_appid"], asset_type,
                         used["source"], filepath)
    return True


def download_cover(slug, auth, verbose=True, search_name=None, force=False):
    return download_asset(
        slug, auth, "Cover", settings.COVER_DIM, settings.COVER_PATH,
        official_only=settings.USE_STEAM_OFFICIAL_ART, verbose=verbose,
        search_name=search_name, force=force)


def download_banner(slug, auth, verbose=True, search_name=None, force=False):
    return download_asset(
        slug, auth, "Banner", settings.BANNER_DIM, settings.BANNER_PATH,
        official_only=settings.USE_STEAM_OFFICIAL_ART, verbose=verbose,
        search_name=search_name, force=force)


def fetch_all_missing(dbpath, asset_type, verbose=True):
    auth = get_api_key()
    if not auth:
        logger.warning(
            "No SteamGridDB API key found in %s; only direct artwork "
            "overrides will be downloaded", settings.CONFIG_FILE)

    if asset_type == "covers":
        download_func = download_cover
    elif asset_type == "banners":
        download_func = download_banner
    else:
        logger.error("Unknown asset type: %s", asset_type)
        return 0

    logger.info("Scanning database for games missing %s: %s", asset_type, dbpath)
    conn = sqlite3.connect(dbpath)
    c = conn.execute('SELECT slug, name FROM games')
    games = c.fetchall()
    conn.close()

    logger.info("Found %d games in database", len(games))
    count = 0
    for slug, name in games:
        if not auth and not match_overrides.art_urls("lutris", slug):
            continue
        if download_func(slug, auth, verbose=verbose, search_name=name):
            count += 1

    logger.info("Downloaded %d new %s", count, asset_type)
    return count


def run_test():
    setup_logging(verbose=True)

    auth = get_api_key()
    if not auth:
        logger.error("No API key found, cannot run test")
        return

    import tempfile
    slug = "bioshock-2-remastered"
    test_game = "BioShock 2 Remastered"

    logger.info("=== Starting test for: %s ===", test_game)

    with tempfile.TemporaryDirectory() as tmpdir:
        official_dir = os.path.join(tmpdir, "official")
        sgdb_dir = os.path.join(tmpdir, "sgdb")

        for label, official_only, out_dir in [("Steam official", True, official_dir),
                                               ("SGDB top result", False, sgdb_dir)]:
            logger.info("--- Testing %s ---", label)
            for asset_type, dim, asset_dir in [("Cover", settings.COVER_DIM, "coverart"),
                                               ("Banner", settings.BANNER_DIM, "banners")]:
                dest = os.path.join(out_dir, asset_dir)
                result = download_asset(
                    slug, auth, asset_type, dim, dest,
                    official_only=official_only, verbose=True
                )
                filepath = os.path.join(dest, slug + ".jpg")
                if result and os.path.isfile(filepath):
                    size = os.path.getsize(filepath)
                    print("  %s %s: OK (%d bytes)" % (label, asset_type, size))
                else:
                    print("  %s %s: FAILED" % (label, asset_type))

    logger.info("=== Test complete ===")


def main():
    parser = argparse.ArgumentParser(description='Download cover art and banners from SteamGridDB.')
    parser.add_argument('-ld', '--lutris-database', type=str,
                        default=settings.LUTRIS_DATABASE,
                        help='Path to the Lutris SQLite database.')
    parser.add_argument('--covers', action='store_true', help='Download covers only')
    parser.add_argument('--banners', action='store_true', help='Download banners only')
    parser.add_argument('-q', '--quiet', action='store_true', help='Suppress verbose output')
    parser.add_argument('--test', action='store_true', help='Run test for BioShock 2 Remastered')

    args = parser.parse_args()

    verbose = not args.quiet
    setup_logging(verbose)

    if args.test:
        run_test()
        return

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
