# Mandala

Mandala is a small self-hosted web UI that brings your **Lutris**, **Steam**, and **emulator**
libraries together in one place: a cover/banner grid with search, categories,
sorting, a detail panel (including HowLongToBeat and OpenCritic lookups) and
basic editing. It's a single Flask app plus a handful of command-line helpers.

## What it does

- **Merges three sources** into one library:
  - **Lutris** — reads your Lutris database (`pga.db`).
  - **Steam** — reads your installed Steam games from local files (no login/API).
  - **Emulator** — treats a folder tree (one folder per console, e.g. `ps2/`,
    `switch/`) as a library.
- **Cover/banner grid** with search, a category sidebar, and sorting by last
  played / playtime / HLTB Main / OpenCritic / size / completion / release date /
  name.
- **Detail panel** with play time, size, completion, release date, and async
  HowLongToBeat + OpenCritic data (persisted in `metadata.db`), with links to
  the source pages, a per-game metadata refresh button, and a per-game artwork
  refresh button. When `arsa_url` is configured (and arsa runs with
  `--web --web-control`), Lutris and Steam games also get a **Play** button that
  obtains a one-time launch grant from arsa, streams the session in the browser,
  and returns to Mandala with that game’s detail and active category restored
  when the session or game ends.
- **Editing**: completion (and, for Lutris games, last-played/play-time and
  category membership using existing Lutris categories). Lutris and emulator
  games also get last-played/play-time editing; emulator categories add extra
  existing categories on top of the console. Setting a completion date moves
  last played forward when it is missing or earlier. Steam is read-only apart
  from completion.
- **Add game** for Lutris (name + executable), with background cover fetching.
- **Artwork**: emulator covers come from SteamGridDB; Lutris covers come from
  SteamGridDB, searching by the current display name and preferring the official
  Steam CDN when the game maps to a Steam app; Steam art comes from the Steam
  CDN, with a SteamGridDB fallback when the CDN has no suitable image. Missing
  art shows a placeholder and downloads in the background, and artwork can be
  force-refreshed from the detail panel.
- **Installable PWA** (service worker + manifest) for a home-screen app feel.

Everything is read-only for third-party data except a couple of small sidecar
databases used for your own overrides; details below.

## Requirements

- **Python 3.11+** (uses the standard-library `tomllib`).
- Python packages:
  - **Flask** and **requests** (required).
  - **PyYAML** (optional — needed to *add* Lutris games via the UI).
  - **vdf** (optional — improves Steam tool/non-game filtering).
- A **SteamGridDB API key** if you want Lutris/emulator artwork
  (free at <https://www.steamgriddb.com>).
- Any of Lutris, Steam and/or an emulator ROM tree. Sources you don't have can
  be disabled or simply left empty.

## Install

```bash
git clone <this repo> mandala
cd mandala
python3 -m venv env
env/bin/pip install flask requests
# optional extras:
env/bin/pip install pyyaml vdf
```

## Run

```bash
env/bin/python mandala.py
```

Options:

| Flag | Default | Meaning |
|---|---|---|
| `-H`, `--host` | `127.0.0.1` | Address to bind |
| `-p`, `--port` | `5000` | Port to bind |
| `-ld`, `--lutris-database` | auto | Override the Lutris `pga.db` path |

Then open <http://127.0.0.1:5000>.

`app.py` remains as a compatibility shim, so existing `python app.py` commands
still work.

## Configuration

Settings live in a small TOML file:

```
~/.local/share/mandala/config.toml
```

(or `$XDG_DATA_HOME/mandala/config.toml` if `XDG_DATA_HOME` is set). It's
entirely optional — if it doesn't exist, defaults are used. Start from the
example:

```bash
mkdir -p ~/.local/share/mandala
cp config.example.toml ~/.local/share/mandala/config.toml
$EDITOR ~/.local/share/mandala/config.toml
```

All keys are optional. The common ones:

```toml
# Emulator ROM root: one folder per console (ps2, ps3, switch, ...).
# Set this if you use the emulator source.
emulator_root = "/mnt/nas/Games/emulators"

# Steam install root. Leave empty to auto-detect (native, ~/.steam,
# Flatpak, Snap).
# steam_root = "/home/you/.local/share/Steam"

# Base directory for Lutris game folders, used by "Add game" and size scans.
# games_root = "/mnt/nas/Games/pc"

# Enable/disable each source (all true by default).
# lutris_enabled = true
# steam_enabled = true
# emulator_enabled = true

# SteamGridDB key for Lutris/emulator artwork. Can also be set via the
# STEAMGRIDDB_API_KEY environment variable.
# api_key = ""

# Category for newly added Lutris games.
# default_category = "AAA"

# Base URL of the arsa web endpoint. When set, Lutris and Steam games get a
# Play button that opens arsa and returns here when the game/session ends.
# Mandala asks arsa for a single-use launch grant over loopback using the token
# arsa writes when started with --web-control. Return to the same game/category.
# arsa_url = "https://play.example.com"
# Only needed to override defaults:
# arsa_controller_url = "http://127.0.0.1:4792"
# arsa_controller_token_file = ""     # default: ~/.local/share/arsa/controller_token

# Library cache lifetime and periodic background refresh. Durations accept
# "30s" / "10m" / "6h" / "1d" (or plain seconds); refresh_interval = 0 disables
# the periodic rebuild. Your own edits invalidate the cache immediately, and
# changes made in Lutris itself are picked up on the next request.
# cache_ttl = "10m"
# refresh_interval = "6h"

# fetch_cover = true
# fetch_banner = true
# prefer_official_steam = true

# log_level = "INFO"
```

### Where your data lives

The app keeps its own files in a single folder, `<XDG_DATA_HOME>/mandala/`
(default `~/.local/share/mandala/`):

| File | Contents |
|---|---|
| `config.toml` | Your settings + the SteamGridDB key |
| `lutris.db` | Lutris completion + size overrides (keyed by slug) |
| `steam.db` | Steam completion overrides |
| `emulators.db` | Emulator completion, playtime, last-played and category overrides + cached sizes |
| `metadata.db` | HLTB/OpenCritic metadata + release dates, shared across sources |
| `steamcache/` | Downloaded Steam art |
| `emulatorcache/` | Downloaded emulator art |

Lutris's own files are used in place and never moved:
`~/.local/share/lutris/pga.db`, `coverart/`, `banners/`, and
`~/.config/lutris/games/`. The only thing we write back to `pga.db` is the
native play-time/last-played fields when you edit a Lutris game; our own
completion/size data lives in `lutris.db`.

Games added, edited, or removed directly in Lutris are detected from `pga.db`
and reflected on the next UI load or action, or when you return to the tab.

Nothing is written to Steam — play time and collections are only read.

## Upgrading from lutris-sync

The app's data folder is now `mandala`. Stop the app and move the old folder
once (run the dry run first):

```bash
env/bin/python migrate_data.py --old-name lutris-sync --new-name mandala --dry-run
env/bin/python migrate_data.py --old-name lutris-sync --new-name mandala
```

This moves `config.toml`, the sidecar databases, the metadata cache, and the
art caches. Auth settings and the session secret move with the config, so
existing sessions stay valid. If the old folder exists and the new config is
missing, the app logs a warning instead of silently starting empty.

## Authentication

Password authentication is **enabled by default**. On first start without a
configured password, Mandala asks for a password and confirmation (the same
prompt as `--set-password`) before serving requests. To set or change the
password explicitly:

```bash
env/bin/python mandala.py --set-password
```

This stores a password hash and sets `auth_enabled = true` in `config.toml`;
the app asks for the password on the next start. Sessions last 90 days by
default (`auth_session_days`), a per-session CSRF token protects edits, and
failed logins are rate-limited (`auth_login_rate_limit`, per IP).

When enabled, every route except `/login` is protected. Use HTTPS if you expose
the app beyond localhost; `auth_cookie_secure = "auto"` marks the session cookie
Secure only for HTTPS requests (or when a proxy sends
`X-Forwarded-Proto: https`). If `auth_session_secret` is omitted, one is generated
and saved on first start. Logging out also clears the service-worker caches.

To turn authentication off, set `auth_enabled = false` in `config.toml`.

## Command-line tools

Besides `mandala.py`, there are backfill/diagnostic scripts. Run them with the same
virtualenv interpreter.

```bash
# Lutris: download missing covers/banners, compute sizes, import a completion list
env/bin/python lutris_source.py --covers --banners
env/bin/python lutris_source.py --sizes
env/bin/python lutris_source.py --completion-list games.txt

# Repair Lutris last-played from existing completion dates (stop the app first;
# the real run creates a pga.db backup)
env/bin/python lutris_source.py --fix-lastplayed --dry-run
env/bin/python lutris_source.py --fix-lastplayed

# Steam: list games/collections, backfill missing art
env/bin/python steam_source.py
env/bin/python steam_source.py --collections
env/bin/python steam_source.py --fetch-art

# Emulator: list consoles/games, compute sizes, fetch art (--dry-run avoids DB writes)
env/bin/python emulator_source.py
env/bin/python emulator_source.py --sizes
env/bin/python emulator_source.py --fetch-art
env/bin/python emulator_source.py --dry-run --sizes

# Metadata: fill missing HLTB/OpenCritic data and retry unsuccessful lookups
env/bin/python metadata.py --sync
env/bin/python metadata.py --missing
env/bin/python metadata.py --stale

# Re-fetch every title (successful metadata is kept indefinitely otherwise)
env/bin/python metadata.py --all --force

# Limit to one source / a few titles, or inspect without fetching
env/bin/python metadata.py --source steam --limit 20 --dry-run
```

Successful HLTB/OpenCritic values never expire automatically. The batch script
deduplicates by normalized title, fetches each title once, stores results in
`metadata.db`, and uses `--delay` (default 1 second) to avoid hammering the
services. `--sync` (the default) fills missing data and retries previously
unsuccessful lookups; `--missing` only considers never-attempted titles, and
`--stale` only retries rows without successful data. `--sync` also fills
missing release dates from the Steam Store API, falling back to OpenCritic;
`--all` refreshes them.

## Debugging help

**Turn up logging.** Set `log_level = "DEBUG"` in `config.toml` and restart.

**The startup log is a good first stop.** On boot the app logs the data dir and
per-source build timings, e.g.:

```
App data dir: /home/you/.local/share/mandala
Warming library cache...
Library sources: lutris=0.002s (412) steam=0.140s (87) emulator=0.009s (156) merge=0.000s
Library cache ready in 0.151s (655 games)
```

**Common problems**

- **No covers/banners for Lutris or emulator games** — no SteamGridDB key. Look
  for `No SteamGridDB API key configured` in the log and add `api_key` to
  `config.toml`. (Steam art comes from the Steam CDN and doesn't need a key.)
  You can pre-fetch with the `--fetch-art` / `--covers --banners` commands above.
- **Config edits don't apply** — confirm the file is at
  `~/.local/share/mandala/config.toml` (not inside the repo), that it's
  valid TOML, and restart the app.
- **No emulator games** — `emulator_root` is unset or wrong. Check with
  `env/bin/python emulator_source.py` (lists consoles/games) and
  `--dry-run` to inspect without touching the DB.
- **No Steam games** — the Steam root wasn't auto-detected. Set `steam_root` in
  `config.toml`. Installing `vdf` also improves filtering of Proton/tools.
- **No Lutris games** — the app expects `~/.local/share/lutris/pga.db`
  (or `$XDG_DATA_HOME/lutris/pga.db`). Override with `mandala.py -ld <path>`.
- **"Add game" fails** — install PyYAML, and either set `games_root` or give an
  absolute executable path.
- **Port already in use** — start with a different port, e.g. `mandala.py -p 5001`.
- **A game shows a placeholder** — art hasn't downloaded yet; it's fetched in
  the background on first view. Reload after a few seconds, or run a backfill.

**Checking without the web UI.** The source scripts print what the app sees, so
they're the quickest way to confirm a path or a naming problem:

```bash
env/bin/python emulator_source.py            # consoles + games + cleaned names
env/bin/python steam_source.py --collections # Steam collections
env/bin/python lutris_source.py --sizes      # force size scan
```
