# lutris-sync

A small self-hosted web UI that brings your **Lutris**, **Steam**, and **emulator**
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
  played / playtime / size / completion / name.
- **Detail panel** with play time, size, completion, and async
  HowLongToBeat + OpenCritic data (cached in memory), with links to the source
  pages.
- **Editing**: completion (and, for Lutris games, last-played/play-time).
  Steam and emulator sources are read-only apart from completion.
- **Add game** for Lutris (name + executable), with background cover fetching.
- **Artwork**: emulator covers come from SteamGridDB; Lutris covers come from
  SteamGridDB, preferring the official Steam CDN when the game maps to a Steam
  app; Steam art comes from the Steam CDN. Missing art shows a placeholder and
  downloads in the background.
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
git clone <this repo> lutris-sync
cd lutris-sync
python3 -m venv env
env/bin/pip install flask requests
# optional extras:
env/bin/pip install pyyaml vdf
```

## Run

```bash
env/bin/python app.py
```

Options:

| Flag | Default | Meaning |
|---|---|---|
| `-H`, `--host` | `127.0.0.1` | Address to bind |
| `-p`, `--port` | `5000` | Port to bind |
| `-ld`, `--lutris-database` | auto | Override the Lutris `pga.db` path |

Then open <http://127.0.0.1:5000>.

There's also `run_app.sh`, a convenience wrapper that kills any running copy,
starts the app in the background with the `env/` virtualenv, and writes output
to `daemon.log`:

```bash
./run_app.sh
tail -f daemon.log
```

## Configuration

Settings live in a small TOML file:

```
~/.local/share/lutris-sync/config.toml
```

(or `$XDG_DATA_HOME/lutris-sync/config.toml` if `XDG_DATA_HOME` is set). It's
entirely optional — if it doesn't exist, defaults are used. Start from the
example:

```bash
mkdir -p ~/.local/share/lutris-sync
cp config.example.toml ~/.local/share/lutris-sync/config.toml
$EDITOR ~/.local/share/lutris-sync/config.toml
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

# Library cache lifetime and periodic background refresh. Durations accept
# "30s" / "10m" / "6h" / "1d" (or plain seconds); refresh_interval = 0 disables
# the periodic rebuild. Your own edits invalidate the cache immediately.
# cache_ttl = "10m"
# refresh_interval = "6h"

# fetch_cover = true
# fetch_banner = true
# prefer_official_steam = true

# log_level = "INFO"
```

### Where your data lives

The app keeps its own files in a single folder, `<XDG_DATA_HOME>/lutris-sync/`
(default `~/.local/share/lutris-sync/`):

| File | Contents |
|---|---|
| `config.toml` | Your settings + the SteamGridDB key |
| `steam.db` | Steam completion overrides |
| `emulators.db` | Emulator completion overrides + cached sizes |
| `steamcache/` | Downloaded Steam art |
| `emulatorcache/` | Downloaded emulator art |

Lutris's own files are used in place and never moved:
`~/.local/share/lutris/pga.db`, `coverart/`, `banners/`, and
`~/.config/lutris/games/`.

Nothing is written to Steam — play time and collections are only read.

## Command-line tools

Besides `app.py`, there are backfill/diagnostic scripts. Run them with the same
virtualenv interpreter.

```bash
# Lutris: download missing covers/banners, compute sizes, import a completion list
env/bin/python lutris_source.py --covers --banners
env/bin/python lutris_source.py --sizes
env/bin/python lutris_source.py --completion-list games.txt

# Steam: list games/collections, backfill missing art
env/bin/python steam_source.py
env/bin/python steam_source.py --collections
env/bin/python steam_source.py --fetch-art

# Emulator: list consoles/games, compute sizes, fetch art (--dry-run avoids DB writes)
env/bin/python emulator_source.py
env/bin/python emulator_source.py --sizes
env/bin/python emulator_source.py --fetch-art
env/bin/python emulator_source.py --dry-run --sizes

# Move the app's data folder (e.g. from the old Lutris folder) and merge legacy apikey.txt
env/bin/python migrate_data.py --dry-run
env/bin/python migrate_data.py
```

## Migrating from an older layout

Earlier versions stored the sidecar databases and art caches inside Lutris's
data folder and kept the API key in `apikey.txt`. To consolidate everything into
the new store (with the app stopped):

```bash
env/bin/python migrate_data.py --dry-run   # preview
env/bin/python migrate_data.py             # move DBs/caches, merge apikey.txt into config.toml
```

Then edit `~/.local/share/lutris-sync/config.toml` and set `emulator_root`
(and `games_root` / `steam_root` if needed).

## Debugging help

**Turn up logging.** Set `log_level = "DEBUG"` in `config.toml` and restart.
If you start via `run_app.sh`, output goes to `daemon.log`.

**The startup log is a good first stop.** On boot the app logs the data dir and
per-source build timings, e.g.:

```
App data dir: /home/you/.local/share/lutris-sync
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
  `~/.local/share/lutris-sync/config.toml` (not inside the repo), that it's
  valid TOML, and restart the app.
- **No emulator games** — `emulator_root` is unset or wrong. Check with
  `env/bin/python emulator_source.py` (lists consoles/games) and
  `--dry-run` to inspect without touching the DB.
- **No Steam games** — the Steam root wasn't auto-detected. Set `steam_root` in
  `config.toml`. Installing `vdf` also improves filtering of Proton/tools.
- **No Lutris games** — the app expects `~/.local/share/lutris/pga.db`
  (or `$XDG_DATA_HOME/lutris/pga.db`). Override with `app.py -ld <path>`.
- **"Add game" fails** — install PyYAML, and either set `games_root` or give an
  absolute executable path.
- **Port already in use** — start with a different port, e.g. `app.py -p 5001`.
- **A game shows a placeholder** — art hasn't downloaded yet; it's fetched in
  the background on first view. Reload after a few seconds, or run a backfill.

**Checking without the web UI.** The source scripts print what the app sees, so
they're the quickest way to confirm a path or a naming problem:

```bash
env/bin/python emulator_source.py            # consoles + games + cleaned names
env/bin/python steam_source.py --collections # Steam collections
env/bin/python lutris_source.py --sizes      # force size scan
```
