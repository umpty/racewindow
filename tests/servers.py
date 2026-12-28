"""Servers for the tests: HTTP/1.1 and HTTP/2, with and without encryption, and awkward ones."""

import socket
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from http.server import HTTPServer
from pathlib import Path

import h2.config
import h2.connection
import h2.events
import h2.exceptions
import h2.settings
from tests.shop import OneAtATime, Shop, Sqlite, Together, handler

type Script = Callable[[socket.socket], None]


@dataclass
class Served:
    port: int
    shop: Shop
    connections: list[int] = field(default_factory=list)

    @property
    def target(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def shop_in(directory: Path, *, pause: float = 0.05, tells_times: bool = False) -> Shop:
    path = str(directory / "shop.db")
    shop = Shop(lambda: Sqlite(path), pause, tells_times)
    shop.make()
    return shop


@contextmanager
def running(server: HTTPServer, tls: ssl.SSLContext | None = None) -> Iterator[int]:
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def serve(
    shop: Shop, *, is_one: bool = False, tls: ssl.SSLContext | None = None
) -> Iterator[Served]:
    kind = OneAtATime if is_one else Together
    with running(kind(("127.0.0.1", 0), handler(shop)), tls) as port:
        yield Served(port, shop)


@contextmanager
def listen(script: Script) -> Iterator[int]:
    """Gives every connection to the script, each on its own thread."""
    with socket.create_server(("127.0.0.1", 0), backlog=128) as listener:

        def accept() -> None:
            while True:
                try:
                    connection, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=attend, args=(connection,), daemon=True).start()

        def attend(connection: socket.socket) -> None:
            with connection, suppress(OSError):
                script(connection)

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1]
        finally:
            with suppress(OSError):
                listener.shutdown(socket.SHUT_RDWR)
            listener.close()
            thread.join(5)


def raw(answer: bytes) -> Script:
    """Sends these bytes as soon as a whole request with an empty line has come."""

    def script(connection: socket.socket) -> None:
        got = b""
        while b"\r\n\r\n" not in got:
            if not (data := connection.recv(65536)):
                return
            got += data
        connection.sendall(answer)

    return script


def changing(extra: bytes = b"", *, slow_down_after: int | None = None) -> Script:
    """A POST counts, POST /new starts again, a GET tells the count: something changes.

    After that many requests every POST is told to wait an hour.
    """
    posts: list[int] = []
    calls: list[int] = []

    def script(connection: socket.socket) -> None:
        got = b""
        while b"\r\n\r\n" not in got:
            if not (data := connection.recv(65536)):
                return
            got += data
        calls.append(1)
        if got.startswith(b"POST /new"):
            posts.clear()
        elif got.startswith(b"POST"):
            posts.append(1)
        body = b'{"n": %d}' % len(posts)
        status = b"200 OK"
        if got.startswith(b"POST /new"):
            pass
        elif got.startswith(b"POST") and slow_down_after and len(calls) > slow_down_after:
            status = b"429 Slow\r\nRetry-After: 3600"
        head = b"HTTP/1.1 %b\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
        connection.sendall(head % (status, len(body)) + extra + b"\r\n" + body)

    return script


@dataclass
class Speaker:
    """One HTTP/2 connection of a shop. Every request gets its own thread."""

    connection: socket.socket
    shop: Shop
    most: int
    window: int
    lock: threading.Lock = field(default_factory=threading.Lock)
    parts: dict[int, tuple[str, str, bytearray]] = field(default_factory=dict)

    def run(self) -> None:
        self.rules = h2.connection.H2Connection(
            h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
        )
        self.rules.local_settings = h2.settings.Settings(
            client=False,
            initial_values={
                h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: self.most,
                h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: self.window,
            },
        )
        self.rules.initiate_connection()
        self.flush()
        while data := self.connection.recv(65536):
            with self.lock:
                events = self.rules.receive_data(data)
                for event in events:
                    self.take(event)
                self.flush()

    def flush(self) -> None:
        self.connection.sendall(self.rules.data_to_send())

    def take(self, event: h2.events.Event) -> None:
        if isinstance(event, h2.events.RequestReceived):
            named = {str(name): str(value) for name, value in event.headers}
            self.parts[event.stream_id] = (named[":method"], named[":path"], bytearray())
        elif isinstance(event, h2.events.DataReceived):
            self.parts[event.stream_id][2].extend(event.data)
            self.rules.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
        elif isinstance(event, h2.events.StreamEnded):
            threading.Thread(target=self.answer, args=(event.stream_id,), daemon=True).start()

    def answer(self, stream: int) -> None:
        method, path, body = self.parts[stream]
        found = self.shop.answer(method, path, bytes(body))
        headers = [(name.lower(), value) for name, value in found.headers]
        with self.lock, suppress(OSError, h2.exceptions.ProtocolError):
            self.rules.send_headers(stream, [(":status", str(found.status)), *headers])
            self.rules.send_data(stream, found.body, end_stream=True)
            self.flush()


@contextmanager
def serve_two(
    shop: Shop, *, tls: ssl.SSLContext | None = None, most: int = 100, window: int = 65535
) -> Iterator[Served]:
    def script(connection: socket.socket) -> None:
        if tls is None:
            Speaker(connection, shop, most, window).run()
            return
        with tls.wrap_socket(connection, server_side=True) as encrypted:
            Speaker(encrypted, shop, most, window).run()

    with listen(script) as port:
        yield Served(port, shop)
