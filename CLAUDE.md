# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Coding standards live in AGENTS.md:

@AGENTS.md

## Commands

The app uses only the standard library (Tkinter included); `requirements.txt` is just PyInstaller and its dependencies. Windows is the supported GUI platform; `cli.py` targets headless Linux.

```shell
python app.py                  # run the GUI (needs a display)
python cli.py --host <host>    # run the terminal client (no display needed)
python -m py_compile app.py theme.py dialogs.py rcon.py settings.py paths.py command_worker.py cli.py    # syntax check
python -m unittest discover -s tests -v    # run the test suite
python -m unittest tests.test_rcon.RCONClientTests.test_command_returns_response_text    # one test
```

Build the Windows executable. Use this rather than the shorter command in AGENTS.md, which omits the icon. It matches CI, and the `;` separator in `--add-data` is for Windows:

```powershell
python -m PyInstaller --onefile --windowed --name Gooby_RCON --icon assets/icon.ico --add-data "assets/icon.ico;assets" app.py
```

Tests live in `tests/` and use only `unittest`. They need no display or real server, and never touch a real settings file. CI runs them on PRs to `nightly` and `main` (Ubuntu, Python 3.14). There is no linter config. The build workflow (Windows, Python 3.14) runs only when started by hand, so PRs do not check the PyInstaller build.

## Branches and releases

- Flow is `feature branch -> nightly -> main`. Feature PRs target `nightly`, never `main`. A weekly workflow opens the `nightly` to `main` promotion PR.
- Running the build workflow by hand on `main` publishes a GitHub release tagged `build-<workflow run number>`. On any other branch it only builds and uploads the executable. The app has no version constant; do not add one.

## Architecture

Three layers: `rcon.py` holds `RCONClient` (protocol), `settings.py` holds `load_sessions`/`save_sessions` (persistence), and the Tkinter UI is split three ways. `app.py` holds `GoobyRCON`, the main window. `dialogs.py` holds `SessionPickerDialog`, `OptionsDialog` and `center_over_parent`. `theme.py` holds the `MC_*` colors, `FONT_*` constants and `make_button`, the shared flat button style (pass only the options that differ). `command_worker.py` holds `CommandWorker`, which runs one connection's commands. `paths.py` holds file locations. `cli.py` is the headless entry point. It uses `RCONClient` and `parse_port` directly, with no `CommandWorker` and no saved sessions. `rcon.py`, `settings.py`, `command_worker.py`, `paths.py` and `cli.py` must not import `tkinter`, `app`, `theme` or `dialogs`. `dialogs.py` must not import `app`.

### Threading

Only the main thread may touch Tkinter. Connecting runs in a short-lived daemon thread. Each connection has one `CommandWorker` thread that runs its commands one at a time in submission order, and its results reach `GoobyRCON._ui_queue` as `UiMessage` objects. `_ui_queue` is bounded by `MAX_UI_MESSAGES`, so worker threads may block on `put`. The UI thread never puts to it. The main thread drains at most `MAX_MESSAGES_PER_TICK` messages every 100 ms and dispatches each in `_handle_message`. The console is capped at `MAX_CONSOLE_LINES` by `_trim_console`, and `_history` is a deque capped at `MAX_HISTORY_ENTRIES`. `UiMessage.kind` is `connected`, `connect_failed`, `auth_failed`, `response`, `error` or `disconnected`; new background work should add a kind there. `auth_failed` is a login rejection, and the main thread forgets an unsaved password on it. Command results set `client`, and `_handle_message` ignores a message whose client is no longer the active one. `CommandWorker` stops itself after a lost connection, and `GoobyRCON._disconnect` stops it before closing the client. `RCONClient._lock` still serializes commands that overlap.

### RCON protocol

Minecraft Java Edition is the primary target, but Source Engine compatibility must be preserved. Things to know before changing `RCONClient`:

- Command replies end with an end marker: after the first packet whose ID matches the command, `command` sends one empty type 0 packet with a new ID, and the reply ends when a packet with that ID arrives. Minecraft answers it with `Unknown request 0`; Source echoes it, sometimes twice. Packets with other IDs, including `-1`, are skipped. Do not send the marker with the command: vanilla Minecraft expects one packet per read.
- `MAX_PACKET_LENGTH`, `MAX_RESPONSE_BYTES`, `MAX_RESPONSE_PACKETS` and `MAX_COMMAND_BYTES` bound the reads and the command size. A command over `MAX_COMMAND_BYTES` raises `RCONError` before anything is sent.
- `connect` reads up to `MAX_AUTH_PACKETS` (4) packets after the auth request and skips any whose type is not 2. Source servers send an empty type 0 packet before the auth result, which this handles.
- Any socket failure, including a timeout, during `connect` or `command` closes the client and raises `RCONConnectionError`, so the GUI sees it as disconnected. A timed-out command may still have run on the server, and its message says so. Do not reuse a socket after a failure.
- `close()` never takes `_lock`, so it can run on another thread while a command waits; it takes only the short `_state_lock`, never held during I/O. If a login or command is using the socket, `close()` only shuts it down, which wakes the blocked read, and that operation closes it when it ends. If nothing is using it, `close()` closes it directly. A queued command checks the socket it captured is still active once it gets `_lock`, and fails with `RCONConnectionError` if not. Operations track in-use sockets in a set, so an old operation never closes or affects a newer connection.

### Settings and files

- `paths.py` gives the per-user locations. `SETTINGS_FILE` comes from `user_config_dir()` and `LOG_FILE` from `user_log_dir()`: `%LOCALAPPDATA%\Gooby_RCON` on Windows, `~/Library/Application Support/Gooby_RCON` and `~/Library/Logs/Gooby_RCON` on macOS, and `$XDG_CONFIG_HOME` and `$XDG_STATE_HOME` (defaults `~/.config` and `~/.local/state`) on Linux. Only absolute environment values are used. Nothing is written beside the executable. `LEGACY_SETTINGS_FILE` is the 0.9.5 file in `APP_ROOT`, the repo root from source or the executable's folder when frozen. Bundled assets resolve through `ASSET_DIR` (`sys._MEIPASS` when frozen).
- The settings file may hold passwords in plaintext and is gitignored. Do not read out, modify or commit a developer's copy.
- Importing `rcon`, `settings` or `paths` creates no files or folders. `app.main()` calls `setup_logging()`, which creates the log folder, then `migrate_legacy_settings()`, which moves a 0.9.5 file into the settings folder. `save_sessions` creates the settings folder when it writes. If the log file cannot be opened, logging falls back to a `NullHandler`.
- The format is `{"sessions": [...], "active_session": n}`, up to `MAX_SESSIONS` (5). Profiles are `SessionProfile` objects. `SessionProfile.from_dict` falls back to defaults for invalid fields, and still accepts the older single-profile format and its `username` key. `to_dict` writes the port as a string so version 0.9.5 can read the file.
- `save_password` (default False) controls whether the password is written. `to_dict` writes an empty password when it is False, so the in-memory password never reaches disk. A missing `save_password` in a file means True when a password is stored, so 0.9.5 profiles keep theirs. The migration copies the file as is and keeps those passwords.
- `_connect` asks for the password on the UI thread when none is in memory. The entered password stays in memory for that profile until the app closes. On `auth_failed` it is cleared, so the next attempt asks again. Other failures keep it. With saving on, a prompted password is written after a successful login, and is also cleared on `auth_failed`. Passwords never go to logs, console output or error text.
- A damaged settings file (invalid JSON, invalid UTF-8, or not an object) is renamed to `gooby_rcon_settings.json.corrupt`. Saves write a temporary file and then `os.replace` it in. A failed save raises `SettingsError`, and the GUI shows it without printing "Session saved."
- Sessions cannot be switched while connected or connecting.

### Headless CLI

- `cli.py` writes replies to stdout. Status lines and errors go to stderr.
- Exit codes are the `EXIT_*` constants in `cli.py`. README documents them too, so keep both in step.
- The password comes only from `GOOBY_RCON_PASSWORD` or `getpass`. Never add a password option.
- A `GetPassWarning` is treated as an error, so piped commands are never read as the password.
- `cli.py` attaches a `NullHandler` to the `gooby_rcon` logger and writes no log file.
- Control characters are removed from server text before it is printed.
- Input lines are sent as typed. The CLI has no local commands, so `exit` and `quit` go to the server.

## Minecraft context

The current GoobyPack-MC server targets Minecraft 1.21.11 with VanillaTweaks features, Waystones and Balm. Never assume those mods exist on other servers; keep RCON behavior server-agnostic unless a feature explicitly targets a documented version or mod.
