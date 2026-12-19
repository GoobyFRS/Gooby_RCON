#!/usr/bin/env python3
"""Terminal RCON client for servers without a desktop. Never imports Tkinter.

Server replies go to stdout. Prompts, status lines and errors go to stderr,
except the "> " command prompt, which input() shows.
"""

import argparse
import getpass
import importlib
import io
import logging
import os
import re
import sys
import warnings
from collections.abc import Sequence
from contextlib import suppress

from rcon import RCONAuthError, RCONClient, RCONConnectionError, RCONError
from settings import DEFAULT_PORT, parse_port

PASSWORD_VARIABLE = "GOOBY_RCON_PASSWORD"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 300.0
PROMPT = "> "

EXIT_OK = 0
EXIT_COMMAND_FAILED = 1
EXIT_USAGE = 2
EXIT_CONNECTION = 3
EXIT_AUTH = 4
EXIT_INTERRUPTED = 130

EXIT_CODE_HELP = f"""\
The password is read from {PASSWORD_VARIABLE}, or asked for if that is not set.

exit codes:
  {EXIT_OK}    every command was answered
  {EXIT_COMMAND_FAILED}    a command could not be read or sent
  {EXIT_USAGE}    invalid options or no usable password
  {EXIT_CONNECTION}    could not connect, or the connection was lost
  {EXIT_AUTH}    the server rejected the password
  {EXIT_INTERRUPTED}  stopped with Ctrl+C
"""

# Every C0 and C1 control character except tab and newline.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class PasswordError(Exception):
    """No usable password was given."""


def _host_argument(value: str) -> str:
    """Return the host without surrounding spaces.

    Args:
        value: Text given for --host.

    Returns:
        The host name or address.

    Raises:
        argparse.ArgumentTypeError: If the host is blank.
    """
    host = value.strip()
    if not host:
        raise argparse.ArgumentTypeError("host cannot be empty")
    return host


def _port_argument(value: str) -> int:
    """Convert the --port text to a port number.

    Args:
        value: Text given for --port.

    Returns:
        The port number.

    Raises:
        argparse.ArgumentTypeError: If the port is not valid.
    """
    try:
        return parse_port(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _timeout_argument(value: str) -> float:
    """Convert the --timeout text to seconds.

    Args:
        value: Text given for --timeout.

    Returns:
        The timeout in seconds.

    Raises:
        argparse.ArgumentTypeError: If it is not a number above 0 and at most
            MAX_TIMEOUT_SECONDS.
    """
    message = f"timeout must be a number above 0 and at most {MAX_TIMEOUT_SECONDS:g}"
    try:
        timeout = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if not 0 < timeout <= MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(message)
    return timeout


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command line. There is deliberately no password option.

    Args:
        arguments: Options to parse. None reads them from sys.argv.

    Returns:
        A namespace with host, port and timeout.

    Raises:
        SystemExit: With EXIT_USAGE for invalid options, or 0 after --help.
    """
    parser = argparse.ArgumentParser(
        description="Send RCON commands to a Minecraft or Source server from a terminal.",
        epilog=EXIT_CODE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--host", required=True, type=_host_argument, help="server host name or address")
    parser.add_argument(
        "--port", type=_port_argument, default=DEFAULT_PORT, help="RCON port (default: %(default)s)"
    )
    parser.add_argument(
        "--timeout",
        type=_timeout_argument,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="seconds to wait for the server (default: %(default)g)",
    )
    return parser.parse_args(arguments)


def read_password() -> str:
    """Return the password from the environment, or ask for it without echo.

    If the terminal cannot hide the password, nothing is read. This also keeps
    the first line of piped commands from being used as the password.

    Returns:
        The password.

    Raises:
        PasswordError: If no password is given, it cannot be asked for safely,
            or it is not valid text.
    """
    password = os.environ.get(PASSWORD_VARIABLE, "")
    if not password:
        password = _prompt_for_password()
    if not password:
        raise PasswordError("No password entered.")
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        # The original error holds the password, so it is not chained.
        raise PasswordError("The password is not valid UTF-8 text.") from None
    return password


def _prompt_for_password() -> str:
    """Ask for the password on the terminal without showing it.

    Returns:
        The entered text, which may be empty.

    Raises:
        PasswordError: If there is no terminal that can hide the password, or
            input ended.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass("RCON password: ")
    except getpass.GetPassWarning as exc:
        raise PasswordError(f"No terminal to ask for the password. Set {PASSWORD_VARIABLE}.") from exc
    except EOFError as exc:
        raise PasswordError("No password entered.") from exc


def _print_status(text: str) -> None:
    """Print a status or error line to stderr.

    Args:
        text: The line to print. Control characters are removed.
    """
    print(_printable(text), file=sys.stderr, flush=True)


def _printable(text: str) -> str:
    """Remove control characters so server text cannot control the terminal.

    Args:
        text: Text that may come from the server.

    Returns:
        The text with only tabs and newlines kept as control characters.
    """
    return CONTROL_CHARACTERS.sub("", text)


def run_commands(client: RCONClient, interactive: bool) -> int:
    """Send each input line as a command until input ends.

    Blank lines are skipped. A command that cannot be sent is reported and the
    loop continues. A lost connection ends the loop.

    Args:
        client: A connected client.
        interactive: True to show a prompt before each command.

    Returns:
        EXIT_OK, EXIT_COMMAND_FAILED if any command could not be read or sent,
        or EXIT_CONNECTION if the connection was lost.
    """
    prompt = PROMPT if interactive else ""
    exit_code = EXIT_OK
    while True:  # Ends at end of input, on a lost connection or on Ctrl+C.
        try:
            command = input(prompt).strip()
        except EOFError:
            return exit_code
        except UnicodeDecodeError:
            _print_status("ERROR: Input is not valid text. Stopped reading commands.")
            return EXIT_COMMAND_FAILED
        if not command:
            continue
        try:
            response = client.command(command)
        except RCONConnectionError as exc:
            _print_status(f"ERROR: Lost connection: {exc}")
            return EXIT_CONNECTION
        except UnicodeEncodeError:
            _print_status("ERROR: Command is not valid text and was not sent.")
            exit_code = EXIT_COMMAND_FAILED
        except RCONError as exc:
            _print_status(f"ERROR: {exc}")
            exit_code = EXIT_COMMAND_FAILED
        else:
            print(_printable(response), flush=True)


def run_session(client: RCONClient) -> int:
    """Connect, run commands from stdin and always close the client.

    Args:
        client: A client that is not connected yet.

    Returns:
        The process exit code.
    """
    interactive = sys.stdin.isatty()
    try:
        client.connect()
        if interactive:
            _print_status(f"Connected to {client.host}:{client.port}. Press Ctrl+C or Ctrl+D to leave.")
        return run_commands(client, interactive)
    except RCONAuthError as exc:
        _print_status(f"ERROR: {exc}")
        return EXIT_AUTH
    except RCONConnectionError as exc:
        _print_status(f"ERROR: {exc}")
        return EXIT_CONNECTION
    except UnicodeError:
        # Raised by the host name lookup, for example for "a..b".
        _print_status(f"ERROR: Invalid host name: {client.host}")
        return EXIT_CONNECTION
    finally:
        client.close()


def _prepare_terminal() -> None:
    """Set up logging, output encoding and line editing for a terminal run."""
    # Without a handler, Python would print the client's log errors to stderr a second time.
    logging.getLogger("gooby_rcon").addHandler(logging.NullHandler())
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")
    if sys.stdin.isatty():
        # Loading readline gives input() arrow keys and history. Windows does not have it.
        with suppress(ImportError):
            importlib.import_module("readline")


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the terminal client.

    Args:
        arguments: Command-line options. None reads them from sys.argv.

    Returns:
        The process exit code.
    """
    options = parse_arguments(arguments)
    _prepare_terminal()
    try:
        password = read_password()
        return run_session(RCONClient(options.host, options.port, password, options.timeout))
    except PasswordError as exc:
        _print_status(f"ERROR: {exc}")
        return EXIT_USAGE
    except KeyboardInterrupt:
        _print_status("\nInterrupted.")
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
