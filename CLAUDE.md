# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Coding standards live in AGENTS.md:

@AGENTS.md

## Commands

The app uses only the standard library (Tkinter included); `requirements.txt` is just PyInstaller and its dependencies. Windows is the supported platform.

```shell
python app.py                  # run the GUI (needs a display)
python -m py_compile app.py rcon.py settings.py paths.py    # syntax check
python -m unittest discover -s tests -v    # run the test suite
python -m unittest tests.test_rcon.RCONClientTests.test_command_returns_response_text    # one test
```

Build the Windows executable. Use this rather than the shorter command in AGENTS.md, which omits the icon. It matches CI, and the `;` separator in `--add-data` is for Windows:

```powershell
python -m PyInstaller --onefile --windowed --name Gooby_RCON --icon assets/icon.ico --add-data "assets/icon.ico;assets" app.py
```

Tests live in `tests/` and use only `unittest`. They need no display or real server, and never touch a real settings file. CI runs them on PRs to `nightly` and `main` (Ubuntu, Python 3.14). There is no linter config. The build workflow on PRs to `nightly` checks that the PyInstaller build succeeds (Windows, Python 3.13).

## Branches and releases

- Flow is `feature branch -> nightly -> main`. Feature PRs target `nightly`, never `main`. A weekly workflow opens the `nightly` to `main` promotion PR.
- Every push to `main` publishes a GitHub release tagged `build-<workflow run number>`. The app has no version constant; do not add one.

## Architecture

Three layers: `rcon.py` holds `RCONClient` (protocol), `settings.py` holds `load_sessions`/`save_sessions` (persistence), and `app.py` holds the Tkinter UI (`GoobyRCON` plus the `SessionPickerDialog` and `OptionsDialog` windows). `paths.py` holds file locations. `rcon.py`, `settings.py` and `paths.py` must not import `tkinter` or `app`.

### Threading

Only the main thread may touch Tkinter. Connecting and each command run in short-lived daemon threads, which put `(msg_type, payload)` tuples on `GoobyRCON._ui_queue`. The main thread drains it every 100 ms and dispatches in `_handle_message`. Types are `connected`, `response`, `error` and `disconnected`; new background work should add a type there. `RCONClient._lock` serializes commands that overlap.

### RCON protocol

Minecraft Java Edition is the primary target, but Source Engine compatibility must be preserved. Things to know before changing `RCONClient`:

- `_recv` has no explicit end-of-response marker: it keeps reading while packets are 4096 bytes or longer, and treats a shorter one as the last.
- Response IDs are checked only for auth failure (`-1`), not matched to the request, so an unread or late packet shifts every later response.
- `connect` reads up to `MAX_AUTH_PACKETS` (4) packets after the auth request and skips any whose type is not 2. Source servers send an empty type 0 packet before the auth result, which this handles.
- A socket timeout during a command surfaces as `error`, not `disconnected`, and leaves the socket open.

### Settings and files

- `gooby_rcon_settings.json` and `gooby_rcon.log` are written to `APP_ROOT`: the repo root from source, or the executable's folder when frozen. Bundled assets resolve through `ASSET_DIR` (`sys._MEIPASS` when frozen).
- The settings file holds passwords in plaintext and is gitignored. Do not read out, modify or commit a developer's copy.
- Importing `rcon`, `settings` or `paths` creates no files. The log file is created only when `app.main()` calls `setup_logging()`.
- The format is `{"sessions": [...], "active_session": n}`, up to `MAX_SESSIONS` (5). `normalize_settings` also accepts the older single-profile format and its `username` key, and drops keys missing from `DEFAULT_SETTINGS`, so new profile fields must be added there.
- Sessions cannot be switched while connected.

## Minecraft context

The current GoobyPack-MC server targets Minecraft 1.21.11 with VanillaTweaks features, Waystones and Balm. Never assume those mods exist on other servers; keep RCON behavior server-agnostic unless a feature explicitly targets a documented version or mod.
