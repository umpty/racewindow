"""Sends requests so that they arrive together, and times what comes back.

Everything but the last bytes goes first. Then the last bytes of all requests go in one go. Over
HTTP/2 they are one write on one connection, over HTTP/1.1 one byte on a connection for each.
"""

import gc
import selectors
import ssl
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol

import h2.config
import h2.connection
import h2.events
import h2.exceptions
import h2.settings
import h11

from racewindow.errors import CaseError, StopError
from racewindow.plan import MOST_TOGETHER, Http, Target
from racewindow.wire import Wire, left, told

LARGEST_ANSWER = 1024 * 1024
LARGEST_HEAD = 64 * 1024
HELD_SECONDS = 0.1
CONNECT_SECONDS = 5.0
CLOSED = "the connection was closed before the answer was complete"
SLOW = "no complete answer in time"
LARGE = "the answer is larger than 1 MiB"
BROKEN_RULES = "the answer breaks the rules of HTTP"
RESET = "the server gave up the request"


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None


@dataclass(slots=True)
class Answer:
    """What came back for one request. Times are in nanoseconds of one clock."""

    released: int = 0
    arrived: int | None = None
    done: int | None = None
    status: int | None = None
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytearray = field(default_factory=bytearray)
    fault: str | None = None

    @property
    def is_over(self) -> bool:
        return self.done is not None or self.fault is not None

    @property
    def is_complete(self) -> bool:
        return self.done is not None and self.fault is None

    def fail(self, fault: str) -> None:
        if not self.is_over:
            self.fault = fault

    def add(self, data: bytes) -> None:
        self.body += data
        if len(self.body) > LARGEST_ANSWER:
            self.fail(LARGE)

    def header(self, name: str) -> list[str]:
        return [value for one, value in self.headers if one == name]

    @property
    def seconds(self) -> float:
        return ((self.done or self.released) - self.released) / 1e9


@dataclass(frozen=True, slots=True)
class Exchange:
    """A group of requests that left together."""

    answers: tuple[Answer, ...]
    spread: int
    """Nanoseconds between the first and the last of the held back bytes."""


class Channel(Protocol):
    """Requests on one connection."""

    wire: Wire

    def feed(self, data: bytes | None, now: int) -> bytes: ...
    def finish(self) -> None: ...

    @property
    def answers(self) -> Sequence[Answer]: ...


class One:
    """HTTP/1.1: one request on one connection."""

    def __init__(self, wire: Wire, request: Request, target: Target) -> None:
        self.wire = wire
        self.answer = Answer()
        self.rules = h11.Connection(h11.CLIENT, max_incomplete_event_size=LARGEST_HEAD)
        headers = [("host", target.authority), ("connection", "close"), *request.headers]
        if request.body is not None or request.method not in {"GET", "HEAD"}:
            headers.append(("content-length", str(len(request.body or b""))))
        parts = [
            self.rules.send(
                h11.Request(method=request.method, target=request.path, headers=headers)
            )
        ]
        if request.body:
            parts.append(self.rules.send(h11.Data(data=request.body)))
        parts.append(self.rules.send(h11.EndOfMessage()))
        whole = b"".join(part or b"" for part in parts)
        self.first, self.last = whole[:-1], whole[-1:]

    @property
    def answers(self) -> Sequence[Answer]:
        return (self.answer,)

    def feed(self, data: bytes | None, now: int) -> bytes:
        answer = self.answer
        if answer.arrived is None and data:
            answer.arrived = now
        try:
            self.rules.receive_data(data or b"")
            while not answer.is_over:
                event = self.rules.next_event()
                if event is h11.NEED_DATA or event is h11.PAUSED:
                    break
                if isinstance(event, h11.Response):
                    answer.status = event.status_code
                    answer.headers = [
                        (name.decode("latin-1"), value.decode("latin-1"))
                        for name, value in event.headers
                    ]
                elif isinstance(event, h11.Data):
                    answer.add(bytes(event.data))
                elif isinstance(event, h11.EndOfMessage):
                    answer.done = now
                elif isinstance(event, h11.ConnectionClosed):
                    answer.fail(CLOSED)
        except h11.RemoteProtocolError:
            answer.fail(CLOSED if data is None else BROKEN_RULES)
        if data is None:
            answer.fail(CLOSED)
        return b""

    def finish(self) -> None:
        """Some servers wait for the other side to close before they take the next connection."""
        self.wire.close()


class Two:
    """HTTP/2: all requests on one connection."""

    def __init__(self, wire: Wire, target: Target) -> None:
        self.wire = wire
        self.target = target
        self.streams: dict[int, Answer] = {}
        self.is_greeted = False
        self.rules = h2.connection.H2Connection(
            h2.config.H2Configuration(client_side=True, header_encoding="latin-1")
        )
        self.rules.local_settings.update({h2.settings.SettingCodes.ENABLE_PUSH: 0})
        self.rules.initiate_connection()

    @property
    def answers(self) -> Sequence[Answer]:
        return tuple(self.streams.values())

    def open(self, request: Request) -> int:
        """The number of a new request, of which only the head is ready to go."""
        stream = self.rules.get_next_available_stream_id()
        headers = [
            (":method", request.method),
            (":scheme", self.target.scheme),
            (":authority", self.target.authority),
            (":path", request.path),
            *request.headers,
        ]
        if request.body is not None:
            headers.append(("content-length", str(len(request.body))))
        self.streams[stream] = Answer()
        self.rules.send_headers(stream, headers)
        return stream

    def feed(self, data: bytes | None, now: int) -> bytes:
        if data is None:
            for answer in self.answers:
                answer.fail(CLOSED)
            return b""
        try:
            events = self.rules.receive_data(data)
        except h2.exceptions.ProtocolError:
            for answer in self.answers:
                answer.fail(BROKEN_RULES)
            return b""
        for event in events:
            self.take(event, now)
        return self.rules.data_to_send()

    def finish(self) -> None:
        pass

    def take(self, event: h2.events.Event, now: int) -> None:
        if isinstance(event, h2.events.RemoteSettingsChanged):
            self.is_greeted = True
        elif isinstance(event, h2.events.ConnectionTerminated):
            for stream, answer in self.streams.items():
                if event.last_stream_id is None or stream > event.last_stream_id:
                    answer.fail(RESET)
        answer = self.streams.get(getattr(event, "stream_id", None) or 0, Answer())
        if answer.is_over:
            return
        if isinstance(event, h2.events.ResponseReceived):
            answer.arrived = now
            headers = [(str(name), str(value)) for name, value in event.headers]
            status = dict(headers).get(":status", "")
            answer.status = int(status) if status.isdecimal() else None
            answer.headers = headers
        elif isinstance(event, h2.events.DataReceived):
            answer.add(event.data)
            if event.flow_controlled_length:
                with suppress(h2.exceptions.StreamClosedError):
                    self.rules.acknowledge_received_data(
                        event.flow_controlled_length, event.stream_id
                    )
        elif isinstance(event, h2.events.StreamEnded):
            answer.done = now
        elif isinstance(event, h2.events.StreamReset):
            answer.fail(RESET)


def pump(
    channels: Sequence[Channel], deadline: float, until: Callable[[], bool] = lambda: False
) -> None:
    """Reads what comes in on all connections, until something is so or it is too late."""
    with selectors.DefaultSelector() as selector:
        for channel in channels:
            if not all(answer.is_over for answer in channel.answers) or not channel.answers:
                selector.register(channel.wire, selectors.EVENT_READ, channel)
        while selector.get_map() and not until():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                return
            ready = selector.select(seconds)
            now = time.perf_counter_ns()
            for key, _ in ready:
                channel = key.data
                try:
                    data = channel.wire.read()
                    if reply := channel.feed(data, now) if data != b"" else b"":
                        channel.wire.send(channel.wire.pack(reply), deadline)
                except OSError:
                    data = None
                    channel.feed(None, now)
                if data is None or (
                    channel.answers and all(answer.is_over for answer in channel.answers)
                ):
                    selector.unregister(channel.wire)
                    channel.finish()


class Client:
    """Sends requests to one address that was checked, and to nothing else."""

    def __init__(
        self,
        target: Target,
        addresses: Sequence[str],
        http: Http,
        tls: ssl.SSLContext | None,
        timeout: float,
    ) -> None:
        self.target = target
        self.addresses = list(addresses)
        self.http = http
        self.tls = tls
        self.timeout = timeout

    def start(self) -> None:
        """Finds the address that listens and the version of HTTP. Sends no request."""
        if self.tls is not None:
            offers = {Http.ONE: ["http/1.1"], Http.TWO: ["h2"], Http.AUTO: ["h2", "http/1.1"]}
            self.tls.set_alpn_protocols(offers[self.http])
        problem = "it has no address"
        for address in self.addresses:
            self.addresses = [address]
            try:
                wire = self.connect(time.monotonic() + CONNECT_SECONDS)
            except OSError as error:
                problem = told(error)
                continue
            wire.close()
            has_two = wire.protocol == "h2" if self.tls else self.http is Http.TWO
            if self.http is Http.TWO and not has_two:
                raise StopError(f"{self.target} does not offer HTTP/2, and the file asks for it")
            self.http = Http.TWO if has_two else Http.ONE
            if self.tls is not None:
                self.tls.set_alpn_protocols(["h2" if has_two else "http/1.1"])
            return
        raise StopError(f"cannot connect to {self.target}: {problem}")

    @property
    def address(self) -> str:
        return self.addresses[0]

    def connect(self, deadline: float) -> Wire:
        return Wire.open((self.address, self.target.port), self.tls, self.target.host, deadline)

    def one(self, request: Request) -> Answer:
        """Sends one request in one piece."""
        try:
            return self.group([request], held=0).answers[0]
        except OSError as error:
            raise CaseError(told(error)) from None

    def together(self, requests: Sequence[Request]) -> Exchange:
        """Sends a group that arrives together."""
        gc.collect()
        gc.disable()
        try:
            return self.group(requests, held=HELD_SECONDS)
        except OSError as error:
            raise CaseError(told(error)) from None
        finally:
            gc.enable()

    def group(self, requests: Sequence[Request], held: float) -> Exchange:
        try:
            if self.http is Http.TWO:
                return self.over_two(requests, held)
            return self.over_one(requests, held)
        except h11.LocalProtocolError, h2.exceptions.ProtocolError:
            raise CaseError("a value that was filled in cannot go into a request") from None

    def over_one(self, requests: Sequence[Request], held: float) -> Exchange:
        channels: list[One] = []
        try:
            deadline = time.monotonic() + CONNECT_SECONDS
            for request in requests:
                try:
                    channels.append(One(self.connect(deadline), request, self.target))
                except TimeoutError:
                    if not channels:
                        raise
                    raise CaseError(
                        f"the server took only {len(channels)} of {len(requests)} connections "
                        "at the same time"
                    ) from None
            deadline = time.monotonic() + self.timeout + held
            for one in channels:
                one.wire.send(one.wire.pack(one.first), deadline)
            self.hold(channels, held)
            packed = [(one, one.wire.pack(one.last)) for one in channels]
            started = time.perf_counter_ns()
            for one, last in packed:
                try:
                    one.wire.send_now(last)
                except OSError:
                    one.answer.fail(CLOSED)
                one.answer.released = time.perf_counter_ns()
            spread = time.perf_counter_ns() - started
            return self.collect(channels, spread)
        finally:
            for one in channels:
                one.wire.close()

    def over_two(self, requests: Sequence[Request], held: float) -> Exchange:
        deadline = time.monotonic() + CONNECT_SECONDS
        two = Two(self.connect(deadline), self.target)
        try:
            two.wire.send(two.wire.pack(two.rules.data_to_send()), deadline)
            two.feed(two.wire.waiting(), time.perf_counter_ns())
            pump([two], deadline, lambda: two.is_greeted)
            if not two.is_greeted:
                raise CaseError("the server does not speak HTTP/2")
            if two.rules.remote_settings.max_concurrent_streams < len(requests):
                raise CaseError(
                    "the server allows only "
                    f"{two.rules.remote_settings.max_concurrent_streams} requests at the same "
                    "time on a connection: lower times, or set http to '1.1'"
                )
            deadline = time.monotonic() + self.timeout + held
            streams = [(two.open(request), request.body or b"") for request in requests]
            for stream, body in streams:
                self.upload(two, stream, body[:-1], deadline)
            two.wire.send(two.wire.pack(two.rules.data_to_send()), deadline)
            self.hold([two], held)
            for stream, body in streams:
                if not two.streams[stream].is_over:
                    two.rules.send_data(stream, body[-1:], end_stream=True)
            packed = two.wire.pack(two.rules.data_to_send())
            started = time.perf_counter_ns()
            two.wire.send(packed, deadline)
            ended = time.perf_counter_ns()
            for answer in two.answers:
                answer.released = ended
            return self.collect([two], ended - started)
        finally:
            two.wire.close()

    def upload(self, two: Two, stream: int, body: bytes, deadline: float) -> None:
        """Sends a body as the server makes room, and keeps room for the last byte of each."""
        while body:
            room = min(
                two.rules.local_flow_control_window(stream) - MOST_TOGETHER,
                two.rules.max_outbound_frame_size,
            )
            if room > 0:
                two.rules.send_data(stream, body[:room])
                body = body[room:]
                continue
            two.wire.send(two.wire.pack(two.rules.data_to_send()), deadline)
            pump(
                [two],
                deadline,
                lambda: (
                    two.rules.local_flow_control_window(stream) > MOST_TOGETHER
                    or two.streams[stream].is_over
                ),
            )
            if two.streams[stream].is_over or left(deadline) <= 0:
                return

    def hold(self, channels: Sequence[Channel], seconds: float) -> None:
        """Gives everything the time to arrive, except for the last bytes."""
        if seconds:
            pump(channels, time.monotonic() + seconds)

    def collect(self, channels: Sequence[Channel], spread: int) -> Exchange:
        pump(channels, time.monotonic() + self.timeout)
        answers = tuple(answer for channel in channels for answer in channel.answers)
        for answer in answers:
            answer.fail(SLOW)
        return Exchange(answers, spread)
