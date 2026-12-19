"""Protocol tests for RCONClient against the in-process FakeRconServer."""

import contextlib
import select
import socket
import struct
import threading
import time
import unittest

from rcon import RCONAuthError, RCONClient, RCONConnectionError, RCONError
from tests.fake_server import FakeRconServer, encode_packet, read_packet

SERVER_HOST = "127.0.0.1"
PASSWORD = "correct-horse"
UNENCODABLE_PASSWORD = "\ud800"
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
MARKER_QUIET_SECONDS = 0.05
UNKNOWN_REQUEST_TEXT = b"Unknown request 0"
PACKET_PAYLOAD_LIMIT_BYTES = 65_000
FOUR_KIB = 4096
OVERSIZED_COMMAND_CHARACTER = "z"
LOGIN_TIMEOUT_MESSAGE = "Timed out waiting for the server to answer the login."
COMMAND_TIMEOUT_MESSAGE = "Timed out waiting for the server. The command may still have run."
CLOSE_TEST_TIMEOUT_SECONDS = 5.0
CLOSE_MAX_SECONDS = 1.0
HANDLER_WAIT_SECONDS = 1.0
PARTIAL_PACKET_BYTES = 6


def record_opened_sockets(client: RCONClient) -> list[socket.socket]:
    """Record every socket the client opens, so tests can check it after close.

    Args:
        client: Client whose _open_socket method is wrapped.

    Returns:
        The list that receives each opened socket, in order.
    """
    opened: list[socket.socket] = []
    open_socket = client._open_socket

    def open_and_record() -> socket.socket:
        sock = open_socket()
        opened.append(sock)
        return sock

    client._open_socket = open_and_record
    return opened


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


def accept_login(connection: socket.socket) -> None:
    """Read the login packet and answer it with a success reply.

    Args:
        connection: Accepted client socket.

    Raises:
        AssertionError: If the first packet is not a login packet.
    """
    request_id, packet_type, _ = read_packet(connection)
    if packet_type != PACKET_AUTH:
        raise AssertionError(f"Expected a login packet, got type {packet_type}.")
    connection.sendall(encode_packet(request_id, PACKET_AUTH_RESPONSE, b""))


def read_command(connection: socket.socket) -> tuple[int, bytes]:
    """Read one command packet from the client.

    Args:
        connection: Accepted client socket.

    Returns:
        A tuple of (request_id, command_bytes).

    Raises:
        AssertionError: If the packet is not a command packet.
    """
    command_id, packet_type, payload = read_packet(connection)
    if packet_type != PACKET_COMMAND:
        raise AssertionError(f"Expected a command packet, got type {packet_type}.")
    return command_id, payload


def read_end_marker(connection: socket.socket) -> int:
    """Read the empty type 0 end marker that follows a command.

    Args:
        connection: Accepted client socket.

    Returns:
        The request ID of the marker.

    Raises:
        AssertionError: If the packet is not an empty type 0 packet.
    """
    marker_id, packet_type, payload = read_packet(connection)
    if packet_type != PACKET_RESPONSE or payload:
        raise AssertionError("Expected an empty type 0 end marker.")
    return marker_id


def send_response_packets(connection: socket.socket, command_id: int, payloads: list[bytes]) -> None:
    """Send response packets, first checking that no end marker has arrived.

    Args:
        connection: Accepted client socket.
        command_id: Request ID of the command being answered.
        payloads: Payload of each response packet, in order.

    Raises:
        AssertionError: If the client sent anything before the first response packet.
    """
    ready, _, _ = select.select([connection], [], [], MARKER_QUIET_SECONDS)
    if ready:
        raise AssertionError("End marker arrived before the first response packet.")
    for payload in payloads:
        connection.sendall(encode_packet(command_id, PACKET_RESPONSE, payload))


def answer_minecraft_style(connection: socket.socket, command_id: int, payloads: list[bytes]) -> None:
    """Answer one command the way vanilla Minecraft does.

    Args:
        connection: Accepted client socket.
        command_id: Request ID of the command being answered.
        payloads: Payload of each response packet, in order.
    """
    send_response_packets(connection, command_id, payloads)
    marker_id = read_end_marker(connection)
    connection.sendall(encode_packet(marker_id, PACKET_RESPONSE, UNKNOWN_REQUEST_TEXT))


def answer_source_style(connection: socket.socket, command_id: int, payloads: list[bytes]) -> None:
    """Answer one command the way a Source server does, with an extra echoed packet.

    Args:
        connection: Accepted client socket.
        command_id: Request ID of the command being answered.
        payloads: Payload of each response packet, in order.
    """
    send_response_packets(connection, command_id, payloads)
    marker_id = read_end_marker(connection)
    connection.sendall(encode_packet(marker_id, PACKET_RESPONSE, b""))
    connection.sendall(encode_packet(marker_id, PACKET_RESPONSE, b""))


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

    def test_login_timeout_closes_client_and_raises_connection_error(self):
        """A login reply slower than the client timeout closes the client and raises RCONConnectionError."""

        def handler(connection: socket.socket) -> None:
            read_packet(connection)
            time.sleep(SLOW_LOGIN_SECONDS)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port, timeout=SHORT_CLIENT_TIMEOUT_SECONDS)
            with self.assertLogs("gooby_rcon", level="INFO") as logs, self.assertRaises(RCONConnectionError) as raised:
                client.connect()

        self.assertFalse(client.connected)
        self.assertEqual(str(raised.exception), LOGIN_TIMEOUT_MESSAGE)
        self.assertNotIn(PASSWORD, str(raised.exception))
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    def test_unexpected_login_error_closes_client(self):
        """An error that is not a network failure still closes the client."""

        def handler(connection: socket.socket) -> None:
            connection.recv(1)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.password = UNENCODABLE_PASSWORD
            with self.assertRaises(UnicodeEncodeError):
                client.connect()
            self.assertFalse(client.connected)

    def test_empty_response_before_login_result_keeps_replies_in_step(self):
        """Login sent with an empty type 0 packet first still gives each command its own reply."""

        def handler(connection: socket.socket) -> None:
            request_id, _, _ = read_packet(connection)
            login_replies = (
                encode_packet(request_id, PACKET_RESPONSE, b"")
                + encode_packet(request_id, PACKET_AUTH_RESPONSE, b"")
            )
            connection.sendall(login_replies)
            first_id, _ = read_command(connection)
            answer_minecraft_style(connection, first_id, [FIRST_RESPONSE_TEXT.encode("utf-8")])
            second_id, _ = read_command(connection)
            answer_minecraft_style(connection, second_id, [SECOND_RESPONSE_TEXT.encode("utf-8")])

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
            accept_login(connection)
            command_id, _, payload = read_packet(connection)
            received.append((PACKET_COMMAND, payload))
            answer_minecraft_style(connection, command_id, [RESPONSE_TEXT.encode("utf-8")])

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
            command_id, _ = read_command(connection)
            send_in_chunks(connection, encode_packet(command_id, PACKET_RESPONSE, RESPONSE_TEXT.encode("utf-8")))
            marker_id = read_end_marker(connection)
            connection.sendall(encode_packet(marker_id, PACKET_RESPONSE, UNKNOWN_REQUEST_TEXT))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("list")

        self.assertTrue(client.connected)
        self.assertEqual(response, RESPONSE_TEXT)

    def test_exact_4096_byte_response_is_returned(self):
        """A reply of exactly 4096 bytes is not mistaken for a partial packet."""
        reply_text = "a" * FOUR_KIB

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            answer_minecraft_style(connection, command_id, [reply_text.encode("utf-8")])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("help")

        self.assertEqual(response, reply_text)

    def test_short_packet_after_long_packet_is_still_read(self):
        """A 4000-byte packet followed by a 100-byte packet returns both."""
        first_part = "a" * 4000
        second_part = "b" * 100

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            answer_minecraft_style(
                connection,
                command_id,
                [first_part.encode("utf-8"), second_part.encode("utf-8")],
            )

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("help")

        self.assertEqual(response, first_part + second_part)

    def test_utf8_character_split_across_packets_is_not_corrupted(self):
        """A multi-byte character cut between two packets is decoded intact."""
        text = "caf\u00e9 wo\u00f1 \u2713"
        data = text.encode("utf-8")
        split_at = data.index("\u00e9".encode("utf-8")) + 1

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            answer_minecraft_style(connection, command_id, [data[:split_at], data[split_at:]])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("list")

        self.assertEqual(response, text)

    def test_reply_to_earlier_command_is_ignored(self):
        """A stale reply to an earlier command does not become the reply to the next one."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            first_id, _ = read_command(connection)
            answer_minecraft_style(connection, first_id, [b"first"])
            second_id, _ = read_command(connection)
            connection.sendall(encode_packet(first_id, PACKET_RESPONSE, b"stale reply"))
            answer_minecraft_style(connection, second_id, [b"second"])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            first_response = client.command("first")
            second_response = client.command("second")

        self.assertEqual(first_response, "first")
        self.assertEqual(second_response, "second")

    def test_packet_with_id_minus_one_during_command_is_ignored(self):
        """A type 0 packet with ID -1 during a command is skipped like any unrelated ID."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            connection.sendall(encode_packet(AUTH_FAIL_ID, PACKET_RESPONSE, b"noise"))
            answer_minecraft_style(connection, command_id, [b"real reply"])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("list")

        self.assertEqual(response, "real reply")

    def test_empty_response_returns_empty_string(self):
        """A command whose reply has no text returns an empty string."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            answer_minecraft_style(connection, command_id, [b""])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            response = client.command("save-all")

        self.assertEqual(response, "")

    def test_source_style_marker_echo_with_extra_packet_keeps_next_command_in_step(self):
        """A Source-style echo, plus a second packet with the marker ID, does not shift the next reply."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            first_id, _ = read_command(connection)
            answer_source_style(connection, first_id, [FIRST_RESPONSE_TEXT.encode("utf-8")])
            second_id, _ = read_command(connection)
            answer_source_style(connection, second_id, [SECOND_RESPONSE_TEXT.encode("utf-8")])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            first_response = client.command("first")
            second_response = client.command("second")

        self.assertEqual(first_response, FIRST_RESPONSE_TEXT)
        self.assertEqual(second_response, SECOND_RESPONSE_TEXT)

    def test_end_marker_is_sent_once_per_command(self):
        """Each command sends exactly one command packet and one end marker, in that order."""
        packet_types: list[int] = []

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            for _ in range(2):
                command_id, packet_type, _ = read_packet(connection)
                packet_types.append(packet_type)
                send_response_packets(connection, command_id, [b"reply"])
                marker_id, marker_type, _ = read_packet(connection)
                packet_types.append(marker_type)
                connection.sendall(encode_packet(marker_id, PACKET_RESPONSE, UNKNOWN_REQUEST_TEXT))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            client.command("first")
            client.command("second")

        self.assertEqual(packet_types, [PACKET_COMMAND, PACKET_RESPONSE, PACKET_COMMAND, PACKET_RESPONSE])

    def test_response_packet_limit_counts_ignored_packets(self):
        """Unrelated packets count toward MAX_RESPONSE_PACKETS and raise RCONConnectionError."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            read_command(connection)
            for _ in range(RCONClient.MAX_RESPONSE_PACKETS):
                connection.sendall(encode_packet(UNRELATED_ID, PACKET_RESPONSE, b"noise"))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            with self.assertRaises(RCONConnectionError):
                client.command("list")

    def test_response_larger_than_byte_limit_raises_connection_error(self):
        """Matching packets whose payloads pass MAX_RESPONSE_BYTES raise RCONConnectionError."""
        payload = b"a" * PACKET_PAYLOAD_LIMIT_BYTES
        payload_count = RCONClient.MAX_RESPONSE_BYTES // len(payload) + 1

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            send_response_packets(connection, command_id, [payload] * payload_count)
            read_end_marker(connection)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            with self.assertRaises(RCONConnectionError):
                client.command("list")

        self.assertFalse(client.connected)

    def test_oversized_packet_raises_connection_error(self):
        """A packet length above MAX_PACKET_LENGTH raises RCONConnectionError without reading the body."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            read_command(connection)
            connection.sendall(struct.pack("<i", RCONClient.MAX_PACKET_LENGTH + 1))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            with self.assertRaises(RCONConnectionError):
                client.command("list")

        self.assertFalse(client.connected)

    def test_oversized_command_is_rejected_before_sending(self):
        """A command above MAX_COMMAND_BYTES raises RCONError, sends nothing and leaves the client connected."""
        received: list[bytes] = []
        oversized_command = OVERSIZED_COMMAND_CHARACTER * (RCONClient.MAX_COMMAND_BYTES + 1)

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, payload = read_command(connection)
            received.append(payload)
            answer_minecraft_style(connection, command_id, [RESPONSE_TEXT.encode("utf-8")])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            with self.assertRaises(RCONError) as raised:
                client.command(oversized_command)
            response = client.command("list")

        self.assertTrue(client.connected)
        self.assertEqual(response, RESPONSE_TEXT)
        self.assertEqual(received, [b"list"])
        self.assertIn(str(RCONClient.MAX_COMMAND_BYTES + 1), str(raised.exception))
        self.assertIn(str(RCONClient.MAX_COMMAND_BYTES), str(raised.exception))
        self.assertNotIn(OVERSIZED_COMMAND_CHARACTER, str(raised.exception))

    def test_command_timeout_raises_connection_error_and_disconnects(self):
        """A reply slower than the client timeout raises RCONConnectionError and marks the client disconnected."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            read_command(connection)
            time.sleep(SLOW_LOGIN_SECONDS)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port, timeout=SHORT_CLIENT_TIMEOUT_SECONDS)
            client.connect()
            with self.assertRaises(RCONConnectionError) as raised:
                client.command("list")

        self.assertFalse(client.connected)
        self.assertEqual(str(raised.exception), COMMAND_TIMEOUT_MESSAGE)

    def test_server_closing_mid_response_raises_connection_error(self):
        """A server that closes partway through a reply raises RCONConnectionError and disconnects the client."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            reply = encode_packet(command_id, PACKET_RESPONSE, RESPONSE_TEXT.encode("utf-8"))
            connection.sendall(reply[:PARTIAL_PACKET_BYTES])

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            with self.assertRaises(RCONConnectionError):
                client.command("list")

        self.assertFalse(client.connected)

    def test_close_from_another_thread_ends_pending_command_quickly(self):
        """close() from another thread wakes a blocked command well before its 5-second timeout."""
        command_received = threading.Event()
        release_handler = threading.Event()
        command_errors: list[Exception] = []

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            read_command(connection)
            command_received.set()
            release_handler.wait(HANDLER_WAIT_SECONDS)

        def run_command(client: RCONClient) -> None:
            try:
                client.command("list")
            except RCONConnectionError as exc:
                command_errors.append(exc)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port, timeout=CLOSE_TEST_TIMEOUT_SECONDS)
            client.connect()
            command_thread = threading.Thread(target=run_command, args=(client,))
            command_thread.start()
            self.assertTrue(command_received.wait(TEST_TIMEOUT_SECONDS))
            started = time.monotonic()
            client.close()
            command_thread.join(CLOSE_TEST_TIMEOUT_SECONDS)
            elapsed = time.monotonic() - started
            release_handler.set()

        self.assertFalse(command_thread.is_alive())
        self.assertLess(elapsed, CLOSE_MAX_SECONDS)
        self.assertEqual(len(command_errors), 1)
        self.assertFalse(client.connected)

    def test_close_while_idle_closes_socket(self):
        """close() with no operation running closes the socket at once."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            opened = record_opened_sockets(client)
            client.connect()
            client.close()

        self.assertEqual(opened[0].fileno(), -1)

    def test_close_during_command_closes_socket_when_command_ends(self):
        """close() during a command only shuts the socket down; the command closes it when it ends."""
        command_received = threading.Event()
        release_handler = threading.Event()
        command_errors: list[Exception] = []

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            read_command(connection)
            command_received.set()
            release_handler.wait(HANDLER_WAIT_SECONDS)

        def run_command(client: RCONClient) -> None:
            try:
                client.command("list")
            except RCONConnectionError as exc:
                command_errors.append(exc)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port, timeout=CLOSE_TEST_TIMEOUT_SECONDS)
            opened = record_opened_sockets(client)
            client.connect()
            command_thread = threading.Thread(target=run_command, args=(client,))
            command_thread.start()
            self.assertTrue(command_received.wait(TEST_TIMEOUT_SECONDS))
            client.close()
            self.assertNotEqual(opened[0].fileno(), -1)
            command_thread.join(CLOSE_TEST_TIMEOUT_SECONDS)
            release_handler.set()

        self.assertFalse(command_thread.is_alive())
        self.assertEqual(len(command_errors), 1)
        self.assertEqual(opened[0].fileno(), -1)

    def test_failed_login_closes_socket(self):
        """A login that fails with an auth error leaves its socket closed."""

        def handler(connection: socket.socket) -> None:
            read_packet(connection)
            connection.sendall(encode_packet(AUTH_FAIL_ID, PACKET_AUTH_RESPONSE, b""))

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            opened = record_opened_sockets(client)
            with self.assertRaises(RCONAuthError):
                client.connect()

        self.assertEqual(opened[0].fileno(), -1)

    def test_close_during_command_does_not_affect_newer_connection(self):
        """Closing an old connection while its command still runs leaves a reconnected client working."""
        command_received = threading.Event()
        release_old_handler = threading.Event()
        command_errors: list[Exception] = []

        def old_handler(connection: socket.socket) -> None:
            accept_login(connection)
            read_command(connection)
            command_received.set()
            release_old_handler.wait(HANDLER_WAIT_SECONDS)

        def new_handler(connection: socket.socket) -> None:
            accept_login(connection)
            command_id, _ = read_command(connection)
            answer_minecraft_style(connection, command_id, [RESPONSE_TEXT.encode("utf-8")])

        def run_command(client: RCONClient) -> None:
            try:
                client.command("list")
            except RCONConnectionError as exc:
                command_errors.append(exc)

        with FakeRconServer(old_handler) as old_server:
            client = self._make_client(old_server.port, timeout=CLOSE_TEST_TIMEOUT_SECONDS)
            client.connect()
            command_thread = threading.Thread(target=run_command, args=(client,))
            command_thread.start()
            self.assertTrue(command_received.wait(TEST_TIMEOUT_SECONDS))
            client.close()
            with FakeRconServer(new_handler) as new_server:
                client.port = new_server.port
                opened = record_opened_sockets(client)
                client.connect()
                release_old_handler.set()
                command_thread.join(CLOSE_TEST_TIMEOUT_SECONDS)
                reply = client.command("list")

        self.assertFalse(command_thread.is_alive())
        self.assertEqual(len(command_errors), 1)
        self.assertEqual(reply, RESPONSE_TEXT)
        self.assertNotEqual(opened[0].fileno(), -1)

    def test_command_queued_behind_close_fails_without_sending(self):
        """A command waiting for the command lock fails once the client is closed, and sends nothing."""
        command_errors: list[Exception] = []
        commands_seen: list[int] = []

        def handler(connection: socket.socket) -> None:
            accept_login(connection)
            connection.settimeout(TEST_TIMEOUT_SECONDS)
            with contextlib.suppress(socket.timeout, ConnectionError):
                commands_seen.append(read_command(connection)[0])

        def run_command(client: RCONClient) -> None:
            try:
                client.command("list")
            except RCONConnectionError as exc:
                command_errors.append(exc)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            client._lock.acquire()
            command_thread = threading.Thread(target=run_command, args=(client,))
            command_thread.start()
            client.close()
            client._lock.release()
            command_thread.join(CLOSE_TEST_TIMEOUT_SECONDS)

        self.assertFalse(command_thread.is_alive())
        self.assertEqual(len(command_errors), 1)
        self.assertEqual(commands_seen, [])

    def test_close_twice_is_safe(self):
        """Calling close() on an already closed client does nothing and raises nothing."""

        def handler(connection: socket.socket) -> None:
            accept_login(connection)

        with FakeRconServer(handler) as server:
            client = self._make_client(server.port)
            client.connect()
            client.close()
            client.close()

        self.assertFalse(client.connected)


if __name__ == "__main__":
    unittest.main()
