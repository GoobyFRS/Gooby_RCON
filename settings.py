"""Load and save saved RCON connection profiles."""

import json
import logging

from paths import SETTINGS_FILE

log = logging.getLogger("gooby_rcon")

# Persistent Settings
DEFAULT_SETTINGS = {
    "host":         "127.0.0.1",
    "port":         "25575",
    "session_name": "My Session",
    "password":     "",
}
MAX_SESSIONS = 5


def normalize_settings(data: dict, session_name: str | None = None) -> dict:
    """Return one connection profile with supported defaults."""
    normalized = dict(DEFAULT_SETTINGS)
    for key, value in data.items():
        if key == "username" and "session_name" not in data:
            normalized["session_name"] = value
        elif key in normalized:
            normalized[key] = value

    if session_name is not None:
        normalized["session_name"] = session_name
    if not normalized.get("session_name"):
        normalized["session_name"] = DEFAULT_SETTINGS["session_name"]
    return normalized


def load_sessions() -> tuple[list[dict], int]:
    """Load saved connection profiles and the active profile index."""
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as file_handle:
                data = json.load(file_handle)
                if not isinstance(data, dict):
                    return [dict(DEFAULT_SETTINGS)], 0

                raw_sessions = data.get("sessions")
                if isinstance(raw_sessions, list):
                    sessions = [
                        normalize_settings(item)
                        for item in raw_sessions[:MAX_SESSIONS]
                        if isinstance(item, dict)
                    ]
                else:
                    sessions = [normalize_settings(data)]

                if not sessions:
                    sessions = [dict(DEFAULT_SETTINGS)]

                active_index = data.get("active_session", 0)
                if not isinstance(active_index, int):
                    active_index = 0
                active_index = max(0, min(active_index, len(sessions) - 1))

                log.debug(f"Settings loaded from {SETTINGS_FILE}")
                return sessions, active_index
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            log.warning(f"Could not load settings: {exc}")
    return [dict(DEFAULT_SETTINGS)], 0


def save_sessions(sessions: list[dict], active_index: int) -> None:
    """Persist connection profiles and the active profile index."""
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as file_handle:
            json.dump(
                {"sessions": sessions[:MAX_SESSIONS], "active_session": active_index},
                file_handle,
                indent=2,
            )
        log.debug(f"Settings saved to {SETTINGS_FILE}")
    except OSError as exc:
        log.error(f"Could not save settings: {exc}")
