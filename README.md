# Gooby_RCON

Gooby_RCON is a Minecraft-first desktop client for connecting to Minecraft and
Source Engine servers over the Source-style RCON protocol. It provides a
console-style interface for sending commands, reading server output, and
managing servers without opening the full server GUI.

Download the latest build from [Releases](https://github.com/GoobyFRS/Gooby_RCON/releases/latest).

## Project Setup

Gooby_RCON currently provides a Windows Tkinter GUI. Python 3.14 is the
development version; CI tests and the Windows build use it too.

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Launch the GUI with:

```powershell
venv\Scripts\python app.py
```

Build the Windows executable with:

```powershell
venv\Scripts\python -m PyInstaller --onefile --windowed --name Gooby_RCON --icon assets/icon.ico --add-data "assets/icon.ico;assets" app.py
```

If PyInstaller fails with `WinError 5` or `Access is denied`, close any running `Gooby_RCON.exe` and delete the existing file in the `dist` folder before rebuilding.

![Demo](assets/gooby_rcon.webp)

## Running Tests

The test suite uses the standard library `unittest` and needs no display, network
access or real RCON server. Run it from the repository root:

```powershell
python -m unittest discover -s tests -v
```

Run a single test by its dotted path:

```powershell
python -m unittest tests.test_rcon.RCONClientTests.test_command_returns_response_text
```

## Sessions

Open **Options > Options...** to open the session picker. Gooby_RCON supports
up to five saved connection profiles.

- Click a session name or its dot to select it.
- The active session has a green dot; inactive sessions have gray dots.
- Click the pencil button to edit a session.
- Clicking an empty slot opens a new session editor.
- Session profiles and the active session persist across restarts.
- Settings from version 0.9.5, which were saved beside the app, move to the
  per-user folder the first time this version starts. The console says so, and
  the profiles appear as they were. If both the old and new files exist, both
  are left alone and the console says the old one is not used.

Settings and logs are stored in these per-user locations:

| Platform | Settings file | Log file |
| --- | --- | --- |
| Windows | `%LOCALAPPDATA%\Gooby_RCON\gooby_rcon_settings.json` | `%LOCALAPPDATA%\Gooby_RCON\logs\gooby_rcon.log` |
| macOS | `~/Library/Application Support/Gooby_RCON/gooby_rcon_settings.json` | `~/Library/Logs/Gooby_RCON/gooby_rcon.log` |
| Linux | `$XDG_CONFIG_HOME/Gooby_RCON/gooby_rcon_settings.json` (default `~/.config`) | `$XDG_STATE_HOME/Gooby_RCON/gooby_rcon.log` (default `~/.local/state`) |

Each profile has a **Save password** checkbox in its editor. It is off for new
profiles. When it is off, the password is not written to the settings file. Gooby_RCON
asks for it the first time you connect to that session in each run. The password
is then kept in memory until the app closes. A rejected login clears it, so you
are asked again. Turn the checkbox on to store the password instead.

Saved passwords are stored in the settings file without encryption. Do not
commit, share, or log that file. Turning the checkbox off and saving removes the
stored password from the file.

## Headless Linux Use

Ubuntu Server and other headless systems are not currently supported by the GUI.
There is no CLI mode yet; headless terminal support is tracked in
[issue #20](https://github.com/GoobyFRS/Gooby_RCON/issues/20).

## Network Security

Run RCON inside a trusted private network such as Tailscale. Tailscale reduces
network exposure but does not replace strong RCON passwords or safe credential
handling.

## Branch and Release Flow

Development follows a controlled promotion path:

```text
feature branch -> nightly -> main
```

- Feature branches merge into `nightly` through pull requests.
- A weekly workflow opens a `nightly` to `main` promotion pull request.
- Releases are published by running the build workflow by hand on `main`. On any
  other branch it only builds the executable.
- `main` is the release branch; do not merge feature work directly into it.
