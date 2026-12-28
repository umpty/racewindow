"""Decides what may be contacted, and how fast. Every connection asks here."""

import datetime
import ipaddress
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from racewindow.clean import clean
from racewindow.errors import StopError, UsageError
from racewindow.plan import Agreement, Target

SECONDS_BETWEEN_GROUPS = 1.0

type Resolve = Callable[[str, int], list[str]]


def resolve(host: str, port: int) -> list[str]:
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError, UnicodeError:
        raise StopError(f"the name {clean(host)} has no address") from None
    return list(dict.fromkeys(str(one[4][0]) for one in found))


def is_local(address: str) -> bool:
    """Only this machine itself. Another one in the same network belongs to somebody."""
    parsed = ipaddress.ip_address(address)
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
        parsed = parsed.ipv4_mapped
    return parsed.is_loopback


def allowed(
    target: Target, agreement: Agreement | None, today: datetime.date, find: Resolve = resolve
) -> list[str]:
    """The addresses that may be connected to. They are looked up here, and never again."""
    if agreement is not None:
        if agreement.host != target.host:
            raise UsageError(
                f"the agreement is for {clean(agreement.host)}, and the target is "
                f"{clean(target.host)}"
            )
        in_force(agreement, today)
    addresses = find(target.host, target.port)
    if agreement is None:
        for address in addresses:
            if not is_local(address):
                raise UsageError(
                    f"{clean(target.host)} is {address}, which is not this machine. The file "
                    "has to say who agreed: [agreement] with host, by and until"
                )
    if not addresses:
        raise StopError(f"the name {clean(target.host)} has no address")
    return addresses


def in_force(agreement: Agreement | None, today: datetime.date) -> None:
    if agreement is not None and today > agreement.until:
        raise UsageError(f"the agreement for {clean(agreement.host)} ended on {agreement.until}")


@dataclass
class Pace:
    """At most one group of requests a second, and slower when the server asks for it."""

    now: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    next: float = field(default=0.0)

    def wait(self) -> None:
        if (left := self.next - self.now()) > 0:
            self.sleep(left)

    def left(self, ago: float) -> None:
        """The last bytes of a group left this long ago: the next group goes a second after."""
        self.next = max(self.next, self.now() - ago + SECONDS_BETWEEN_GROUPS)

    def later(self, seconds: float) -> None:
        self.next = max(self.next, self.now() + seconds)
