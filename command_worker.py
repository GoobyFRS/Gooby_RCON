"""Run RCON commands for one connection on a single background thread."""

import logging
import queue
import threading
from collections.abc import Callable
from typing import Protocol

from rcon import RCONConnectionError

log = logging.getLogger("gooby_rcon")

MAX_PENDING_COMMANDS = 20
POLL_SECONDS = 0.5
RESULT_RESPONSE = "response"
RESULT_ERROR = "error"
RESULT_DISCONNECTED = "disconnected"
NO_RESPONSE_TEXT = "(no response)"

ResultCallback = Callable[[str, str], None]


class CommandClient(Protocol):
    """The part of an RCON client that a CommandWorker needs."""

    def command(self, cmd: str) -> str:
        """Send one command and return the server's reply text."""


class CommandWorker:
    """Run submitted commands one at a time, in the order they were submitted.

    One worker serves one connection. Results are passed to on_result from the
    worker thread, so the callback must not touch Tkinter directly. After a
    connection error the worker reports it and stops. Commands still queued
    at that point, or after stop(), are never run.
    """

    def __init__(self, client: CommandClient, on_result: ResultCallback) -> None:
        """Store the client and result callback. The thread is not started yet.

        Args:
            client: Object whose command method sends one command.
            on_result: Called with (kind, payload) for each finished command.
                kind is response, error or disconnected.
        """
        self._client = client
        self._on_result = on_result
        self._pending: queue.Queue[str] = queue.Queue(maxsize=MAX_PENDING_COMMANDS)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the single daemon thread that runs commands."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(self, command: str) -> bool:
        """Queue a command without blocking.

        Args:
            command: The command text to run.

        Returns:
            True if the command was queued. False if the queue is full or the
            worker has been stopped.
        """
        if self._stop_event.is_set():
            return False
        try:
            self._pending.put_nowait(command)
        except queue.Full:
            return False
        return True

    def stop(self) -> None:
        """Stop the worker without waiting. Queued commands will not run."""
        self._stop_event.set()

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the worker thread to finish. Intended for tests and shutdown checks.

        Args:
            timeout: Maximum seconds to wait, or None to wait indefinitely.

        Returns:
            True if the thread has finished or was never started.
        """
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        """Run queued commands until stopped or the connection is lost."""
        while not self._stop_event.is_set():
            command = self._next_command()
            if command is None:
                continue
            if self._stop_event.is_set():
                return
            if not self._execute(command):
                self._stop_event.set()
                return

    def _next_command(self) -> str | None:
        """Wait briefly for the next queued command.

        Returns:
            The next command, or None if none arrived within POLL_SECONDS.
        """
        try:
            return self._pending.get(timeout=POLL_SECONDS)
        except queue.Empty:
            return None

    def _execute(self, command: str) -> bool:
        """Run one command and report its result.

        Args:
            command: The command text to send.

        Returns:
            False if the connection was lost, so the worker must stop.
            True otherwise.
        """
        try:
            response = self._client.command(command)
        except RCONConnectionError as exc:
            log.error(f"Connection lost while sending command: {exc}")
            self._on_result(RESULT_DISCONNECTED, str(exc))
            return False
        except Exception as exc:
            log.exception("Error sending command")
            self._on_result(RESULT_ERROR, str(exc))
            return True
        self._on_result(RESULT_RESPONSE, response or NO_RESPONSE_TEXT)
        return True
