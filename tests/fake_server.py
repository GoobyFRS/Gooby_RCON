"""In-process Source-style RCON server used by the test suite."""

import socket
import struct
import threading
from collections.abc import Callable
from types import TracebackType

Handler = Callable[[socket.socket], None]

LOOPBACK_HOST = "127.0.0.1"
DEFAULT_TIMEOUT_SECONDS = 2.0
PACKET_LENGTH_SIZE = 4
PACKET_TRAILER = b"\x00\x00"


def encode_packet(request_id: int, packet_type: int, payload: bytes) -> bytes:
    """Encode one RCON packet, including its little-endian length prefix.

    Args:
        request_id: Request or response ID to place in the packet.
        packet_type: RCON packet type, such as 3 for login.
        payload: Packet body, without the trailing NUL bytes.

    Returns:
        The complete packet as bytes.
    """
    body = struct.pack("<ii", request_id, packet_type) + payload + PACKET_TRAILER
    return struct.pack("<i", len(body)) + body


def _read_exact(connection: socket.socket, byte_count: int) -> bytes:
    """Read exactly byte_count bytes from a connection.

    Args:
        connection: Socket to read from.
        byte_count: Number of bytes to read.

    Returns:
        The bytes read.

    Raises:
        ConnectionError: If the peer closes the connection before all bytes arrive.
    """
    chunks: list[bytes] = []
    remaining = byte_count
    while remaining > 0:
        chunk = connection.recv(remaining)
        if not chunk:
            raise ConnectionError(
                f"Connection closed with {remaining} of {byte_count} bytes unread."
            )
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_packet(connection: socket.socket) -> tuple[int, int, bytes]:
    """Read one RCON packet from a connection.

    Args:
        connection: Socket positioned at the start of a packet.

    Returns:
        A tuple of (request_id, packet_type, payload).

    Raises:
        ConnectionError: If the peer closes the connection mid-packet.
    """
    length = struct.unpack("<i", _read_exact(connection, PACKET_LENGTH_SIZE))[0]
    body = _read_exact(connection, length)
    request_id, packet_type = struct.unpack("<ii", body[:8])
    return request_id, packet_type, body[8:-2]


class FakeRconServer:
    """Serve one RCON connection on a daemon thread for the duration of a with block.

    The handler receives the accepted socket and may send and read any sequence
    of packets. If the with block succeeds but the handler raised, that exception
    is re-raised on exit. If the with block itself raised, the handler error is
    suppressed so the original failure is the one reported.

    Attributes:
        port: Loopback port the server is listening on. Set on entry.
    """

    def __init__(self, handler: Handler, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        """Store the handler and the socket timeout used for all I/O.

        Args:
            handler: Callable that serves the accepted connection.
            timeout: Seconds to wait for accept, reads, writes and thread shutdown.
        """
        self._handler = handler
        self._timeout = timeout
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._closing = threading.Event()
        self._handler_error: Exception | None = None
        self.port = 0

    def __enter__(self) -> "FakeRconServer":
        """Start listening on a free loopback port and serve one connection.

        Returns:
            This server, with port set.
        """
        self._listener = socket.create_server((LOOPBACK_HOST, 0), backlog=1)
        self._listener.settimeout(self._timeout)
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Stop the server, wait for its thread, and re-raise a handler error.

        Args:
            exc_type: Exception type raised in the with block, if any.
            exc: Exception raised in the with block, if any.
            traceback: Traceback of the exception raised in the with block, if any.

        Raises:
            Exception: The handler's own error, if the with block succeeded.
            RuntimeError: If the handler is still running after the timeout.
        """
        self._closing.set()
        self._wake_accept()
        self._listener.close()
        self._thread.join(self._timeout)
        if exc_type is not None:
            return
        if self._handler_error is not None:
            raise self._handler_error
        if self._thread.is_alive():
            raise RuntimeError("Fake server handler did not finish in time.")

    def _wake_accept(self) -> None:
        """Connect once to unblock a pending accept so shutdown is prompt."""
        try:
            with socket.create_connection((LOOPBACK_HOST, self.port), timeout=self._timeout):
                pass
        except OSError:
            # Nothing is left to wake if the connection fails, because the server is already stopped.
            pass

    def _serve(self) -> None:
        """Accept one connection and run the handler unless shutdown has started."""
        try:
            connection, _ = self._listener.accept()
        except OSError:
            return
        with connection:
            connection.settimeout(self._timeout)
            if self._closing.is_set():
                return
            self._run_handler(connection)

    def _run_handler(self, connection: socket.socket) -> None:
        """Run the handler and keep any exception for __exit__ to re-raise.

        Args:
            connection: Accepted client socket.
        """
        try:
            self._handler(connection)
        except Exception as exc:
            self._handler_error = exc
