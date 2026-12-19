"""Source-style RCON client used by Minecraft and Source servers."""

import logging
import socket
import struct
import threading

log = logging.getLogger("gooby_rcon")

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
        self._sock = None
        self._lock = threading.Lock()
        self._req_id = 1
        self._recv_buffer = bytearray()

    def connect(self) -> None:
        """Open the socket and authenticate with the server.

        Raises:
            RCONConnectionError: If the socket cannot be opened or the login reply is unexpected.
            RCONAuthError: If the server rejects the password.
            TimeoutError: If the server does not answer the login within the timeout.
        """
        log.info(f"Connecting to {self.host}:{self.port}")
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self._sock.settimeout(self.timeout)
        except OSError as exc:
            log.error(f"Connection failed: {exc}")
            raise RCONConnectionError(f"Cannot connect to {self.host}:{self.port} — {exc}") from exc

        try:
            self._authenticate()
        except BaseException:
            self.close()
            raise
        log.info("RCON authenticated successfully.")

    def close(self) -> None:
        """Close the active socket if it exists."""
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            finally:
                self._sock = None
        self._recv_buffer.clear()
        log.info("RCON connection closed.")

    @property
    def connected(self) -> bool:
        """Return whether the socket is currently open."""
        return self._sock is not None

    def command(self, cmd: str) -> str:
        """Send a command and return the server response string.

        Raises:
            RCONError: If the command is longer than MAX_COMMAND_BYTES. Nothing is sent.
            RCONConnectionError: If the connection fails or the reply breaks a protocol limit.
        """
        command_size = len(cmd.encode("utf-8"))
        if command_size > self.MAX_COMMAND_BYTES:
            raise RCONError(f"Command is {command_size} bytes; the limit is {self.MAX_COMMAND_BYTES}.")
        if not self.connected:
            raise RCONConnectionError("Not connected.")
        with self._lock:
            request_id = self._send_packet(self.PACKET_COMMAND, cmd)
            return self._read_response(request_id)

    def _authenticate(self) -> None:
        """Send the password and read replies until the login result arrives.

        Raises:
            RCONAuthError: If the server replies to the login with the failure ID.
            RCONConnectionError: If the login reply has an unexpected ID, or no
                login reply arrives within MAX_AUTH_PACKETS packets.
        """
        request_id = self._send_packet(self.PACKET_AUTH, self.password)
        for _ in range(self.MAX_AUTH_PACKETS):
            resp_id, resp_type, _ = self._read_packet()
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

    def _send_packet(self, pkt_type: int, payload: str) -> int:
        """Encode and send one packet without reading any reply.

        Args:
            pkt_type: RCON packet type, such as PACKET_AUTH or PACKET_COMMAND.
            payload: Text body of the packet.

        Returns:
            The request ID placed in the packet.
        """
        req_id = self._next_id()
        encoded = payload.encode("utf-8")
        data = struct.pack("<ii", req_id, pkt_type) + encoded + b"\x00\x00"
        self._sock.sendall(struct.pack("<i", len(data)) + data)
        return req_id

    def _read_response(self, request_id: int) -> str:
        """Read the packets of one command reply, up to the end marker.

        Packets with an unrelated ID are ignored. After the first packet with
        the request ID, one empty type 0 end marker is sent. The reply ends when
        a packet with the marker's ID arrives; its contents are discarded.

        Args:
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
            resp_id, _, payload = self._read_packet()
            if marker_id is not None and resp_id == marker_id:
                return b"".join(chunks).decode("utf-8", errors="replace")
            if resp_id != request_id:
                continue
            if marker_id is None:
                marker_id = self._send_packet(self.PACKET_RESPONSE, "")
            total_bytes += len(payload)
            if total_bytes > self.MAX_RESPONSE_BYTES:
                raise RCONConnectionError(f"Server reply exceeds {self.MAX_RESPONSE_BYTES} bytes.")
            chunks.append(payload)
        raise RCONConnectionError(f"No end marker within {self.MAX_RESPONSE_PACKETS} reply packets.")

    def _read_packet(self) -> tuple[int, int, bytes]:
        """Read one RCON packet and return its ID, type and raw payload bytes.

        Returns:
            A tuple of (response_id, packet_type, payload_bytes).

        Raises:
            RCONConnectionError: If the packet length is outside the allowed range.
        """
        length = struct.unpack("<i", self._recv_exact(4))[0]
        if not self.MIN_PACKET_LENGTH <= length <= self.MAX_PACKET_LENGTH:
            raise RCONConnectionError(f"Invalid RCON packet length: {length}")

        body = self._recv_exact(length)
        resp_id, resp_type = struct.unpack("<ii", body[:8])
        return resp_id, resp_type, body[8:-2]

    def _recv_exact(self, byte_count: int) -> bytes:
        """Read exactly the requested number of bytes, preserving buffered data."""
        while len(self._recv_buffer) < byte_count:
            chunk = self._sock.recv(byte_count - len(self._recv_buffer))
            if not chunk:
                raise RCONConnectionError("Connection closed by server.")
            self._recv_buffer.extend(chunk)

        data = bytes(self._recv_buffer[:byte_count])
        del self._recv_buffer[:byte_count]
        return data
