"""Tests for CommandWorker using a stub client instead of a real connection."""

import queue
import threading
import unittest
from collections.abc import Callable

from command_worker import MAX_PENDING_COMMANDS, CommandWorker
from rcon import RCONConnectionError

TEST_TIMEOUT_SECONDS = 2.0
COMMAND_COUNT = 10
RESULT_RESPONSE = "response"
RESULT_ERROR = "error"
RESULT_DISCONNECTED = "disconnected"
LOST_CONNECTION_TEXT = "Connection closed by server."
FAILURE_TEXT = "boom"
LOG_NAME = "gooby_rcon"


class StubClient:
    """Record commands and answer them with a handler supplied by the test."""

    def __init__(self, handler: Callable[[str], str] | None = None) -> None:
        """Store the handler and start with no recorded commands.

        Args:
            handler: Maps a command to its reply. Defaults to echoing the command.
        """
        self._handler = handler or (lambda command: f"reply to {command}")
        self.commands: list[str] = []

    def command(self, cmd: str) -> str:
        """Record the command and return the handler's reply.

        Args:
            cmd: The command text.

        Returns:
            The reply text.
        """
        self.commands.append(cmd)
        return self._handler(cmd)


class StopAfterDequeueWorker(CommandWorker):
    """Call stop() as soon as a command is taken from the queue.

    This puts the stop request in the window between dequeuing a command and
    running it, which a real thread can only hit by chance.
    """

    def _next_command(self) -> str | None:
        """Take the next command, then stop the worker before it can run it.

        Returns:
            The command taken from the queue, or None if none arrived.
        """
        command = super()._next_command()
        if command is not None:
            self.stop()
        return command


class CommandWorkerTests(unittest.TestCase):
    """Check ordering, back-pressure, stopping and error handling."""

    def make_worker(
        self,
        client: StubClient,
        worker_class: type[CommandWorker] = CommandWorker,
    ) -> tuple[CommandWorker, queue.Queue]:
        """Create a worker whose results are collected in a queue.

        The worker is stopped and its thread joined when the test ends.

        Args:
            client: The stub client the worker runs commands on.
            worker_class: The worker class to build, for tests that need a hook.

        Returns:
            The worker and the queue that receives (kind, payload) results.
        """
        results: queue.Queue[tuple[str, str]] = queue.Queue()
        worker = worker_class(client, lambda kind, payload: results.put((kind, payload)))
        self.addCleanup(self.finish_worker, worker)
        return worker, results

    def finish_worker(self, worker: CommandWorker) -> None:
        """Stop a worker and fail the test if its thread does not finish.

        Args:
            worker: The worker to shut down.
        """
        worker.stop()
        self.assertTrue(worker.join(TEST_TIMEOUT_SECONDS), "Worker thread did not finish.")

    def next_result(self, results: queue.Queue) -> tuple[str, str]:
        """Return the next result, failing instead of hanging if none arrives.

        Args:
            results: The queue filled by the worker's callback.

        Returns:
            The (kind, payload) tuple.
        """
        try:
            return results.get(timeout=TEST_TIMEOUT_SECONDS)
        except queue.Empty:
            self.fail("No result arrived from the worker in time.")

    def test_commands_run_in_submission_order(self) -> None:
        """Ten queued commands run once each, in the order submitted."""
        client = StubClient()
        worker, results = self.make_worker(client)
        commands = [f"command {number}" for number in range(COMMAND_COUNT)]
        for command in commands:
            self.assertTrue(worker.submit(command))
        worker.start()

        replies = [self.next_result(results) for _ in range(COMMAND_COUNT)]

        self.assertEqual(client.commands, commands)
        self.assertEqual(replies, [(RESULT_RESPONSE, f"reply to {command}") for command in commands])

    def test_empty_reply_is_reported_as_no_response(self) -> None:
        """An empty reply is reported with the no-response text."""
        worker, results = self.make_worker(StubClient(lambda command: ""))
        worker.start()
        self.assertTrue(worker.submit("list"))

        self.assertEqual(self.next_result(results), (RESULT_RESPONSE, "(no response)"))

    def test_submit_returns_false_when_queue_is_full(self) -> None:
        """Once one command is running and the queue holds its maximum, submit refuses."""
        command_started = threading.Event()
        release_command = threading.Event()

        def blocking_handler(command: str) -> str:
            command_started.set()
            release_command.wait(TEST_TIMEOUT_SECONDS)
            return "done"

        worker, results = self.make_worker(StubClient(blocking_handler))
        self.addCleanup(release_command.set)
        worker.start()
        self.assertTrue(worker.submit("running"))
        self.assertTrue(command_started.wait(TEST_TIMEOUT_SECONDS))

        accepted = [worker.submit(f"queued {number}") for number in range(MAX_PENDING_COMMANDS)]

        self.assertEqual(accepted, [True] * MAX_PENDING_COMMANDS)
        self.assertFalse(worker.submit("one too many"))

    def test_commands_queued_before_stop_do_not_run(self) -> None:
        """Commands still queued when stop() is called never reach the client."""
        command_started = threading.Event()
        release_command = threading.Event()

        def blocking_handler(command: str) -> str:
            command_started.set()
            release_command.wait(TEST_TIMEOUT_SECONDS)
            return "done"

        client = StubClient(blocking_handler)
        worker, results = self.make_worker(client)
        self.addCleanup(release_command.set)
        self.assertTrue(worker.submit("first"))
        self.assertTrue(worker.submit("second"))
        self.assertTrue(worker.submit("third"))
        worker.start()
        self.assertTrue(command_started.wait(TEST_TIMEOUT_SECONDS))

        worker.stop()
        release_command.set()

        self.assertEqual(self.next_result(results), (RESULT_RESPONSE, "done"))
        self.assertTrue(worker.join(TEST_TIMEOUT_SECONDS))
        self.assertEqual(client.commands, ["first"])

    def test_stop_during_dequeue_prevents_the_command(self) -> None:
        """A command taken from the queue is not run if stop() arrives first."""
        client = StubClient()
        worker, _ = self.make_worker(client, StopAfterDequeueWorker)
        self.assertTrue(worker.submit("late"))
        worker.start()

        self.assertTrue(worker.join(TEST_TIMEOUT_SECONDS))
        self.assertEqual(client.commands, [])

    def test_submit_returns_false_after_stop(self) -> None:
        """A stopped worker refuses new commands."""
        client = StubClient()
        worker, _ = self.make_worker(client)
        worker.start()
        worker.stop()

        self.assertFalse(worker.submit("late"))
        self.assertTrue(worker.join(TEST_TIMEOUT_SECONDS))
        self.assertEqual(client.commands, [])

    def test_stop_ends_the_thread(self) -> None:
        """An idle worker thread finishes after stop()."""
        worker, _ = self.make_worker(StubClient())
        worker.start()
        worker.stop()

        self.assertTrue(worker.join(TEST_TIMEOUT_SECONDS))

    def test_connection_error_reports_disconnected_and_ends_thread(self) -> None:
        """RCONConnectionError is reported as disconnected, and later commands do not run."""

        def lost_handler(command: str) -> str:
            raise RCONConnectionError(LOST_CONNECTION_TEXT)

        client = StubClient(lost_handler)
        worker, results = self.make_worker(client)
        self.assertTrue(worker.submit("first"))
        self.assertTrue(worker.submit("second"))
        with self.assertLogs(LOG_NAME, level="ERROR"):
            worker.start()
            self.assertEqual(self.next_result(results), (RESULT_DISCONNECTED, LOST_CONNECTION_TEXT))
        self.assertTrue(worker.join(TEST_TIMEOUT_SECONDS))
        self.assertEqual(client.commands, ["first"])
        self.assertFalse(worker.submit("third"))

    def test_other_exception_reports_error_and_next_command_runs(self) -> None:
        """A non-connection exception is reported as an error and the worker keeps going."""

        def failing_then_working(command: str) -> str:
            if command == "bad":
                raise ValueError(FAILURE_TEXT)
            return f"reply to {command}"

        client = StubClient(failing_then_working)
        worker, results = self.make_worker(client)
        self.assertTrue(worker.submit("bad"))
        self.assertTrue(worker.submit("good"))
        with self.assertLogs(LOG_NAME, level="ERROR"):
            worker.start()
            self.assertEqual(self.next_result(results), (RESULT_ERROR, FAILURE_TEXT))
        self.assertEqual(self.next_result(results), (RESULT_RESPONSE, "reply to good"))
        self.assertEqual(client.commands, ["bad", "good"])


if __name__ == "__main__":
    unittest.main()
