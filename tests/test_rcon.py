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

    def _make_client(self, port: int) -> RCONClient:
        """Create a client for the fake server and close it after the test.

        Args:
            port: Port of the running FakeRconServer.

        Returns:
            An unconnected RCONClient.
        """
        client = RCONClient(SERVER_HOST, port, PASSWORD, timeout=TEST_TIMEOUT_SECONDS)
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
            with self.assertLogs("gooby_rcon", level="ERROR"), self.assertRaises(RCONAuthError):
                client.connect()

        self.assertFalse(client.connected)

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
