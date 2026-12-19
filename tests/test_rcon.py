"""Protocol tests for RCONClient against the in-process FakeRconServer."""

import socket
import time
import unittest

from rcon import RCONAuthError, RCONClient, RCONConnectionError
from tests.fake_server import FakeRconServer, encode_packet, read_packet

SERVER_HOST = "127.0.0.1"
PASSWORD = "correct-horse"
TEST_TIMEOUT_SECONDS = 1.0
PACKET_AUTH = 3
PACKET_AUTH_RESPONSE = 2
PACKET_COMMAND = 2
PACKET_RESPONSE = 0
AUTH_FAIL_ID = -1
RESPONSE_TEXT = "There are 2 of a max of 20 players online."
CHUNK_SIZE = 3
CHUNK_PAUSE_SECONDS = 0.01
UNRELATED_ID = 999
EMPTY_AUTH_PACKET_COUNT = 4
SHORT_CLIENT_TIMEOUT_SECONDS = 0.2
SLOW_LOGIN_SECONDS = 0.5
FIRST_RESPONSE_TEXT = "first reply"
SECOND_RESPONSE_TEXT = "second reply"


def send_in_chunks(connection: socket.socket, data: bytes) -> None:
    """Send data in small pieces with short pauses so the client sees several reads.

    Args:
        connection: Accepted client socket.
        data: Complete encoded packet to send.
    """
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    for offset in range(0, len(data), CHUNK_SIZE):
        connection.sendall(data[offset:offset + CHUNK_SIZE])
        time.sleep(CHUNK_PAUSE_SECONDS)


class RCONClientTests(unittest.TestCase):
    """Protocol behavior of RCONClient that works today."""

    def _make_client(self, port: int, timeout: float = TEST_TIMEOUT_SECONDS) -> RCONClient:
        """Create a client for the fake server and close it after the test.

        Args:
            port: Port of the running FakeRconServer.
            timeout: Socket timeout for the client, in seconds.

        Returns:
            An unconnected RCONClient.
        """
        client = RCONClient(SERVER_HOST, port, PASSWORD, timeout=timeout)
        self.addCleanup(client.close)
        return client

    def test_minecraft_login_succeeds(self):
        """A single type 2 reply with the request ID authenticates the client."""
        received: list[tuple[int, bytes]] = []

        def handler(connection: socket.socket) -> None:
            request_id, packet_type, payload = read_packet(connection)
            received.append((packet_type, payload))
            connection.sendall(encode_packet(request_id, PACKET_AUTH_RESPONSE, b""))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()

        self.assertTrue(client.connected)
        self.assertEqual(received, [(PACKET_AUTH, PASSWORD.encode("utf-8"))])

    def test_login_reply_with_id_minus_one_raises_auth_error(self):
        """A login reply with ID -1 raises RCONAuthError and closes the client."""

        def handler(connection: socket.socket) -> None:
            read_packet(connection)
            connection.sendall(encode_packet(AUTH_FAIL_ID, PACKET_AUTH_RESPONSE, b""))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            with self.assertLogs("gooby_rcon", level="INFO") as logs, self.assertRaises(RCONAuthError) as raised:
                client.connect()

        self.assertFalse(client.connected)
        self.assertNotIn(PASSWORD, str(raised.exception))
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    def test_empty_response_before_auth_failure_raises_auth_error(self):
        """An empty type 0 packet before a type 2 failure is skipped, then RCONAuthError is raised."""

        def handler(connection: socket.socket) -> None:
            request_id, _, _ = read_packet(connection)
            connection.sendall(encode_packet(request_id, PACKET_RESPONSE, b""))
            connection.sendall(encode_packet(AUTH_FAIL_ID, PACKET_AUTH_RESPONSE, b""))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            with self.assertLogs("gooby_rcon", level="INFO") as logs, self.assertRaises(RCONAuthError) as raised:
                client.connect()

        self.assertFalse(client.connected)
        self.assertNotIn(PASSWORD, str(raised.exception))
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    def test_login_reply_with_unrelated_id_raises_connection_error(self):
        """A type 2 login reply whose ID matches neither the request nor -1 raises RCONConnectionError."""

        def handler(connection: socket.socket) -> None:
            read_packet(connection)
            connection.sendall(encode_packet(UNRELATED_ID, PACKET_AUTH_RESPONSE, b""))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            with self.assertLogs("gooby_rcon", level="INFO") as logs, self.assertRaises(RCONConnectionError) as raised:
                client.connect()

        self.assertFalse(client.connected)
        self.assertNotIn(PASSWORD, str(raised.exception))
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    def test_only_empty_responses_raise_connection_error(self):
        """Empty type 0 packets alone never complete login and raise RCONConnectionError."""

        def handler(connection: socket.socket) -> None:
            request_id, _, _ = read_packet(connection)
            for _ in range(EMPTY_AUTH_PACKET_COUNT):
                connection.sendall(encode_packet(request_id, PACKET_RESPONSE, b""))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            with self.assertLogs("gooby_rcon", level="INFO") as logs, self.assertRaises(RCONConnectionError) as raised:
                client.connect()

        self.assertFalse(client.connected)
        self.assertNotIn(PASSWORD, str(raised.exception))
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    def test_login_timeout_closes_client_and_raises_timeout(self):
        """A login reply slower than the client timeout closes the client and raises TimeoutError."""

        def handler(connection: socket.socket) -> None:
            read_packet(connection)
            time.sleep(SLOW_LOGIN_SECONDS)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port, timeout=SHORT_CLIENT_TIMEOUT_SECONDS)
            with self.assertLogs("gooby_rcon", level="INFO") as logs, self.assertRaises(TimeoutError) as raised:
                client.connect()

        self.assertFalse(client.connected)
        self.assertNotIn(PASSWORD, str(raised.exception))
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    def test_empty_response_before_login_result_keeps_replies_in_step(self):
        """Login sent with an empty type 0 packet first still gives each command its own reply."""

        def handler(connection: socket.socket) -> None:
            request_id, _, _ = read_packet(connection)
            login_replies = (
                encode_packet(request_id, PACKET_RESPONSE, b"")
                + encode_packet(request_id, PACKET_AUTH_RESPONSE, b"")
            )
            connection.sendall(login_replies)
            first_id, _, _ = read_packet(connection)
            connection.sendall(encode_packet(first_id, PACKET_RESPONSE, FIRST_RESPONSE_TEXT.encode("utf-8")))
            second_id, _, _ = read_packet(connection)
            connection.sendall(encode_packet(second_id, PACKET_RESPONSE, SECOND_RESPONSE_TEXT.encode("utf-8")))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            first_response = client.command("first")
            second_response = client.command("second")

        self.assertTrue(client.connected)
        self.assertEqual(first_response, FIRST_RESPONSE_TEXT)
        self.assertEqual(second_response, SECOND_RESPONSE_TEXT)

    def test_command_returns_response_text(self):
        """A command sends a type 2 packet and returns the type 0 reply payload."""
        received: list[tuple[int, bytes]] = []

        def handler(connection: socket.socket) -> None:
            request_id, _, _ = read_packet(connection)
            connection.sendall(encode_packet(request_id, PACKET_AUTH_RESPONSE, b""))
            command_id, packet_type, payload = read_packet(connection)
            received.append((packet_type, payload))
            connection.sendall(encode_packet(command_id, PACKET_RESPONSE, RESPONSE_TEXT.encode("utf-8")))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("list")

        self.assertEqual(response, RESPONSE_TEXT)
        self.assertEqual(received, [(PACKET_COMMAND, b"list")])

    def test_refused_connection_raises_connection_error(self):
        """Connecting to a port with no listener raises RCONConnectionError."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((SERVER_HOST, 0))
            free_port = probe.getsockname()[1]

        client = self._make_client(free_port)
        with self.assertLogs("gooby_rcon", level="ERROR"), self.assertRaises(RCONConnectionError):
            client.connect()

    def test_chunked_packets_are_reassembled(self):
        """Login and command replies split into small chunks are read whole."""

        def handler(connection: socket.socket) -> None:
            request_id, _, _ = read_packet(connection)
            send_in_chunks(connection, encode_packet(request_id, PACKET_AUTH_RESPONSE, b""))
            command_id, _, _ = read_packet(connection)
            send_in_chunks(connection, encode_packet(command_id, PACKET_RESPONSE, RESPONSE_TEXT.encode("utf-8")))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("list")

        self.assertTrue(client.connected)
        self.assertEqual(response, RESPONSE_TEXT)


if __name__ == "__main__":
    unittest.main()
