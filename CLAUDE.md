# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Coding standards live in AGENTS.md:

@AGENTS.md

## Commands

The app uses only the standard library (Tkinter included); `requirements.txt` is just PyInstaller and its dependencies. Windows is the supported platform.

```shell
python app.py                  # run the GUI (needs a display)
python -m py_compile app.py rcon.py settings.py paths.py command_worker.py    # syntax check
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

Three layers: `rcon.py` holds `RCONClient` (protocol), `settings.py` holds `load_sessions`/`save_sessions` (persistence), and `app.py` holds the Tkinter UI (`GoobyRCON` plus the `SessionPickerDialog` and `OptionsDialog` windows). `command_worker.py` holds `CommandWorker`, which runs one connection's commands. `paths.py` holds file locations. `rcon.py`, `settings.py`, `command_worker.py` and `paths.py` must not import `tkinter` or `app`.

### Threading

Only the main thread may touch Tkinter. Connecting runs in a short-lived daemon thread. Each connection has one `CommandWorker` thread that runs its commands one at a time in submission order, and its results reach `GoobyRCON._ui_queue` as `UiMessage` objects. The main thread drains that queue every 100 ms and dispatches in `_handle_message`. `UiMessage.kind` is `connected`, `connect_failed`, `response`, `error` or `disconnected`; new background work should add a kind there. Command results set `client`, and `_handle_message` ignores a message whose client is no longer the active one. `CommandWorker` stops itself after a lost connection, and `GoobyRCON._disconnect` stops it before closing the client. `RCONClient._lock` still serializes commands that overlap.

### RCON protocol

Minecraft Java Edition is the primary target, but Source Engine compatibility must be preserved. Things to know before changing `RCONClient`:

- Command replies end with an end marker: after the first packet whose ID matches the command, `command` sends one empty type 0 packet with a new ID, and the reply ends when a packet with that ID arrives. Minecraft answers it with `Unknown request 0`; Source echoes it, sometimes twice. Packets with other IDs, including `-1`, are skipped. Do not send the marker with the command: vanilla Minecraft expects one packet per read.
- `MAX_PACKET_LENGTH`, `MAX_RESPONSE_BYTES`, `MAX_RESPONSE_PACKETS` and `MAX_COMMAND_BYTES` bound the reads and the command size. A command over `MAX_COMMAND_BYTES` raises `RCONError` before anything is sent.
- `connect` reads up to `MAX_AUTH_PACKETS` (4) packets after the auth request and skips any whose type is not 2. Source servers send an empty type 0 packet before the auth result, which this handles.
- Any socket failure, including a timeout, during `connect` or `command` closes the client and raises `RCONConnectionError`, so the GUI sees it as disconnected. A timed-out command may still have run on the server, and its message says so. Do not reuse a socket after a failure.
- `close()` takes no lock and may run on another thread while a command waits. It shuts the socket down before closing it, which wakes the blocked read. Each command and login uses its own local socket reference.

### Settings and files

- `gooby_rcon_settings.json` and `gooby_rcon.log` are written to `APP_ROOT`: the repo root from source, or the executable's folder when frozen. Bundled assets resolve through `ASSET_DIR` (`sys._MEIPASS` when frozen).
- The settings file holds passwords in plaintext and is gitignored. Do not read out, modify or commit a developer's copy.
- Importing `rcon`, `settings` or `paths` creates no files. The log file is created only when `app.main()` calls `setup_logging()`.
- The format is `{"sessions": [...], "active_session": n}`, up to `MAX_SESSIONS` (5). Profiles are `SessionProfile` objects. `SessionProfile.from_dict` falls back to defaults for invalid fields, and still accepts the older single-profile format and its `username` key. `to_dict` writes the port as a string so version 0.9.5 can read the file.
- A damaged settings file (invalid JSON, invalid UTF-8, or not an object) is renamed to `gooby_rcon_settings.json.corrupt`. Saves write a temporary file and then `os.replace` it in. A failed save raises `SettingsError`, and the GUI shows it without printing "Session saved."
- Sessions cannot be switched while connected or connecting.

## Minecraft context

The current GoobyPack-MC server targets Minecraft 1.21.11 with VanillaTweaks features, Waystones and Balm. Never assume those mods exist on other servers; keep RCON behavior server-agnostic unless a feature explicitly targets a documented version or mod.
