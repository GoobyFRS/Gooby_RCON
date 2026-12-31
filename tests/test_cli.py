"""Tests for the headless terminal client."""

import contextlib
import getpass
import io
import logging
import os
import socket
import subprocess
import sys
import unittest
import warnings
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import cli
from rcon import RCONClient
from tests.fake_server import FakeRconServer, Handler, encode_packet, read_packet

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_HOST = "127.0.0.1"
PASSWORD = "correct-horse"
PACKET_AUTH_RESPONSE = 2
PACKET_RESPONSE = 0
AUTH_FAIL_ID = -1
CLI_TIMEOUT_SECONDS = "1"
PROCESS_TIMEOUT_SECONDS = 30


def serve_commands(replies: list[bytes], received: list[str]) -> Handler:
    """Build a handler that accepts the login and answers commands in order.

    The connection closes after the last reply.

    Args:
        replies: One reply body per expected command.
        received: List that receives the login password, then each command.

    Returns:
        A handler for FakeRconServer.
    """
    def handler(connection: socket.socket) -> None:
        login_id, _, password = read_packet(connection)
        received.append(password.decode("utf-8"))
        connection.sendall(encode_packet(login_id, PACKET_AUTH_RESPONSE, b""))
        for reply in replies:
            command_id, _, command = read_packet(connection)
            received.append(command.decode("utf-8"))
            connection.sendall(encode_packet(command_id, PACKET_RESPONSE, reply))
            marker_id, _, _ = read_packet(connection)
            connection.sendall(encode_packet(marker_id, PACKET_RESPONSE, b"Unknown request 0"))

    return handler


def reject_login(connection: socket.socket) -> None:
    """Answer the login with the failure ID."""
    read_packet(connection)
    connection.sendall(encode_packet(AUTH_FAIL_ID, PACKET_AUTH_RESPONSE, b""))


class TerminalInput(io.StringIO):
    """Text input that reports itself as a terminal."""

    def isatty(self) -> bool:
        """Return True, as a real terminal does."""
        return True


class CliTestCase(unittest.TestCase):
    """Runs the CLI in process with captured streams."""

    def setUp(self) -> None:
        """Capture output and remove the log handler the CLI adds."""
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        logger = logging.getLogger("gooby_rcon")
        handlers = logger.handlers[:]
        self.addCleanup(lambda: setattr(logger, "handlers", handlers))

    def run_cli(
        self,
        arguments: list[str],
        stdin: io.TextIOBase | None = None,
        password: str = PASSWORD,
    ) -> int:
        """Run cli.main with the given input and password variable.

        Args:
            arguments: Command-line options.
            stdin: Replacement standard input. Empty when None.
            password: Value for GOOBY_RCON_PASSWORD.

        Returns:
            The exit code.
        """
        with (
            mock.patch.dict(os.environ, {cli.PASSWORD_VARIABLE: password}),
            mock.patch("sys.stdin", stdin or io.StringIO()),
            mock.patch("cli.importlib.import_module"),
            contextlib.redirect_stdout(self.stdout),
            contextlib.redirect_stderr(self.stderr),
        ):
            return cli.main(arguments)

    def run_against(self, handler: Handler, stdin: io.TextIOBase | None = None) -> int:
        """Run the CLI against a fake server.

        Args:
            handler: Serves the connection.
            stdin: Replacement standard input.

        Returns:
            The exit code.
        """
        with FakeRconServer(handler) as server:
            return self.run_cli(
                ["--host", SERVER_HOST, "--port", str(server.port), "--timeout", CLI_TIMEOUT_SECONDS],
                stdin,
            )


class ArgumentTests(CliTestCase):
    """Option parsing and validation."""

    def test_defaults(self) -> None:
        """Only the host is required."""
        options = cli.parse_arguments(["--host", " example.test "])
        self.assertEqual(options.host, "example.test")
        self.assertEqual(options.port, 25575)
        self.assertEqual(options.timeout, 10.0)

    def test_invalid_options_exit_with_usage_code(self) -> None:
        """Bad values, a missing host and a password option are all refused."""
        cases = [
            [],
            ["--host", " "],
            ["--host", SERVER_HOST, "--port", "0"],
            ["--host", SERVER_HOST, "--port", "65536"],
            ["--host", SERVER_HOST, "--port", "abc"],
            ["--host", SERVER_HOST, "--timeout", "0"],
            ["--host", SERVER_HOST, "--timeout", "-1"],
            ["--host", SERVER_HOST, "--timeout", "nan"],
            ["--host", SERVER_HOST, "--timeout", "inf"],
            ["--host", SERVER_HOST, "--timeout", "soon"],
            ["--host", SERVER_HOST, "--password", "secret"],
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as raised:
                self.run_cli(arguments)
            self.assertEqual(raised.exception.code, cli.EXIT_USAGE)


class PasswordTests(CliTestCase):
    """Where the password comes from."""

    def assert_prompt_refused(self, prompt: Callable[[str], str], message: str) -> None:
        """Check that a failed prompt exits with the usage code and never connects.

        Args:
            prompt: Replacement for getpass.getpass.
            message: Text expected on stderr.
        """
        with (
            mock.patch("cli.getpass.getpass", side_effect=prompt),
            mock.patch.object(RCONClient, "connect") as connect,
        ):
            self.assertEqual(self.run_cli(["--host", SERVER_HOST], password=""), cli.EXIT_USAGE)
        connect.assert_not_called()
        self.assertIn(message, self.stderr.getvalue())

    def test_environment_password_skips_the_prompt(self) -> None:
        """The variable is used without asking."""
        with (
            mock.patch.dict(os.environ, {cli.PASSWORD_VARIABLE: PASSWORD}),
            mock.patch("cli.getpass.getpass") as prompt,
        ):
            self.assertEqual(cli.read_password(), PASSWORD)
        prompt.assert_not_called()

    def test_prompts_when_variable_is_empty(self) -> None:
        """An empty variable counts as not set."""
        with (
            mock.patch.dict(os.environ, {cli.PASSWORD_VARIABLE: ""}),
            mock.patch("cli.getpass.getpass", return_value=PASSWORD),
        ):
            self.assertEqual(cli.read_password(), PASSWORD)

    def test_empty_password_is_refused(self) -> None:
        """Pressing Enter at the prompt does not connect."""
        self.assert_prompt_refused(lambda _: "", "No password entered.")

    def test_prompt_that_would_echo_is_refused(self) -> None:
        """Piped commands must never be read as the password."""
        def echoing_prompt(_: str) -> str:
            warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning)
            return "list"

        self.assert_prompt_refused(echoing_prompt, cli.PASSWORD_VARIABLE)

    def test_invalid_text_error_hides_the_password(self) -> None:
        """An unencodable password is refused without being shown."""
        with mock.patch("cli.getpass.getpass", return_value="hunter2\udcff"):
            self.assertEqual(self.run_cli(["--host", SERVER_HOST], password=""), cli.EXIT_USAGE)
        self.assertNotIn("hunter2", self.stderr.getvalue())


class SessionTests(CliTestCase):
    """Connecting and running commands."""

    def test_piped_commands_print_only_replies(self) -> None:
        """Commands run in order, blank lines are skipped and stdout holds only replies."""
        received: list[str] = []
        handler = serve_commands([b"2 players", b"Saved"], received)
        exit_code = self.run_against(handler, io.StringIO("list\n\n  save-all  \n"))
        self.assertEqual(exit_code, cli.EXIT_OK)
        self.assertEqual(received, [PASSWORD, "list", "save-all"])
        self.assertEqual(self.stdout.getvalue(), "2 players\nSaved\n")
        self.assertEqual(self.stderr.getvalue(), "")

    def test_interactive_session_shows_status_on_stderr(self) -> None:
        """A terminal gets a connected line and a prompt."""
        exit_code = self.run_against(serve_commands([b"2 players"], []), TerminalInput("list\n"))
        self.assertEqual(exit_code, cli.EXIT_OK)
        self.assertIn("Connected to", self.stderr.getvalue())
        self.assertEqual(self.stdout.getvalue(), "> 2 players\n> ")

    def test_control_characters_are_removed_from_replies(self) -> None:
        """Server text cannot send terminal escape sequences."""
        reply = "\x1b[2Jred\u009b1m \u00a7aok\tend\r\nnext".encode()
        self.run_against(serve_commands([reply], []), io.StringIO("list\n"))
        self.assertEqual(self.stdout.getvalue(), "[2Jred1m \u00a7aok\tend\nnext\n")

    def test_refused_commands_do_not_stop_the_session(self) -> None:
        """Oversized and unencodable commands are reported and later ones still run."""
        received: list[str] = []
        oversized = "z" * (RCONClient.MAX_COMMAND_BYTES + 1)
        exit_code = self.run_against(
            serve_commands([b"2 players"], received), io.StringIO(f"{oversized}\nsay \udcff\nlist\n")
        )
        self.assertEqual(exit_code, cli.EXIT_COMMAND_FAILED)
        self.assertEqual(received, [PASSWORD, "list"])
        self.assertIn("the limit is", self.stderr.getvalue())
        self.assertIn("not valid text", self.stderr.getvalue())

    def test_undecodable_input_stops_the_session(self) -> None:
        """Input bytes that are not text end the run with an error."""
        stdin = io.TextIOWrapper(io.BytesIO(b"\xff\n"), encoding="utf-8")
        self.assertEqual(self.run_against(serve_commands([], []), stdin), cli.EXIT_COMMAND_FAILED)

    def test_rejected_login(self) -> None:
        """A wrong password has its own exit code and is never shown."""
        self.assertEqual(self.run_against(reject_login), cli.EXIT_AUTH)
        self.assertIn("Authentication failed", self.stderr.getvalue())
        self.assertNotIn(PASSWORD, self.stderr.getvalue())

    def test_lost_connection_stops_the_session(self) -> None:
        """Commands after a lost connection are not sent."""
        received: list[str] = []
        exit_code = self.run_against(serve_commands([b"one"], received), io.StringIO("a\nb\nc\n"))
        self.assertEqual(exit_code, cli.EXIT_CONNECTION)
        self.assertEqual(received, [PASSWORD, "a"])
        self.assertEqual(self.stderr.getvalue().count("Lost connection"), 1)

    def test_refused_connection(self) -> None:
        """Nothing listening on the port gives the connection exit code."""
        with socket.create_server((SERVER_HOST, 0)) as listener:
            port = listener.getsockname()[1]
        self.assertEqual(self.run_cli(["--host", SERVER_HOST, "--port", str(port)]), cli.EXIT_CONNECTION)
        self.assertIn("Cannot connect", self.stderr.getvalue())

    def test_malformed_host_name(self) -> None:
        """A name that cannot be looked up is an error, not a traceback."""
        self.assertEqual(self.run_cli(["--host", "a..b"]), cli.EXIT_CONNECTION)
        self.assertIn("Invalid host name", self.stderr.getvalue())

    def test_interrupt_closes_the_client(self) -> None:
        """Ctrl+C at the prompt closes the connection."""
        with (
            mock.patch("builtins.input", side_effect=KeyboardInterrupt),
            mock.patch.object(RCONClient, "close", autospec=True, side_effect=RCONClient.close) as close,
        ):
            self.assertEqual(self.run_against(serve_commands([], [])), cli.EXIT_INTERRUPTED)
        close.assert_called_once()


class ProcessTests(unittest.TestCase):
    """Runs the real script in its own process."""

    def test_runs_without_tkinter_or_display(self) -> None:
        """The CLI works when Tkinter cannot be imported and logs nothing twice."""
        script = (
            "import sys; sys.modules['tkinter'] = None; import cli; "
            "sys.exit(cli.main(sys.argv[1:]))"
        )
        environment = {name: value for name, value in os.environ.items() if name != "DISPLAY"}
        environment[cli.PASSWORD_VARIABLE] = PASSWORD
        with FakeRconServer(reject_login, timeout=PROCESS_TIMEOUT_SECONDS) as server:
            result = subprocess.run(
                [sys.executable, "-c", script, "--host", SERVER_HOST, "--port", str(server.port)],
                cwd=REPO_ROOT,
                env=environment,
                input="list\n",
                capture_output=True,
                text=True,
                timeout=PROCESS_TIMEOUT_SECONDS,
                check=False,
            )
        self.assertEqual(result.returncode, cli.EXIT_AUTH)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "ERROR: Authentication failed. Check your RCON password.\n")


if __name__ == "__main__":
    unittest.main()
