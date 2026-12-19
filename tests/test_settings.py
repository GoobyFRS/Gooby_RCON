"""Tests for loading and saving RCON session settings in a temporary folder."""

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import settings
from settings import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_SESSION_NAME,
    MAX_SESSIONS,
    SessionProfile,
    SettingsError,
    load_sessions,
    migrate_legacy_settings,
    parse_port,
    save_sessions,
)

LOG_NAME = "gooby_rcon"
CORRUPT_FILE_NAME = "gooby_rcon_settings.json.corrupt"
TEST_PASSWORD = "test-password"
PADDED_PASSWORD = "  padded secret  "
SECRET_MARKER = "secret-marker-7731"
INVALID_PORT_VALUES = (0, 70000, True, False, "abc", "", "-1", "+25575", "25575.0", 25576.0, "\u0662\u0665\u0665\u0667\u0665")


def make_session(session_name: str, host: str = "127.0.0.1") -> SessionProfile:
    """Build a complete session profile for tests.

    Args:
        session_name: Name shown in the session picker.
        host: Server host for the profile.

    Returns:
        A SessionProfile with every field set.
    """
    return SessionProfile(
        session_name=session_name,
        host=host,
        port=25575,
        password=TEST_PASSWORD,
        save_password=True,
    )


def make_raw_session(session_name: str, host: str = "127.0.0.1") -> dict[str, str]:
    """Build a session in the on-disk format, with the port stored as a string.

    Args:
        session_name: Name stored for the session.
        host: Host stored for the session.

    Returns:
        A dictionary as version 0.9.5 wrote it.
    """
    return {"host": host, "port": "25575", "session_name": session_name, "password": TEST_PASSWORD}


class SettingsTestCase(unittest.TestCase):
    """Point settings.SETTINGS_FILE at a temporary folder for each test."""

    def setUp(self):
        """Create a temporary settings folder and patch the settings path into it."""
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_folder = Path(temp_dir.name)
        self.settings_path = self.temp_folder / "gooby_rcon_settings.json"
        patcher = mock.patch.object(settings, "SETTINGS_FILE", self.settings_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_settings_file(self, data: object) -> None:
        """Write JSON-serializable data to the temporary settings file.

        Args:
            data: Content to write as JSON.
        """
        self.settings_path.write_text(json.dumps(data), encoding="utf-8")

    def _write_raw_text(self, content: bytes) -> None:
        """Write raw bytes to the temporary settings file.

        Args:
            content: Bytes to write, which need not be valid UTF-8.
        """
        self.settings_path.write_bytes(content)


class SessionProfileTests(SettingsTestCase):
    """Field validation and serialization of SessionProfile."""

    def test_repr_hides_password(self):
        """The password does not appear in repr() output."""
        profile = SessionProfile(password=SECRET_MARKER)

        self.assertNotIn(SECRET_MARKER, repr(profile))

    def test_to_dict_writes_port_as_string(self):
        """to_dict stores the port as a string so version 0.9.5 can read it."""
        written = make_session("Alpha").to_dict()

        self.assertEqual(written["port"], "25575")
        self.assertIsInstance(written["port"], str)

    def test_missing_fields_use_defaults_silently(self):
        """Absent keys give defaults and log nothing."""
        with self.assertNoLogs(LOG_NAME, level=logging.WARNING):
            profile = SessionProfile.from_dict({})

        self.assertEqual(profile, SessionProfile())

    def test_host_and_session_name_are_stripped(self):
        """Surrounding spaces are removed from host and session name."""
        profile = SessionProfile.from_dict({"host": "  10.0.0.9 ", "session_name": " Alpha "})

        self.assertEqual(profile.host, "10.0.0.9")
        self.assertEqual(profile.session_name, "Alpha")

    def test_invalid_host_and_session_name_fall_back_with_warning(self):
        """Non-string or blank host and session name use defaults and name the field."""
        cases = (
            ("host", {"host": 5}),
            ("host", {"host": "   "}),
            ("session_name", {"session_name": None}),
            ("session_name", {"session_name": ["Alpha"]}),
        )
        for field_name, data in cases:
            with self.subTest(data=data):
                with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
                    profile = SessionProfile.from_dict(data)

                self.assertIn(field_name, "\n".join(captured.output))
                self.assertEqual(getattr(profile, field_name), getattr(SessionProfile(), field_name))

    def test_username_migrates_to_session_name(self):
        """The old username key fills session_name when session_name is absent."""
        profile = SessionProfile.from_dict({"username": "Steve"})

        self.assertEqual(profile.session_name, "Steve")

    def test_password_must_be_string_and_is_not_logged(self):
        """A non-string password becomes empty, and its value never reaches the log."""
        with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
            profile = SessionProfile.from_dict({"password": [SECRET_MARKER]})

        self.assertEqual(profile.password, "")
        output = "\n".join(captured.output)
        self.assertIn("password", output)
        self.assertNotIn(SECRET_MARKER, output)

    def test_missing_save_password_is_true_when_password_stored(self):
        """A 0.9.5 profile with a stored password keeps saving it."""
        profile = SessionProfile.from_dict({"host": "10.0.0.4", "password": TEST_PASSWORD})

        self.assertTrue(profile.save_password)
        self.assertEqual(profile.password, TEST_PASSWORD)

    def test_missing_save_password_is_false_without_password(self):
        """A profile with no stored password defaults to not saving one."""
        profile = SessionProfile.from_dict({"host": "10.0.0.4"})

        self.assertFalse(profile.save_password)

    def test_new_profile_does_not_save_password_by_default(self):
        """A profile made in code does not save its password unless asked to."""
        self.assertFalse(SessionProfile().save_password)

    def test_invalid_save_password_uses_default_without_logging_value(self):
        """A non-bool save_password falls back to False and the warning names only the field."""
        with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
            profile = SessionProfile.from_dict({"password": SECRET_MARKER, "save_password": "yes"})

        output = "\n".join(captured.output)
        self.assertFalse(profile.save_password)
        self.assertIn("save_password", output)
        self.assertNotIn(SECRET_MARKER, output)

    def test_to_dict_writes_empty_password_when_not_saving(self):
        """With saving off, to_dict writes an empty password but keeps it in memory."""
        profile = SessionProfile(password=SECRET_MARKER, save_password=False)

        written = profile.to_dict()

        self.assertEqual(written["password"], "")
        self.assertFalse(written["save_password"])
        self.assertEqual(profile.password, SECRET_MARKER)

    def test_with_password_returns_copy_with_new_password(self):
        """with_password changes only the password and leaves the original unchanged."""
        original = make_session("Alpha")

        changed = original.with_password(SECRET_MARKER)

        self.assertEqual(changed.password, SECRET_MARKER)
        self.assertEqual(changed.session_name, original.session_name)
        self.assertEqual(changed.save_password, original.save_password)
        self.assertEqual(original.password, TEST_PASSWORD)

    def test_password_whitespace_is_kept(self):
        """A password with surrounding spaces is loaded exactly as stored."""
        profile = SessionProfile.from_dict({"password": PADDED_PASSWORD})

        self.assertEqual(profile.password, PADDED_PASSWORD)


class ParsePortTests(unittest.TestCase):
    """Rules for turning a port setting into an int."""

    def test_accepts_int_and_numeric_strings_in_range(self):
        """Ints and ASCII digit strings from 1 to 65535 are accepted."""
        cases = {1: 1, 65535: 65535, "25575": 25575, " 25576 ": 25576, "\t25577": 25577}
        for raw_value, expected_port in cases.items():
            with self.subTest(raw_value=raw_value):
                self.assertEqual(parse_port(raw_value), expected_port)

    def test_rejects_invalid_values(self):
        """Booleans, floats, non-ASCII digits, out-of-range and non-numeric values raise ValueError."""
        for raw_value in (0, 65536, -5, None, [], *INVALID_PORT_VALUES):
            with self.subTest(raw_value=raw_value):
                with self.assertRaises(ValueError):
                    parse_port(raw_value)

    def test_rejects_non_ascii_digits(self):
        """Arabic-Indic digits are rejected even though str.isdigit() accepts them."""
        with self.assertRaises(ValueError):
            parse_port("\u0662\u0665\u0665\u0667\u0665")


class LoadSessionsTests(SettingsTestCase):
    """Reading the settings file, including legacy and damaged content."""

    def test_missing_file_loads_one_default_session(self):
        """With no settings file, one default session is active."""
        self.assertFalse(self.settings_path.exists())

        sessions, active_index = load_sessions()

        self.assertEqual(sessions, [SessionProfile()])
        self.assertEqual(active_index, 0)

    def test_legacy_single_profile_loads_username_as_session_name(self):
        """The old single-profile format loads, using username as the session name."""
        self._write_settings_file(
            {"username": "Steve", "host": "10.0.0.5", "port": "25576", "password": TEST_PASSWORD}
        )

        sessions, active_index = load_sessions()

        self.assertEqual(
            sessions,
            [
                SessionProfile(
                    session_name="Steve",
                    host="10.0.0.5",
                    port=25576,
                    password=TEST_PASSWORD,
                    save_password=True,
                )
            ],
        )
        self.assertEqual(active_index, 0)

    def test_version_095_style_file_loads(self):
        """A 0.9.5-style file with string ports loads every profile and its active index."""
        self._write_settings_file(
            {
                "sessions": [make_raw_session("Alpha"), make_raw_session("Beta", host="10.0.0.2")],
                "active_session": 1,
            }
        )

        sessions, active_index = load_sessions()

        self.assertEqual(sessions, [make_session("Alpha"), make_session("Beta", host="10.0.0.2")])
        self.assertEqual(active_index, 1)

    def test_numeric_and_string_ports_load(self):
        """A numeric port and a numeric string port both load as ints."""
        self._write_settings_file(
            {
                "sessions": [
                    {"host": "10.0.0.1", "port": 25576, "session_name": "Numeric", "password": ""},
                    {"host": "10.0.0.2", "port": "25577", "session_name": "String", "password": ""},
                ],
                "active_session": 0,
            }
        )

        sessions, _ = load_sessions()

        self.assertEqual([profile.port for profile in sessions], [25576, 25577])

    def test_invalid_ports_fall_back_to_default_with_warning(self):
        """Ports that parse_port rejects use the default and log a warning naming the field."""
        for raw_port in INVALID_PORT_VALUES:
            with self.subTest(raw_port=raw_port):
                self._write_settings_file({"host": "10.0.0.1", "port": raw_port, "session_name": "X"})

                with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
                    sessions, _ = load_sessions()

                self.assertEqual(sessions[0].port, DEFAULT_PORT)
                self.assertIn("port", "\n".join(captured.output))

    def test_load_keeps_only_max_sessions(self):
        """A file with more than MAX_SESSIONS sessions loads only the first MAX_SESSIONS."""
        raw_sessions = [make_raw_session(f"Session {number}") for number in range(MAX_SESSIONS + 2)]
        self._write_settings_file({"sessions": raw_sessions, "active_session": 0})

        loaded_sessions, _ = load_sessions()

        self.assertEqual(len(loaded_sessions), MAX_SESSIONS)
        self.assertEqual(loaded_sessions[-1].session_name, f"Session {MAX_SESSIONS - 1}")

    def test_out_of_range_active_session_is_clamped(self):
        """An active index outside the session list is clamped into range."""
        raw_sessions = [make_raw_session("Alpha"), make_raw_session("Beta")]
        for raw_index, expected_index in ((9, 1), (-3, 0)):
            with self.subTest(raw_index=raw_index):
                self._write_settings_file({"sessions": raw_sessions, "active_session": raw_index})

                _, active_index = load_sessions()

                self.assertEqual(active_index, expected_index)

    def test_active_session_must_be_int_and_not_bool(self):
        """A bool, string or float active index falls back to 0 with a warning."""
        raw_sessions = [make_raw_session("Alpha"), make_raw_session("Beta")]
        for raw_index in (True, "1", 1.0):
            with self.subTest(raw_index=raw_index):
                self._write_settings_file({"sessions": raw_sessions, "active_session": raw_index})

                with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
                    _, active_index = load_sessions()

                self.assertEqual(active_index, 0)
                self.assertIn("active_session", "\n".join(captured.output))

    def test_valid_active_session_int_is_kept(self):
        """A plain int active index loads without a warning."""
        self._write_settings_file({"sessions": [make_raw_session("A"), make_raw_session("B")], "active_session": 1})

        with self.assertNoLogs(LOG_NAME, level=logging.WARNING):
            _, active_index = load_sessions()

        self.assertEqual(active_index, 1)

    def test_damaged_json_is_renamed_to_corrupt(self):
        """Invalid JSON is kept as a .corrupt backup and defaults are returned."""
        damaged_content = b'{"sessions": [ broken'
        self._write_raw_text(damaged_content)

        with self.assertLogs(LOG_NAME, level=logging.WARNING):
            sessions, active_index = load_sessions()

        self.assertEqual(sessions, [SessionProfile()])
        self.assertEqual(active_index, 0)
        self.assertFalse(self.settings_path.exists())
        self.assertEqual((self.temp_folder / CORRUPT_FILE_NAME).read_bytes(), damaged_content)

    def test_number_too_long_to_parse_is_treated_as_damaged(self):
        """A number beyond Python's digit limit does not crash loading."""
        self.settings_path.write_text('{"port": ' + "9" * 5000 + "}", encoding="utf-8")

        with self.assertLogs("gooby_rcon", level="WARNING"):
            sessions, active_index = load_sessions()

        self.assertEqual((sessions, active_index), ([SessionProfile()], 0))
        self.assertFalse(self.settings_path.exists())

    def test_non_object_json_is_renamed_to_corrupt(self):
        """A JSON value that is not an object is treated as damaged."""
        self._write_settings_file([1, 2, 3])

        with self.assertLogs(LOG_NAME, level=logging.WARNING):
            sessions, _ = load_sessions()

        self.assertEqual(sessions, [SessionProfile()])
        self.assertTrue((self.temp_folder / CORRUPT_FILE_NAME).exists())
        self.assertFalse(self.settings_path.exists())

    def test_invalid_utf8_is_renamed_to_corrupt(self):
        """Bytes that are not valid UTF-8 are treated as damaged."""
        self._write_raw_text(b"\xff\xfe{}")

        with self.assertLogs(LOG_NAME, level=logging.WARNING):
            sessions, _ = load_sessions()

        self.assertEqual(sessions, [SessionProfile()])
        self.assertTrue((self.temp_folder / CORRUPT_FILE_NAME).exists())

    def test_newer_corrupt_backup_replaces_older_backup(self):
        """A second damaged file replaces the earlier .corrupt backup."""
        (self.temp_folder / CORRUPT_FILE_NAME).write_text("older damaged content", encoding="utf-8")
        self._write_raw_text(b"newer damaged content")

        with self.assertLogs(LOG_NAME, level=logging.WARNING):
            load_sessions()

        backup_bytes = (self.temp_folder / CORRUPT_FILE_NAME).read_bytes()
        self.assertEqual(backup_bytes, b"newer damaged content")

    def test_read_error_keeps_file_and_does_not_rename(self):
        """An OSError while reading logs a warning and leaves the file alone."""
        self._write_settings_file({"sessions": [make_raw_session("Alpha")], "active_session": 0})

        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertLogs(LOG_NAME, level=logging.WARNING):
                sessions, _ = load_sessions()

        self.assertEqual(sessions, [SessionProfile()])
        self.assertTrue(self.settings_path.exists())
        self.assertFalse((self.temp_folder / CORRUPT_FILE_NAME).exists())

    def test_failed_rename_is_logged_and_defaults_are_returned(self):
        """If the .corrupt rename fails, the failure is logged and defaults still load."""
        self._write_raw_text(b"not json at all")

        with mock.patch.object(settings.os, "replace", side_effect=OSError("rename denied")):
            with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
                sessions, active_index = load_sessions()

        self.assertEqual(sessions, [SessionProfile()])
        self.assertEqual(active_index, 0)
        self.assertTrue(self.settings_path.exists())
        self.assertIn("could not be renamed", "\n".join(captured.output))

    def test_warnings_never_contain_password_values(self):
        """Damaged profile values are logged by field name only."""
        self._write_settings_file({"sessions": [{"host": 5, "port": True, "password": [SECRET_MARKER]}]})

        with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
            load_sessions()

        output = "\n".join(captured.output)
        self.assertNotIn(SECRET_MARKER, output)
        self.assertIn("password", output)


class SaveSessionsTests(SettingsTestCase):
    """Writing the settings file safely."""

    def test_save_then_load_round_trips(self):
        """Saved sessions and the active index load back unchanged."""
        sessions = [make_session("Alpha"), make_session("Beta", host="10.0.0.2")]
        save_sessions(sessions, 1)

        loaded_sessions, active_index = load_sessions()

        self.assertEqual(loaded_sessions, sessions)
        self.assertEqual(active_index, 1)

    def test_saved_file_keeps_version_095_layout_with_string_port(self):
        """The file keeps its sessions layout, and every port is written as a string."""
        save_sessions([make_session("Alpha")], 0)

        written = json.loads(self.settings_path.read_text(encoding="utf-8"))

        self.assertEqual(
            written,
            {
                "sessions": [
                    {
                        "host": "127.0.0.1",
                        "port": "25575",
                        "session_name": "Alpha",
                        "password": TEST_PASSWORD,
                        "save_password": True,
                    }
                ],
                "active_session": 0,
            },
        )

    def test_save_keeps_only_max_sessions(self):
        """Saving more than MAX_SESSIONS sessions keeps the first MAX_SESSIONS."""
        sessions = [make_session(f"Session {number}") for number in range(MAX_SESSIONS + 2)]
        save_sessions(sessions, 0)

        written = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(len(written["sessions"]), MAX_SESSIONS)
        self.assertEqual(written["sessions"][0]["session_name"], "Session 0")

    def test_password_is_not_on_disk_when_saving_is_off(self):
        """With saving off, the password is missing from the file but kept in memory."""
        profile = SessionProfile(host="10.0.0.6", password=SECRET_MARKER, save_password=False)

        save_sessions([profile], 0)
        file_text = self.settings_path.read_text(encoding="utf-8")
        loaded_sessions, _ = load_sessions()

        self.assertNotIn(SECRET_MARKER, file_text)
        self.assertEqual(loaded_sessions[0].password, "")
        self.assertEqual(profile.password, SECRET_MARKER)

    def test_password_round_trips_when_saving_is_on(self):
        """With saving on, the password and the saving flag load back unchanged."""
        profile = SessionProfile(host="10.0.0.7", password=SECRET_MARKER, save_password=True)

        save_sessions([profile], 0)
        loaded_sessions, _ = load_sessions()

        self.assertEqual(loaded_sessions, [profile])
        self.assertTrue(loaded_sessions[0].save_password)

    def test_turning_saving_off_removes_stored_password_at_next_save(self):
        """A password saved earlier is removed from the file once saving is turned off."""
        save_sessions([make_session("Alpha")], 0)
        turned_off = SessionProfile(
            session_name="Alpha",
            host="127.0.0.1",
            port=25575,
            password=TEST_PASSWORD,
            save_password=False,
        )

        save_sessions([turned_off], 0)
        file_text = self.settings_path.read_text(encoding="utf-8")

        self.assertNotIn(TEST_PASSWORD, file_text)
        loaded_sessions, _ = load_sessions()
        self.assertFalse(loaded_sessions[0].save_password)

    def test_password_whitespace_round_trips(self):
        """A password with surrounding spaces is stored and loaded unchanged."""
        save_sessions([SessionProfile(password=PADDED_PASSWORD, save_password=True)], 0)

        loaded_sessions, _ = load_sessions()

        self.assertEqual(loaded_sessions[0].password, PADDED_PASSWORD)

    def test_failed_replace_keeps_original_and_raises_settings_error(self):
        """If os.replace fails, the original file is unchanged and no temporary file remains."""
        save_sessions([make_session("Original")], 0)
        original_content = self.settings_path.read_bytes()

        with mock.patch.object(settings.os, "replace", side_effect=OSError("replace denied")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR):
                with self.assertRaises(SettingsError) as raised:
                    save_sessions([make_session("Changed")], 0)

        self.assertEqual(self.settings_path.read_bytes(), original_content)
        self.assertEqual(sorted(path.name for path in self.temp_folder.iterdir()), [self.settings_path.name])
        self.assertNotIn(TEST_PASSWORD, str(raised.exception))

    def test_failed_write_removes_temporary_file(self):
        """If syncing the new file fails, SettingsError is raised and no temporary file remains."""
        with mock.patch.object(settings.os, "fsync", side_effect=OSError("disk full")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR):
                with self.assertRaises(SettingsError):
                    save_sessions([make_session("Alpha")], 0)

        self.assertEqual(list(self.temp_folder.iterdir()), [])

    def test_failed_temporary_file_removal_is_logged(self):
        """If both the replace and the cleanup fail, SettingsError is still raised and the cleanup failure is logged."""
        with mock.patch.object(settings.os, "replace", side_effect=OSError("replace denied")):
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("unlink denied")):
                with self.assertLogs(LOG_NAME, level=logging.WARNING):
                    with self.assertRaises(SettingsError):
                        save_sessions([make_session("Alpha")], 0)

    def test_save_error_message_contains_no_profile_values(self):
        """The SettingsError text names the path only, never profile values."""
        with mock.patch.object(settings.os, "replace", side_effect=OSError("replace denied")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR) as captured:
                with self.assertRaises(SettingsError) as raised:
                    save_sessions([SessionProfile(password=SECRET_MARKER, host="10.9.8.7")], 0)

        combined_text = str(raised.exception) + "\n".join(captured.output)
        self.assertNotIn(SECRET_MARKER, combined_text)
        self.assertNotIn("10.9.8.7", combined_text)

    @unittest.skipIf(os.name == "nt", "POSIX file modes are not meaningful on Windows")
    def test_saved_file_is_owner_only_on_posix(self):
        """The saved settings file is readable and writable only by its owner."""
        save_sessions([make_session("Alpha")], 0)

        self.assertEqual(self.settings_path.stat().st_mode & 0o777, 0o600)


class MigrationTests(unittest.TestCase):
    """Moving the 0.9.5 settings file into the per-user folder."""

    def setUp(self):
        """Point both settings paths into a temporary folder, with the config folder not yet created."""
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_folder = Path(temp_dir.name)
        self.app_folder = self.temp_folder / "app"
        self.app_folder.mkdir()
        self.config_folder = self.temp_folder / "config"
        self.legacy_path = self.app_folder / "gooby_rcon_settings.json"
        self.settings_path = self.config_folder / "gooby_rcon_settings.json"
        for name, target in (("SETTINGS_FILE", self.settings_path), ("LEGACY_SETTINGS_FILE", self.legacy_path)):
            patcher = mock.patch.object(settings, name, target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_legacy(self, content: bytes) -> None:
        """Write the old settings file beside the app.

        Args:
            content: Bytes to store, which need not be valid JSON.
        """
        self.legacy_path.write_bytes(content)

    def _legacy_profile_bytes(self) -> bytes:
        """Return a 0.9.5-style settings file that holds a password.

        Returns:
            The encoded JSON content.
        """
        content = {
            "sessions": [make_raw_session("Alpha", host="10.0.0.3")],
            "active_session": 0,
        }
        return json.dumps(content).encode("utf-8")

    def test_old_file_only_is_moved_with_identical_content(self):
        """With only the old file present, its content is moved and the old file removed."""
        legacy_bytes = self._legacy_profile_bytes()
        self._write_legacy(legacy_bytes)

        moved = migrate_legacy_settings()

        self.assertTrue(moved)
        self.assertEqual(self.settings_path.read_bytes(), legacy_bytes)
        self.assertFalse(self.legacy_path.exists())

    def test_legacy_password_stays_saved_after_the_move(self):
        """A password from the old file is still stored, with saving on, after the move."""
        self._write_legacy(self._legacy_profile_bytes())

        migrate_legacy_settings()
        sessions, _ = load_sessions()

        self.assertTrue(sessions[0].save_password)
        self.assertEqual(sessions[0].password, TEST_PASSWORD)
        self.assertIn(TEST_PASSWORD, self.settings_path.read_text(encoding="utf-8"))

    def test_profiles_survive_the_move(self):
        """Profiles from the old file load from the new location after the move."""
        self._write_legacy(self._legacy_profile_bytes())

        migrate_legacy_settings()
        sessions, active_index = load_sessions()

        self.assertEqual(sessions, [make_session("Alpha", host="10.0.0.3")])
        self.assertEqual(active_index, 0)

    @unittest.skipIf(os.name == "nt", "POSIX folder modes are not meaningful on Windows")
    def test_move_creates_config_folder_owner_only(self):
        """The move creates the per-user folder with owner-only permissions."""
        self._write_legacy(self._legacy_profile_bytes())

        migrate_legacy_settings()

        self.assertEqual(self.config_folder.stat().st_mode & 0o777, 0o700)

    def test_new_file_only_returns_false_and_changes_nothing(self):
        """With only the new file present, nothing is moved."""
        self.config_folder.mkdir()
        self.settings_path.write_bytes(b"new content")

        moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertEqual(self.settings_path.read_bytes(), b"new content")

    def test_neither_file_returns_false(self):
        """With no settings files, nothing happens and no folder is created."""
        self.assertFalse(migrate_legacy_settings())
        self.assertFalse(self.config_folder.exists())

    def test_both_files_are_left_and_warning_names_old_path(self):
        """If both files exist, both are kept and the warning names the old file's path."""
        self._write_legacy(b"old content")
        self.config_folder.mkdir()
        self.settings_path.write_bytes(b"new content")

        with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
            moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertEqual(self.legacy_path.read_bytes(), b"old content")
        self.assertEqual(self.settings_path.read_bytes(), b"new content")
        self.assertIn(str(self.legacy_path), "\n".join(captured.output))

    def test_same_file_does_nothing(self):
        """If the old and new paths are the same file, nothing is moved or removed."""
        self.config_folder.mkdir()
        self.settings_path.write_bytes(b"same file")

        with mock.patch.object(settings, "LEGACY_SETTINGS_FILE", self.settings_path):
            moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertEqual(self.settings_path.read_bytes(), b"same file")

    def test_damaged_old_file_is_moved_unparsed_and_then_quarantined(self):
        """A damaged old file is moved as-is, and load_sessions then renames it to .corrupt."""
        damaged_bytes = b'{"sessions": [ broken'
        self._write_legacy(damaged_bytes)

        moved = migrate_legacy_settings()
        with self.assertLogs(LOG_NAME, level=logging.WARNING):
            sessions, _ = load_sessions()

        self.assertTrue(moved)
        self.assertEqual(sessions, [SessionProfile()])
        self.assertEqual((self.config_folder / "gooby_rcon_settings.json.corrupt").read_bytes(), damaged_bytes)

    def test_read_failure_leaves_old_file_and_returns_false(self):
        """If the old file cannot be read, it is left alone and no new file is written."""
        self._write_legacy(self._legacy_profile_bytes())

        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertLogs(LOG_NAME, level=logging.WARNING):
                moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertTrue(self.legacy_path.exists())
        self.assertFalse(self.settings_path.exists())

    def test_non_utf8_old_file_is_left_in_place(self):
        """An old file that is not UTF-8 cannot be read as text, so it is left in place."""
        self._write_legacy(b"\xff\xfe")

        with self.assertLogs(LOG_NAME, level=logging.WARNING):
            moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertTrue(self.legacy_path.exists())

    def test_write_failure_leaves_old_file_and_no_temporary_file(self):
        """If the new file cannot be written, the old file stays and no temporary file remains."""
        self._write_legacy(self._legacy_profile_bytes())

        with mock.patch.object(settings.os, "fsync", side_effect=OSError("disk full")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR):
                moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertTrue(self.legacy_path.exists())
        self.assertEqual(list(self.config_folder.iterdir()), [])

    def test_replace_failure_leaves_old_file(self):
        """If os.replace fails, the old file stays and no new file appears."""
        self._write_legacy(self._legacy_profile_bytes())

        with mock.patch.object(settings.os, "replace", side_effect=OSError("replace denied")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR):
                moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertTrue(self.legacy_path.exists())
        self.assertFalse(self.settings_path.exists())

    def test_folder_creation_failure_leaves_old_file(self):
        """If the per-user folder cannot be created, the move fails and the old file stays."""
        self._write_legacy(self._legacy_profile_bytes())

        with mock.patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR):
                moved = migrate_legacy_settings()

        self.assertFalse(moved)
        self.assertTrue(self.legacy_path.exists())

    def test_unlink_failure_returns_true_with_warning(self):
        """If only the old file cannot be removed, the move still counts and a warning is logged."""
        legacy_bytes = self._legacy_profile_bytes()
        self._write_legacy(legacy_bytes)

        with mock.patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
                moved = migrate_legacy_settings()

        self.assertTrue(moved)
        self.assertEqual(self.settings_path.read_bytes(), legacy_bytes)
        output = "\n".join(captured.output)
        self.assertIn("may contain passwords", output)
        self.assertIn(str(self.legacy_path), output)

    def test_migration_logs_never_contain_password(self):
        """Read, write and delete failures log paths and error text, never the password."""
        self._write_legacy(json.dumps({"password": SECRET_MARKER}).encode("utf-8"))

        with mock.patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            with self.assertLogs(LOG_NAME, level=logging.WARNING) as captured:
                migrate_legacy_settings()

        self.assertNotIn(SECRET_MARKER, "\n".join(captured.output))

    def test_save_creates_missing_config_folder(self):
        """save_sessions creates the per-user folder when it does not exist."""
        save_sessions([make_session("Alpha")], 0)

        self.assertTrue(self.settings_path.exists())

    def test_save_reports_folder_creation_failure_as_settings_error(self):
        """A folder that cannot be created becomes a SettingsError, not a bare OSError."""
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
            with self.assertLogs(LOG_NAME, level=logging.ERROR):
                with self.assertRaises(SettingsError):
                    save_sessions([make_session("Alpha")], 0)


if __name__ == "__main__":
    unittest.main()
