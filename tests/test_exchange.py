"""Servers that break the rules of HTTP/2, and answers that end halfway."""

import socket
import ssl
import time
from collections.abc import Callable
from pathlib import Path

import h2.config
import h2.connection
import h2.events
import pytest
from tests.servers import listen, raw, serve, serve_two, shop_in

from racewindow.errors import CaseError, StopError
from racewindow.exchange import CLOSED, RESET, SLOW, Client, Request
from racewindow.plan import Http, Target

PLAIN = Request("POST", "/new", (), b"a=1")

type Reaction = Callable[[h2.connection.H2Connection, int], None]


def client(port: int, http: Http = Http.TWO, timeout: float = 0.5) -> Client:
    made = Client(Target("http", "127.0.0.1", port, ""), ["127.0.0.1"], http, None, timeout)
    made.start()
    return made


def speaks(react: Reaction) -> Callable[[socket.socket], None]:
    def script(connection: socket.socket) -> None:
        rules = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False))
        rules.initiate_connection()
        connection.sendall(rules.data_to_send())
        while data := connection.recv(65536):
            for event in rules.receive_data(data):
                if isinstance(event, h2.events.StreamEnded):
                    react(rules, event.stream_id)
            connection.sendall(rules.data_to_send())

    return script


def nothing(_: h2.connection.H2Connection, __: int) -> None:
    pass


def reset(rules: h2.connection.H2Connection, stream: int) -> None:
    rules.reset_stream(stream)


def leave(rules: h2.connection.H2Connection, stream: int) -> None:
    if stream == 1:
        rules.send_headers(stream, [(":status", "200")], end_stream=True)
        rules.close_connection(last_stream_id=1)


def half(rules: h2.connection.H2Connection, stream: int) -> None:
    rules.send_headers(stream, [(":status", "200")])


@pytest.mark.parametrize(
    ("react", "faults"),
    [(nothing, {SLOW}), (half, {SLOW}), (reset, {RESET}), (leave, {None, RESET})],
)
def test_requests_that_are_given_up(react: Reaction, faults: set[str | None]) -> None:
    with listen(speaks(react)) as port:
        found = client(port).together([PLAIN] * 3)
    assert {one.fault for one in found.answers} == faults


def test_a_server_without_http_2() -> None:
    with listen(raw(b"HTTP/1.1 400 No\r\nConnection: close\r\n\r\n")) as port:
        started = time.monotonic()
        with pytest.raises(CaseError, match="does not speak HTTP/2"):
            client(port).together([PLAIN] * 3)
        assert time.monotonic() - started < 30


def test_garbage_after_the_greeting() -> None:
    def script(connection: socket.socket) -> None:
        rules = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False))
        rules.initiate_connection()
        connection.sendall(rules.data_to_send())
        time.sleep(0.3)
        connection.sendall(b"\x00\x00\x01\x09" * 50)
        connection.recv(65536)

    with listen(script) as port:
        found = client(port).together([PLAIN] * 3)
    assert not any(one.is_complete for one in found.answers)


def test_a_connection_that_closes_halfway() -> None:
    def script(connection: socket.socket) -> None:
        connection.recv(65536)
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nab")

    with listen(script) as port:
        found = client(port, Http.ONE).together([PLAIN] * 2)
    assert {one.fault for one in found.answers} == {CLOSED}


@pytest.mark.parametrize("is_two", [False, True])
def test_the_ends_leave_together_and_not_before(is_two: bool, tmp_path: Path) -> None:
    """No request is complete at the server until every request was sent but for its end."""
    shop = shop_in(tmp_path, pause=0)
    began: list[int] = []
    answer = shop.answer

    def note(method: str, target: str, body: bytes) -> object:
        began.append(time.perf_counter_ns())
        return answer(method, target, body)

    shop.answer = note  # type: ignore[assignment, method-assign]  # the same, with the time
    with serve_two(shop) if is_two else serve(shop) as served:
        http = Http.TWO if is_two else Http.ONE
        started = time.perf_counter_ns()
        found = client(served.port, http, timeout=30).together([PLAIN] * 30)
    assert all(one.is_complete for one in found.answers)
    assert len(began) == 30
    assert min(began) - started > 90_000_000
    if is_two:
        assert min(began) > min(one.released for one in found.answers) - found.spread


def test_a_large_body_over_a_slow_line(tmp_path: Path) -> None:
    with serve(shop_in(tmp_path, pause=0)) as served:
        request = Request("POST", "/new", (), b"a" * 200_000)
        found = client(served.port, Http.ONE, timeout=30).together([request] * 5)
    assert {one.status for one in found.answers} == {200}


def test_no_address_that_listens() -> None:
    with listen(raw(b"")) as port:
        pass
    with pytest.raises(StopError, match="nothing listens there"):
        client(port)


def test_takes_the_address_that_listens(tmp_path: Path) -> None:
    with serve(shop_in(tmp_path, pause=0)) as served:
        target = Target("http", "localhost", served.port, "")
        made = Client(target, ["::1", "127.0.0.1"], Http.ONE, None, 30)
        made.start()
        assert made.address == "127.0.0.1"


def test_a_server_that_does_not_encrypt() -> None:
    with listen(raw(b"HTTP/1.1 400 No\r\n\r\n")) as port:
        target = Target("https", "127.0.0.1", port, "")
        made = Client(target, ["127.0.0.1"], Http.AUTO, ssl.create_default_context(), 1)
        with pytest.raises(StopError, match="cannot connect"):
            made.start()
