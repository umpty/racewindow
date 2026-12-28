"""One connection, with or without encryption. It hands over bytes and tells when they came."""

import socket
import ssl
import time
from typing import Self

from racewindow.errors import UsageError

CHUNK = 64 * 1024


class Wire:
    def __init__(self, connection: socket.socket, context: ssl.SSLContext | None, name: str):
        self.socket = connection
        self.incoming = ssl.MemoryBIO()
        self.outgoing = ssl.MemoryBIO()
        self.tls = (
            context.wrap_bio(self.incoming, self.outgoing, server_hostname=name)
            if context
            else None
        )

    @classmethod
    def open(
        cls,
        address: tuple[str, int],
        context: ssl.SSLContext | None,
        name: str,
        deadline: float,
    ) -> Self:
        connection = socket.create_connection(address, timeout=left(deadline))
        try:
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            wire = cls(connection, context, name)
            wire.greet(deadline)
            connection.setblocking(False)
        except BaseException:
            connection.close()
            raise
        return wire

    def greet(self, deadline: float) -> None:
        while self.tls is not None:
            try:
                self.tls.do_handshake()
            except ssl.SSLWantReadError:
                self.socket.settimeout(left(deadline))
                self.socket.sendall(self.outgoing.read())
                if data := self.socket.recv(CHUNK):
                    self.incoming.write(data)
                else:
                    raise ConnectionResetError from None
            else:
                self.socket.sendall(self.outgoing.read())
                return

    @property
    def protocol(self) -> str | None:
        return self.tls.selected_alpn_protocol() if self.tls else None

    def fileno(self) -> int:
        return self.socket.fileno()

    def pack(self, data: bytes) -> bytes:
        """The bytes as they go over the line."""
        if self.tls is None:
            return data
        self.tls.write(data)
        return self.outgoing.read()

    def send(self, packed: bytes, deadline: float) -> None:
        """Sends everything, also when the other side reads slowly."""
        self.socket.settimeout(left(deadline))
        try:
            self.socket.sendall(packed)
        finally:
            self.socket.setblocking(False)

    def send_now(self, packed: bytes) -> None:
        """One call without waiting, for the moment that counts."""
        if self.socket.send(packed) != len(packed):
            raise BlockingIOError

    def read(self) -> bytes | None:
        """What came in. Nothing at all means that the other side is done."""
        try:
            data = self.socket.recv(CHUNK)
        except BlockingIOError, InterruptedError:
            return b""
        if self.tls is None:
            return data or None
        if not data:
            return None
        self.incoming.write(data)
        return self.opened()

    def waiting(self) -> bytes:
        """What came along with the last bytes of the greeting."""
        return self.opened() or b"" if self.tls else b""

    def opened(self) -> bytes | None:
        parts: list[bytes] = []
        try:
            while self.tls and (part := self.tls.read(CHUNK)):
                parts.append(part)
        except ssl.SSLWantReadError:
            pass
        except ssl.SSLZeroReturnError:
            if not parts:
                return None
        return b"".join(parts)

    def close(self) -> None:
        self.socket.close()


def left(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def told(error: OSError) -> str:
    """What went wrong with a connection, without a word of what the other side sent."""
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"the certificate is refused: {error.verify_message}"
    if isinstance(error, ssl.SSLError):
        return "there is no encrypted connection possible"
    if isinstance(error, TimeoutError):
        return "it took too long"
    if isinstance(error, ConnectionRefusedError):
        return "nothing listens there"
    if isinstance(error, ConnectionResetError | BrokenPipeError):
        return "the connection was closed"
    return error.strerror or "the connection failed"


def context(ca: str | None) -> ssl.SSLContext:
    """Certificates are always checked. The file can name one more authority."""
    made = ssl.create_default_context()
    if ca is not None:
        try:
            made.load_verify_locations(cafile=ca)
        except (OSError, ValueError) as error:
            problem = getattr(error, "strerror", None) or "no certificate"
            raise UsageError(f"ca cannot be read: {problem}") from None
    return made
