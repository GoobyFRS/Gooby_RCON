"""Tests for per-user settings and log folder locations, using patched platforms and environments."""

import os
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import paths
from paths import APP_NAME, LOG_FILE_NAME, SETTINGS_FILE_NAME, user_config_dir, user_log_dir


class UserFolderTests(unittest.TestCase):
    """Folder results for each platform, with the home folder and environment patched."""

    def setUp(self):
        """Use a temporary home folder so no real user folder is touched."""
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.home = Path(temp_dir.name)

    def _resolve(self, platform: str, function: Callable[[], Path], **variables: str) -> Path:
        """Call a folder function with a fake platform and environment.

        Args:
            platform: Value to report as sys.platform.
            function: The folder function to call.
            **variables: Environment variables to set. Unset ones are removed.

        Returns:
            The folder the function returned.
        """
        environment = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        environment.update(variables)
        with mock.patch.object(paths.sys, "platform", platform):
            with mock.patch.dict(os.environ, environment, clear=False):
                for name in ("LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
                    if name not in variables:
                        os.environ.pop(name, None)
                return function()

    def test_windows_config_and_logs_use_localappdata(self):
        """On Windows, settings and logs live under LOCALAPPDATA."""
        local_app_data = str(self.home / "Local")

        config_dir = self._resolve("win32", user_config_dir, LOCALAPPDATA=local_app_data)
        log_dir = self._resolve("win32", user_log_dir, LOCALAPPDATA=local_app_data)

        self.assertEqual(config_dir, self.home / "Local" / APP_NAME)
        self.assertEqual(log_dir, self.home / "Local" / APP_NAME / "logs")

    def test_windows_without_localappdata_uses_home_appdata_local(self):
        """On Windows with LOCALAPPDATA unset, ~/AppData/Local is used."""
        config_dir = self._resolve("win32", user_config_dir)

        self.assertEqual(config_dir, self.home / "AppData" / "Local" / APP_NAME)

    def test_windows_relative_localappdata_is_ignored(self):
        """A LOCALAPPDATA value that is not absolute falls back to ~/AppData/Local."""
        config_dir = self._resolve("win32", user_config_dir, LOCALAPPDATA="relative/folder")

        self.assertEqual(config_dir, self.home / "AppData" / "Local" / APP_NAME)

    def test_macos_uses_application_support_and_logs(self):
        """On macOS, settings go in Application Support and logs in Library/Logs."""
        config_dir = self._resolve("darwin", user_config_dir)
        log_dir = self._resolve("darwin", user_log_dir)

        self.assertEqual(config_dir, self.home / "Library" / "Application Support" / APP_NAME)
        self.assertEqual(log_dir, self.home / "Library" / "Logs" / APP_NAME)

    def test_linux_defaults_to_dot_config_and_local_state(self):
        """On Linux with no XDG variables, config is ~/.config and logs are ~/.local/state."""
        config_dir = self._resolve("linux", user_config_dir)
        log_dir = self._resolve("linux", user_log_dir)

        self.assertEqual(config_dir, self.home / ".config" / APP_NAME)
        self.assertEqual(log_dir, self.home / ".local" / "state" / APP_NAME)

    def test_linux_uses_absolute_xdg_values(self):
        """Absolute XDG_CONFIG_HOME and XDG_STATE_HOME are used."""
        config_home = str(self.home / "config")
        state_home = str(self.home / "state")

        config_dir = self._resolve("linux", user_config_dir, XDG_CONFIG_HOME=config_home)
        log_dir = self._resolve("linux", user_log_dir, XDG_STATE_HOME=state_home)

        self.assertEqual(config_dir, self.home / "config" / APP_NAME)
        self.assertEqual(log_dir, self.home / "state" / APP_NAME)

    def test_linux_ignores_relative_xdg_values(self):
        """XDG values that are not absolute paths fall back to the defaults."""
        config_dir = self._resolve("linux", user_config_dir, XDG_CONFIG_HOME="relative")
        log_dir = self._resolve("linux", user_log_dir, XDG_STATE_HOME="relative")

        self.assertEqual(config_dir, self.home / ".config" / APP_NAME)
        self.assertEqual(log_dir, self.home / ".local" / "state" / APP_NAME)

    def test_folder_functions_create_nothing(self):
        """Resolving folders on every platform creates no files or folders."""
        for platform in ("win32", "darwin", "linux"):
            self._resolve(platform, user_config_dir)
            self._resolve(platform, user_log_dir)

        self.assertEqual(list(self.home.iterdir()), [])


class ModuleConstantTests(unittest.TestCase):
    """Module-level file locations derived from the folder functions."""

    def test_settings_and_log_files_use_their_names(self):
        """SETTINGS_FILE and LOG_FILE end with the expected file names."""
        self.assertEqual(paths.SETTINGS_FILE.name, SETTINGS_FILE_NAME)
        self.assertEqual(paths.LOG_FILE.name, LOG_FILE_NAME)

    def test_legacy_settings_stay_beside_the_app(self):
        """The 0.9.5 settings file is still looked for in the application folder."""
        self.assertEqual(paths.LEGACY_SETTINGS_FILE, paths.APP_ROOT / SETTINGS_FILE_NAME)

    def test_settings_are_not_beside_the_app(self):
        """The current settings file is not in the application folder."""
        self.assertNotEqual(paths.SETTINGS_FILE.parent, paths.APP_ROOT)


if __name__ == "__main__":
    unittest.main()
