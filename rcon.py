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
        """Send a command and return the server response string."""
        if not self.connected:
            raise RCONConnectionError("Not connected.")
        with self._lock:
            self._send_packet(self.PACKET_COMMAND, cmd)
            _, _, payload = self._recv()
            return payload

    def _authenticate(self) -> None:
        """Send the password and read replies until the login result arrives.

        Raises:
            RCONAuthError: If the server replies to the login with the failure ID.
            RCONConnectionError: If the login reply has an unexpected ID, or no
                login reply arrives within MAX_AUTH_PACKETS packets.
        """
        request_id = self._send_packet(self.PACKET_AUTH, self.password)
        for _ in range(self.MAX_AUTH_PACKETS):
            resp_id, resp_type, _ = self._recv()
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

    def _recv(self):
        """Read one Source RCON packet or a fragmented multi-packet response."""
        packets: list[tuple[int, int, str]] = []

        while True:
            raw_len = self._recv_exact(4)
            length = struct.unpack("<i", raw_len)[0]
            if length < 10:
                raise RCONConnectionError(f"Invalid RCON packet length: {length}")

            body = self._recv_exact(length)
            resp_id, resp_type = struct.unpack("<ii", body[:8])
            payload = body[8:-2].decode("utf-8", errors="replace")
            packets.append((resp_id, resp_type, payload))

            if length < 4096:
                break

        if len(packets) == 1:
            return packets[0]

        resp_id, resp_type, _ = packets[0]
        combined_payload = "".join(packet_payload for _, _, packet_payload in packets)
        return resp_id, resp_type, combined_payload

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
