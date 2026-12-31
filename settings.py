"""Load and save saved RCON connection profiles.

The settings file holds passwords in plaintext. Saves go through a temporary
file and os.replace, so a failed save leaves the previous file intact.
"""

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from paths import LEGACY_SETTINGS_FILE, SETTINGS_FILE, USER_FOLDER_MODE

log = logging.getLogger("gooby_rcon")

MAX_SESSIONS = 5
MIN_PORT = 1
MAX_PORT = 65535
DEFAULT_SESSION_NAME = "My Session"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 25575
CORRUPT_SUFFIX = ".corrupt"


class SettingsError(Exception):
    """Raised when the settings file cannot be written."""


@dataclass(frozen=True, slots=True)
class SessionProfile:
    """One saved RCON connection profile.

    Attributes:
        session_name: Name shown in the session picker.
        host: Server host name or IP address.
        port: RCON port, from MIN_PORT to MAX_PORT.
        password: RCON password, kept exactly as entered. Hidden from repr().
        save_password: True if the password is written to the settings file.
            When False, the password is kept in memory only.
    """

    session_name: str = DEFAULT_SESSION_NAME
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    password: str = field(default="", repr=False)
    save_password: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionProfile":
        """Build a profile from stored data, replacing invalid fields with defaults.

        Missing keys use defaults silently. An invalid value logs a warning that
        names the field but never the value. The old username key is used as the
        session name when session_name is absent. A missing save_password means
        True when a password is stored, so 0.9.5 profiles keep their passwords.

        Args:
            data: One session object from the settings file.

        Returns:
            A profile with every field valid.
        """
        name_key = "username" if "session_name" not in data and "username" in data else "session_name"
        password = _password_field(data)
        return cls(
            session_name=_required_text(data, name_key, DEFAULT_SESSION_NAME),
            host=_required_text(data, "host", DEFAULT_HOST),
            port=_port_field(data),
            password=password,
            save_password=_save_password_field(data, password),
        )

    def to_dict(self) -> dict[str, str | bool]:
        """Return the profile in the on-disk format, with the port as a string.

        The password is written as an empty string unless save_password is True.

        Returns:
            A dictionary that version 0.9.5 can read. The save_password key is
            ignored by 0.9.5.
        """
        return {
            "session_name": self.session_name,
            "host": self.host,
            "port": str(self.port),
            "password": self.password if self.save_password else "",
            "save_password": self.save_password,
        }

    def with_password(self, password: str) -> "SessionProfile":
        """Return a copy of this profile with a different in-memory password.

        Args:
            password: The password to keep for this run.

        Returns:
            A new profile with the same fields and the given password.
        """
        return replace(self, password=password)


def parse_port(value: object) -> int:
    """Convert a port setting to an int in the valid TCP port range.

    Args:
        value: An int, or a string of ASCII digits with optional surrounding
            whitespace.

    Returns:
        The port number, from MIN_PORT to MAX_PORT.

    Raises:
        ValueError: If the value is not a valid port. Booleans, floats and
            non-ASCII digits are rejected.
    """
    if isinstance(value, bool):
        raise ValueError("Port must be a whole number, not a boolean.")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and _is_ascii_digits(value.strip()):
        port = int(value.strip())
    else:
        raise ValueError("Port must be a whole number.")
    if not MIN_PORT <= port <= MAX_PORT:
        raise ValueError(f"Port must be {MIN_PORT}-{MAX_PORT}.")
    return port


def load_sessions() -> tuple[list[SessionProfile], int]:
    """Load saved connection profiles and the active profile index.

    A missing file gives defaults silently. A damaged file is renamed to
    the settings file name with ".corrupt" appended, and defaults are returned.

    Returns:
        The profiles, at most MAX_SESSIONS, and the active index, clamped
        into range.
    """
    data = _read_settings_object()
    if data is None:
        return [SessionProfile()], 0
    return _profiles_from_data(data)


def save_sessions(profiles: list[SessionProfile], active_index: int) -> None:
    """Persist up to MAX_SESSIONS profiles and the active profile index.

    Args:
        profiles: Profiles to store. Only the first MAX_SESSIONS are written.
        active_index: Index of the active profile.

    Raises:
        SettingsError: If the settings folder or file cannot be written. The
            message names the path only, never profile values.
    """
    payload = {
        "sessions": [profile.to_dict() for profile in profiles[:MAX_SESSIONS]],
        "active_session": active_index,
    }
    text = json.dumps(payload, indent=2)
    try:
        _ensure_settings_folder()
        _write_atomically(SETTINGS_FILE, text)
    except OSError as exc:
        reason = _describe_error(exc)
        log.error("Could not save settings to %s: %s", SETTINGS_FILE, reason)
        raise SettingsError(f"Could not save settings to {SETTINGS_FILE}: {reason}") from exc
    log.debug("Settings saved to %s", SETTINGS_FILE)


def migrate_legacy_settings() -> bool:
    """Move the settings file from the app folder to the per-user folder.

    The old file is read as text, written to SETTINGS_FILE with
    _write_atomically, and removed only after the write succeeds. Its content
    is not parsed, so a damaged file is left for load_sessions to handle.

    Returns:
        True if the settings were moved, even if the old file could not be
        removed. False if there was nothing to move, both files exist, the two
        paths are the same file, or the move failed.
    """
    if LEGACY_SETTINGS_FILE.resolve() == SETTINGS_FILE.resolve():
        return False
    if not LEGACY_SETTINGS_FILE.exists():
        return False
    if SETTINGS_FILE.exists():
        log.warning(
            "Old settings file %s was left in place because %s already exists. Check both files.",
            LEGACY_SETTINGS_FILE,
            SETTINGS_FILE,
        )
        return False
    return _move_legacy_settings()


def _move_legacy_settings() -> bool:
    """Copy the old settings file into the per-user folder, then remove it.

    Returns:
        True if the copy succeeded, even if the old file could not be removed.
        False if reading or writing failed, in which case the old file is untouched.
    """
    try:
        text = LEGACY_SETTINGS_FILE.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        log.warning(
            "Could not read old settings file %s; leaving it in place: %s",
            LEGACY_SETTINGS_FILE,
            _describe_error(exc),
        )
        return False
    try:
        _ensure_settings_folder()
        _write_atomically(SETTINGS_FILE, text)
    except OSError as exc:
        log.error("Could not write settings to %s; old file left in place: %s", SETTINGS_FILE, _describe_error(exc))
        return False
    _remove_legacy_file()
    log.info("Moved settings from %s to %s", LEGACY_SETTINGS_FILE, SETTINGS_FILE)
    return True


def _remove_legacy_file() -> None:
    """Delete the old settings file, logging a warning if that fails."""
    try:
        LEGACY_SETTINGS_FILE.unlink()
    except OSError as exc:
        log.warning(
            "Could not remove old settings file %s. It may contain passwords, so delete it by hand: %s",
            LEGACY_SETTINGS_FILE,
            _describe_error(exc),
        )


def _ensure_settings_folder() -> None:
    """Create the per-user settings folder with owner-only permissions if needed.

    Raises:
        OSError: If the folder cannot be created.
    """
    SETTINGS_FILE.parent.mkdir(mode=USER_FOLDER_MODE, parents=True, exist_ok=True)


def _describe_error(exc: BaseException) -> str:
    """Return a short error description that never includes file contents.

    Args:
        exc: The exception to describe.

    Returns:
        The OS error text when there is one, otherwise the exception type name.
    """
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return type(exc).__name__


def _is_ascii_digits(text: str) -> bool:
    """Return True if text is non-empty and made only of ASCII digits.

    Args:
        text: The text to check.

    Returns:
        True for strings such as "25575", False for "", "+1" or Arabic digits.
    """
    return text.isascii() and text.isdigit()


def _required_text(data: dict[str, Any], key: str, default: str) -> str:
    """Return a stripped, non-empty string field, or the default.

    Args:
        data: The session object being read.
        key: The field to read.
        default: Value used when the field is missing or invalid.

    Returns:
        The stripped text, or default.
    """
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, str) and value.strip():
        return value.strip()
    log.warning("Settings field %s is invalid; using the default.", key)
    return default


def _password_field(data: dict[str, Any]) -> str:
    """Return the stored password exactly as saved, or an empty string.

    Args:
        data: The session object being read.

    Returns:
        The password text, with spaces kept.
    """
    if "password" not in data:
        return ""
    value = data["password"]
    if isinstance(value, str):
        return value
    log.warning("Settings field password is invalid; using the default.")
    return ""


def _save_password_field(data: dict[str, Any], password: str) -> bool:
    """Return whether the password should be saved, using a default for old files.

    Args:
        data: The session object being read.
        password: The password already read from the same object.

    Returns:
        The stored flag. A missing flag is True only when a password is stored.
        An invalid flag falls back to the default, False.
    """
    if "save_password" not in data:
        return bool(password)
    value = data["save_password"]
    if isinstance(value, bool):
        return value
    log.warning("Settings field save_password is invalid; using the default.")
    return False


def _port_field(data: dict[str, Any]) -> int:
    """Return the stored port as an int, or the default port.

    Args:
        data: The session object being read.

    Returns:
        A valid port number.
    """
    if "port" not in data:
        return DEFAULT_PORT
    try:
        return parse_port(data["port"])
    except ValueError:
        log.warning("Settings field port is invalid; using the default.")
        return DEFAULT_PORT


def _active_index_field(data: dict[str, Any]) -> int:
    """Return the stored active index when it is an int that is not a bool.

    Args:
        data: The top-level settings object.

    Returns:
        The stored index, or 0 when it is missing or invalid.
    """
    if "active_session" not in data:
        return 0
    value = data["active_session"]
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    log.warning("Settings field active_session is invalid; using the first session.")
    return 0


def _profiles_from_list(raw_sessions: object) -> list[SessionProfile]:
    """Build profiles from the stored sessions list.

    Args:
        raw_sessions: The value stored under the sessions key.

    Returns:
        Up to MAX_SESSIONS profiles. A single default profile if none are usable.
    """
    if not isinstance(raw_sessions, list):
        log.warning("Settings field sessions is invalid; using the default.")
        return [SessionProfile()]
    profiles = []
    for item in raw_sessions[:MAX_SESSIONS]:
        if isinstance(item, dict):
            profiles.append(SessionProfile.from_dict(item))
        else:
            log.warning("Skipping a saved session that is not an object.")
    return profiles or [SessionProfile()]


def _profiles_from_data(data: dict[str, Any]) -> tuple[list[SessionProfile], int]:
    """Build profiles and the clamped active index from a settings object.

    A file without a sessions key is the old single-profile format.

    Args:
        data: The top-level settings object.

    Returns:
        The profiles and the active index.
    """
    if "sessions" in data:
        profiles = _profiles_from_list(data["sessions"])
    else:
        profiles = [SessionProfile.from_dict(data)]
    active_index = _active_index_field(data)
    active_index = max(0, min(active_index, len(profiles) - 1))
    log.debug("Settings loaded from %s", SETTINGS_FILE)
    return profiles, active_index


def _read_settings_object() -> dict[str, Any] | None:
    """Read the settings file as a JSON object.

    Returns:
        The parsed object, or None if the file is missing, unreadable or damaged.
    """
    text = _read_settings_text()
    if text is None:
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        _quarantine_corrupt_file("it is not valid JSON")
        return None
    if not isinstance(data, dict):
        _quarantine_corrupt_file("it is not a JSON object")
        return None
    return data


def _read_settings_text() -> str | None:
    """Read the settings file as UTF-8 text.

    Returns:
        The file text, or None if the file is missing, unreadable or not UTF-8.
        Only invalid UTF-8 renames the file to .corrupt.
    """
    try:
        return SETTINGS_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning("Could not read settings file %s: %s", SETTINGS_FILE, _describe_error(exc))
        return None
    except UnicodeDecodeError:
        _quarantine_corrupt_file("it is not valid UTF-8")
        return None


def _quarantine_corrupt_file(reason: str) -> None:
    """Rename a damaged settings file to a .corrupt backup, replacing any older backup.

    A failed rename is logged and otherwise ignored, so loading can continue.

    Args:
        reason: Short description of the damage, written to the log.
    """
    backup_path = SETTINGS_FILE.with_name(SETTINGS_FILE.name + CORRUPT_SUFFIX)
    try:
        os.replace(SETTINGS_FILE, backup_path)
    except OSError as exc:
        log.warning(
            "Settings file %s is damaged (%s) and could not be renamed: %s",
            SETTINGS_FILE,
            reason,
            _describe_error(exc),
        )
        return
    log.warning("Settings file is damaged (%s); moved it to %s and using defaults.", reason, backup_path)


def _write_atomically(path: Path, text: str) -> None:
    """Write text to path through a temporary file in the same folder.

    The temporary file is flushed, synced and then swapped in with os.replace,
    so path holds either the old or the new content. The temporary file is
    removed if any step fails.

    Args:
        path: The file to replace.
        text: The complete new content.

    Raises:
        OSError: If the temporary file cannot be created, written, synced or
            swapped in.
    """
    file_descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        _remove_temporary_file(temp_path)
        raise


def _remove_temporary_file(temp_path: Path) -> None:
    """Delete a temporary settings file, logging instead of raising on failure.

    Args:
        temp_path: The temporary file to delete.
    """
    try:
        temp_path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Could not remove temporary settings file %s: %s", temp_path, _describe_error(exc))
