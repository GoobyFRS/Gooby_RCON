"""Source-style RCON client used by Minecraft and Source servers."""

import logging
import socket
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress

log = logging.getLogger("gooby_rcon")

LOGIN_TIMEOUT_MESSAGE = "Timed out waiting for the server to answer the login."
COMMAND_TIMEOUT_MESSAGE = "Timed out waiting for the server. The command may still have run."

# RCON Protocol
class RCONError(Exception):
    pass

class RCONAuthError(RCONError):
    pass

class RCONConnectionError(RCONError):
    pass

class RCONClient:
    """Implement the Source-style RCON protocol used by Minecraft servers."""
    PACKET_AUTH = 3
    PACKET_AUTH_RESP = 2
    PACKET_COMMAND = 2
    PACKET_RESPONSE = 0
    AUTH_FAIL_ID = -1
    MAX_AUTH_PACKETS = 4
    MIN_PACKET_LENGTH = 10
    MAX_PACKET_LENGTH = 65_536
    MAX_RESPONSE_BYTES = 1_048_576
    MAX_RESPONSE_PACKETS = 1024
    MAX_COMMAND_BYTES = 1446

    def __init__(self, host: str, port: int, password: str, timeout: float = 10.0):
        self.host = host
        self.port = port
        self.password = password
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._sockets_in_use: set[socket.socket] = set()
        self._req_id = 1
        self._recv_buffer = bytearray()

    def connect(self) -> None:
        """Open the socket and authenticate with the server.

        The client is closed again if the login fails for any reason. A socket
        from an earlier connection is detached and closed here.

        Raises:
            RCONConnectionError: If the socket cannot be opened, the login times
                out or fails at the network level, or the login reply is unexpected.
            RCONAuthError: If the server rejects the password.
        """
        log.info(f"Connecting to {self.host}:{self.port}")
        self._recv_buffer.clear()
        sock = self._open_socket()
        self._swap_socket(sock)
        with self._network_guard(sock, LOGIN_TIMEOUT_MESSAGE):
            self._authenticate(sock)
        log.info("RCON authenticated successfully.")

    def close(self) -> None:
        """Detach the active socket and shut it down. Safe to call more than once.

        Takes no command lock, so it can run on another thread while a command
        waits for a reply. If a login or command is using the socket, only
        shutdown happens here, which wakes that thread's blocked read; the
        operation closes the socket when it ends. Otherwise the socket is closed
        at once. This method never waits for a command to finish.
        """
        with self._state_lock:
            sock = self._sock
            self._sock = None
            if sock is not None:
                _retire_socket(sock, sock in self._sockets_in_use)
        log.info("RCON connection closed.")

    @property
    def connected(self) -> bool:
        """Return whether the socket is currently open."""
        return self._sock is not None

    def command(self, cmd: str) -> str:
        """Send a command and return the server response string.

        Raises:
            RCONError: If the command is longer than MAX_COMMAND_BYTES. Nothing is
                sent and the client stays connected.
            RCONConnectionError: If the connection fails or times out. The client
                is closed first.
        """
        command_size = len(cmd.encode("utf-8"))
        if command_size > self.MAX_COMMAND_BYTES:
            raise RCONError(f"Command is {command_size} bytes; the limit is {self.MAX_COMMAND_BYTES}.")
        sock = self._sock
        if sock is None:
            raise RCONConnectionError("Not connected.")
        with self._lock:
            if not self._claim_socket(sock):
                raise RCONConnectionError("Not connected.")
            with self._network_guard(sock, COMMAND_TIMEOUT_MESSAGE):
                request_id = self._send_packet(sock, self.PACKET_COMMAND, cmd)
                return self._read_response(sock, request_id)

    def _open_socket(self) -> socket.socket:
        """Open a TCP connection to the server using the client timeout.

        Returns:
            The connected socket.

        Raises:
            RCONConnectionError: If the connection cannot be made.
        """
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            log.error(f"Connection failed: {exc}")
            raise RCONConnectionError(f"Cannot connect to {self.host}:{self.port} — {exc}") from exc
        sock.settimeout(self.timeout)
        return sock

    @contextmanager
    def _network_guard(self, sock: socket.socket, timeout_message: str) -> Iterator[None]:
        """Turn network failures in the block into RCONConnectionError and release the socket.

        The socket must already be claimed for this operation. On failure it is
        detached from the client if it is still the active socket. Whatever
        happens, the socket is released when the block ends, and closed then
        unless it is the client's active socket.

        Args:
            sock: The socket the block uses.
            timeout_message: Message used when the block times out.

        Raises:
            RCONConnectionError: For a timeout or any other OSError in the block.
            BaseException: Any other error is re-raised unchanged after the socket is released.
        """
        try:
            yield
        except TimeoutError as exc:
            self._drop_socket(sock)
            raise RCONConnectionError(timeout_message) from exc
        except OSError as exc:
            self._drop_socket(sock)
            raise RCONConnectionError(f"Connection to {self.host}:{self.port} failed: {exc}") from exc
        except BaseException:
            self._drop_socket(sock)
            raise
        finally:
            self._release_socket(sock)

    def _swap_socket(self, sock: socket.socket) -> None:
        """Make sock the active socket and claim it for the login that follows.

        Any previous socket is detached and closed, or only shut down if an
        operation is still using it.

        Args:
            sock: The newly opened socket. The caller must run the login under
                _network_guard right away, which releases the claim.
        """
        with self._state_lock:
            previous = self._sock
            self._sock = sock
            self._sockets_in_use.add(sock)
            if previous is not None:
                _retire_socket(previous, previous in self._sockets_in_use)

    def _claim_socket(self, sock: socket.socket | None) -> bool:
        """Mark sock as in use if it is still the active socket.

        Args:
            sock: The socket captured before the caller waited for the command lock.

        Returns:
            True if the caller may use sock and must release it. False if the
            client has since closed or reconnected.
        """
        with self._state_lock:
            if sock is None or self._sock is not sock:
                return False
            self._sockets_in_use.add(sock)
            return True

    def _release_socket(self, sock: socket.socket) -> None:
        """End one operation's use of sock and close it if it is no longer active.

        Args:
            sock: The socket the operation used. Only this socket is closed.
        """
        with self._state_lock:
            self._sockets_in_use.discard(sock)
            if self._sock is not sock:
                _retire_socket(sock, in_use=False)

    def _drop_socket(self, sock: socket.socket) -> None:
        """Detach sock from the client if it is still the active socket.

        The operation using sock closes it when it ends. A newer connection is
        never affected.

        Args:
            sock: The socket that failed.
        """
        with self._state_lock:
            if self._sock is not sock:
                return
            self._sock = None
        log.info("RCON connection closed.")

    def _authenticate(self, sock: socket.socket) -> None:
        """Send the password and read replies until the login result arrives.

        Args:
            sock: The socket for this login.

        Raises:
            RCONAuthError: If the server replies to the login with the failure ID.
            RCONConnectionError: If the login reply has an unexpected ID, or no
                login reply arrives within MAX_AUTH_PACKETS packets.
        """
        request_id = self._send_packet(sock, self.PACKET_AUTH, self.password)
        for _ in range(self.MAX_AUTH_PACKETS):
            resp_id, resp_type, _ = self._read_packet(sock)
            if resp_type != self.PACKET_AUTH_RESP:
                continue
            if resp_id == self.AUTH_FAIL_ID:
                log.error("RCON authentication failed — wrong password?")
                raise RCONAuthError("Authentication failed. Check your RCON password.")
            if resp_id == request_id:
                return
            log.error(f"Unexpected RCON login reply ID {resp_id} from {self.host}:{self.port}")
            raise RCONConnectionError("Unexpected reply to RCON login.")
        log.error(f"No RCON login reply from {self.host}:{self.port} in {self.MAX_AUTH_PACKETS} packets")
        raise RCONConnectionError("No RCON login reply from server.")

    def _next_id(self) -> int:
        """Return the next request id in a monotonically increasing cycle."""
        self._req_id = (self._req_id % 0x7FFFFFFF) + 1
        return self._req_id

    def _send_packet(self, sock: socket.socket, pkt_type: int, payload: str) -> int:
        """Encode and send one packet without reading any reply.

        Args:
            sock: The socket to write to.
            pkt_type: RCON packet type, such as PACKET_AUTH or PACKET_COMMAND.
            payload: Text body of the packet.

        Returns:
            The request ID placed in the packet.
        """
        req_id = self._next_id()
        encoded = payload.encode("utf-8")
        data = struct.pack("<ii", req_id, pkt_type) + encoded + b"\x00\x00"
        sock.sendall(struct.pack("<i", len(data)) + data)
        return req_id

    def _read_response(self, sock: socket.socket, request_id: int) -> str:
        """Read the packets of one command reply, up to the end marker.

        Packets with an unrelated ID are ignored. After the first packet with
        the request ID, one empty type 0 end marker is sent. The reply ends when
        a packet with the marker's ID arrives; its contents are discarded.

        Args:
            sock: The socket for this command.
            request_id: ID of the command packet that was sent.

        Returns:
            The reply text, decoded once from the joined payload bytes.

        Raises:
            RCONConnectionError: If a limit is exceeded or no end marker arrives
                within MAX_RESPONSE_PACKETS packets.
        """
        marker_id: int | None = None
        chunks: list[bytes] = []
        total_bytes = 0
        for _ in range(self.MAX_RESPONSE_PACKETS):
            resp_id, _, payload = self._read_packet(sock)
            if marker_id is not None and resp_id == marker_id:
                return b"".join(chunks).decode("utf-8", errors="replace")
            if resp_id != request_id:
                continue
            if marker_id is None:
                marker_id = self._send_packet(sock, self.PACKET_RESPONSE, "")
            total_bytes += len(payload)
            if total_bytes > self.MAX_RESPONSE_BYTES:
                raise RCONConnectionError(f"Server reply exceeds {self.MAX_RESPONSE_BYTES} bytes.")
            chunks.append(payload)
        raise RCONConnectionError(f"No end marker within {self.MAX_RESPONSE_PACKETS} reply packets.")

    def _read_packet(self, sock: socket.socket) -> tuple[int, int, bytes]:
        """Read one RCON packet and return its ID, type and raw payload bytes.

        Args:
            sock: The socket to read from.

        Returns:
            A tuple of (response_id, packet_type, payload_bytes).

        Raises:
            RCONConnectionError: If the packet length is outside the allowed range.
        """
        length = struct.unpack("<i", self._recv_exact(sock, 4))[0]
        if not self.MIN_PACKET_LENGTH <= length <= self.MAX_PACKET_LENGTH:
            raise RCONConnectionError(f"Invalid RCON packet length: {length}")

        body = self._recv_exact(sock, length)
        resp_id, resp_type = struct.unpack("<ii", body[:8])
        return resp_id, resp_type, body[8:-2]

    def _recv_exact(self, sock: socket.socket, byte_count: int) -> bytes:
        """Read exactly the requested number of bytes, preserving buffered data.

        Args:
            sock: The socket to read from.
            byte_count: Number of bytes to return.

        Returns:
            The requested bytes.

        Raises:
            RCONConnectionError: If the server closes the connection first.
        """
        while len(self._recv_buffer) < byte_count:
            chunk = sock.recv(byte_count - len(self._recv_buffer))
            if not chunk:
                raise RCONConnectionError("Connection closed by server.")
            self._recv_buffer.extend(chunk)

        data = bytes(self._recv_buffer[:byte_count])
        del self._recv_buffer[:byte_count]
        return data


def _retire_socket(sock: socket.socket, in_use: bool) -> None:
    """Shut a socket down, and close it too unless an operation is still using it.

    A socket that is in use is only shut down. The operation that holds it
    closes it when it ends, so the blocked read is woken and nothing closes the
    socket under it. Shutdown does not block. OS errors are ignored.

    Args:
        sock: The socket to retire.
        in_use: True if a login or command still holds the socket.
    """
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    if not in_use:
        with suppress(OSError):
            sock.close()
