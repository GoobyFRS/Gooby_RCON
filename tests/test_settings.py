"""Tests for loading and saving RCON session settings in a temporary file."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import settings
from settings import DEFAULT_SETTINGS, MAX_SESSIONS, load_sessions, save_sessions


def make_session(session_name: str, host: str = "127.0.0.1") -> dict[str, str]:
    """Build a complete session profile for tests.

    Args:
        session_name: Name shown in the session picker.
        host: Server host for the profile.

    Returns:
        A session dictionary with every supported key.
    """
    return {"host": host, "port": "25575", "session_name": session_name, "password": "test-password"}


class SettingsTests(unittest.TestCase):
    """Persistence behavior of settings.load_sessions and save_sessions."""

    def setUp(self):
        """Point settings.SETTINGS_FILE at a file in a temporary directory."""
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.settings_path = Path(temp_dir.name) / "gooby_rcon_settings.json"
        patcher = mock.patch.object(settings, "SETTINGS_FILE", self.settings_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_settings_file(self, data: dict) -> None:
        """Write raw settings data to the temporary settings file.

        Args:
            data: JSON-serializable settings content.
        """
        self.settings_path.write_text(json.dumps(data), encoding="utf-8")

    def test_save_then_load_round_trips(self):
        """Saved sessions and the active index load back unchanged."""
        sessions = [make_session("Alpha"), make_session("Beta", host="10.0.0.2")]
        save_sessions(sessions, 1)

        loaded_sessions, active_index = load_sessions()

        self.assertEqual(loaded_sessions, sessions)
        self.assertEqual(active_index, 1)

    def test_missing_file_loads_one_default_session(self):
        """With no settings file, one default session is active."""
        self.assertFalse(self.settings_path.exists())

        sessions, active_index = load_sessions()

        self.assertEqual(sessions, [DEFAULT_SETTINGS])
        self.assertEqual(active_index, 0)

    def test_legacy_single_profile_loads_username_as_session_name(self):
        """The old single-profile format loads, using username as the session name."""
        self._write_settings_file(
            {"username": "Steve", "host": "10.0.0.5", "port": "25576", "password": "test-password"}
        )

        sessions, active_index = load_sessions()

        self.assertEqual(
            sessions,
            [{"host": "10.0.0.5", "port": "25576", "session_name": "Steve", "password": "test-password"}],
        )
        self.assertEqual(active_index, 0)

    def test_save_keeps_only_max_sessions(self):
        """Saving more than MAX_SESSIONS sessions keeps the first MAX_SESSIONS."""
        sessions = [make_session(f"Session {number}") for number in range(MAX_SESSIONS + 2)]
        save_sessions(sessions, 0)

        written = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(written["sessions"], sessions[:MAX_SESSIONS])

    def test_load_keeps_only_max_sessions(self):
        """A file with more than MAX_SESSIONS sessions loads only the first MAX_SESSIONS."""
        sessions = [make_session(f"Session {number}") for number in range(MAX_SESSIONS + 2)]
        self._write_settings_file({"sessions": sessions, "active_session": 0})

        loaded_sessions, _ = load_sessions()

        self.assertEqual(loaded_sessions, sessions[:MAX_SESSIONS])

    def test_out_of_range_active_session_is_clamped(self):
        """An active index outside the session list is clamped into range."""
        sessions = [make_session("Alpha"), make_session("Beta")]
        for raw_index, expected_index in ((9, 1), (-3, 0)):
            with self.subTest(raw_index=raw_index):
                self._write_settings_file({"sessions": sessions, "active_session": raw_index})

                _, active_index = load_sessions()

                self.assertEqual(active_index, expected_index)


if __name__ == "__main__":
    unittest.main()
