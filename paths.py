"""Resolve application file locations for source and frozen builds."""

import sys
from pathlib import Path

APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
ASSET_DIR = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "assets" if getattr(sys, "frozen", False) else APP_ROOT / "assets"
LOG_FILE = APP_ROOT / "gooby_rcon.log"
SETTINGS_FILE = APP_ROOT / "gooby_rcon_settings.json"
ICON_FILE = ASSET_DIR / "icon.ico"
