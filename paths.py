"""Resolve application file locations for source and frozen builds.

Settings and logs live in per-user folders. Importing this module creates no
folders; callers create them when they write.
"""

import os
import sys
from pathlib import Path

APP_NAME = "Gooby_RCON"
SETTINGS_FILE_NAME = "gooby_rcon_settings.json"
LOG_FILE_NAME = "gooby_rcon.log"
USER_FOLDER_MODE = 0o700

APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
ASSET_DIR = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "assets" if getattr(sys, "frozen", False) else APP_ROOT / "assets"


def _absolute_env_path(name: str) -> Path | None:
    """Return an environment variable as a path, only if it is absolute.

    Args:
        name: The environment variable to read.

    Returns:
        The path, or None if the variable is unset or not an absolute path.
    """
    value = os.environ.get(name, "")
    if not value:
        return None
    candidate = Path(value)
    return candidate if candidate.is_absolute() else None


def _windows_local_app_data() -> Path:
    """Return the per-user local application data folder on Windows.

    Returns:
        The LOCALAPPDATA folder, or ~/AppData/Local if it is unset.
    """
    return _absolute_env_path("LOCALAPPDATA") or Path.home() / "AppData" / "Local"


def user_config_dir() -> Path:
    """Return the per-user folder that holds the settings file.

    Returns:
        %LOCALAPPDATA%\\Gooby_RCON on Windows, ~/Library/Application Support/Gooby_RCON
        on macOS, and $XDG_CONFIG_HOME/Gooby_RCON (default ~/.config) elsewhere.
    """
    if sys.platform == "win32":
        return _windows_local_app_data() / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    config_home = _absolute_env_path("XDG_CONFIG_HOME") or Path.home() / ".config"
    return config_home / APP_NAME


def user_log_dir() -> Path:
    """Return the per-user folder that holds the log file.

    Returns:
        %LOCALAPPDATA%\\Gooby_RCON\\logs on Windows, ~/Library/Logs/Gooby_RCON
        on macOS, and $XDG_STATE_HOME/Gooby_RCON (default ~/.local/state) elsewhere.
    """
    if sys.platform == "win32":
        return _windows_local_app_data() / APP_NAME / "logs"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / APP_NAME
    state_home = _absolute_env_path("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return state_home / APP_NAME


SETTINGS_FILE = user_config_dir() / SETTINGS_FILE_NAME
LEGACY_SETTINGS_FILE = APP_ROOT / SETTINGS_FILE_NAME
LOG_FILE = user_log_dir() / LOG_FILE_NAME
ICON_FILE = ASSET_DIR / "icon.ico"
