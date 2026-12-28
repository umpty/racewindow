"""Reads the file with the cases. Everything in it is checked before the first request."""

import datetime
import difflib
import re
import tomllib
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from urllib.parse import urlsplit

from racewindow.clean import clean
from racewindow.errors import UsageError
from racewindow.expect import Expectation, Path, read, read_path
from racewindow.fill import ENVIRONMENT, GIVEN, NAME, NUMBER, Tree, places

MOST_TOGETHER = 30
MOST_ROUNDS = 1000
MOST_STEPS = 10
LARGEST_BODY = 16 * 1024
LONGEST_AGREEMENT = datetime.timedelta(days=366)
DEFAULT_ROUNDS = 50
DEFAULT_TIMEOUT = 10.0
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
REQUEST = re.compile(r"(?P<method>[A-Z]+) (?P<path>/[!-~]*)", re.ASCII)
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", re.ASCII)
HEADER_VALUE = re.compile(r"[ -~]*", re.ASCII)
HOST = re.compile(r"[a-z0-9_]([a-z0-9_.-]*[a-z0-9])?|[0-9a-f:.]*:[0-9a-f:.]*", re.ASCII)
CASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", re.ASCII)
OURS = frozenset(
    {"host", "connection", "content-length", "transfer-encoding", "upgrade", "expect", "te"}
    | {"keep-alive", "proxy-connection", "http2-settings", "trailer"}
)
STEP_KEYS = frozenset({"request", "headers", "body", "json", "status"})
TOP_KEYS = frozenset(
    {"target", "http", "ca", "timeout", "rounds", "headers", "agreement", "probe", "case"}
)
FORM_TYPE = "application/x-www-form-urlencoded"
JSON_TYPE = "application/json"


class Http(StrEnum):
    AUTO = "auto"
    ONE = "1.1"
    TWO = "2"


class Source(StrEnum):
    FIELD = "field"
    COOKIE = "cookie"
    HEADER = "header"


@dataclass(frozen=True, slots=True)
class Target:
    scheme: str
    host: str
    port: int
    base: str

    @property
    def is_encrypted(self) -> bool:
        return self.scheme == "https"

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        usual = 443 if self.is_encrypted else 80
        return host if self.port == usual else f"{host}:{self.port}"

    def __str__(self) -> str:
        return f"{self.scheme}://{self.authority}"


@dataclass(frozen=True, slots=True)
class Agreement:
    """Who allowed the test of a host that is not this machine, and until when."""

    host: str
    by: str
    until: datetime.date


@dataclass(frozen=True, slots=True)
class Save:
    name: str
    source: Source
    key: str
    path: Path | None = None


@dataclass(frozen=True, slots=True)
class Step:
    method: str
    path: str
    headers: tuple[tuple[str, str], ...]
    body: str | Tree | None
    statuses: frozenset[int] | None

    @property
    def shown(self) -> str:
        """Without the query, which can hold a token."""
        path, query, _ = self.path.partition("?")
        return clean(f"{self.method} {path}{'?...' if query else ''}")

    def accepts(self, status: int | None) -> bool:
        if status is None:
            return False
        return status in self.statuses if self.statuses is not None else 200 <= status < 300  # noqa: PLR2004 - all of 2xx

    @property
    def names(self) -> set[str]:
        found = places(self.path)
        for _, value in self.headers:
            found |= places(value)
        if isinstance(self.body, Tree):
            found |= self.body.places()
        elif self.body is not None:
            found |= places(self.body)
        return found


@dataclass(frozen=True, slots=True)
class Before(Step):
    saves: tuple[Save, ...]
    is_for_each: bool


@dataclass(frozen=True, slots=True)
class Racer(Step):
    times: int
    refusals: frozenset[int] | None = None
    """How the rule under test refuses. Nothing named means that nobody said."""


@dataclass(frozen=True, slots=True)
class After(Step):
    expectation: Expectation
    wait: float


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    before: tuple[Before, ...]
    race: tuple[Racer, ...]
    after: tuple[After, ...]
    probe: Step | None

    @property
    def together(self) -> int:
        return sum(one.times for one in self.race)


@dataclass(frozen=True, slots=True)
class Plan:
    target: Target
    http: Http
    ca: str | None
    timeout: float
    rounds: int
    agreement: Agreement | None
    cases: tuple[Case, ...]


class Table:
    """One table of the file, which knows its place for messages."""

    def __init__(self, content: object, where: str, allowed: Collection[str]) -> None:
        if not isinstance(content, dict):
            raise UsageError(f"{where or 'the file'} has to be a table")
        self.content: dict[str, object] = content
        self.where = where
        for name in self.content:
            if name not in allowed:
                near = difflib.get_close_matches(name, allowed, 1)
                hint = f", did you mean {near[0]}" if near else ""
                raise self.wrong(name, f"is unknown{hint}")

    def wrong(self, name: str, problem: str) -> UsageError:
        place = f"{self.where}.{name}" if self.where else name
        return UsageError(f"{clean(place)} {problem}")

    def get(self, name: str) -> object:
        return self.content.get(name)

    def text(self, name: str) -> str | None:
        value = self.get(name)
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise self.wrong(name, "has to be a text")
        return value

    def needed(self, name: str) -> str:
        value = self.text(name)
        if value is None:
            raise self.wrong(name, "is missing")
        return value

    def number(self, name: str, low: float, high: float, default: float) -> float:
        value = self.content.get(name, default)
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float | Decimal)
            or not low <= value <= high
        ):
            raise self.wrong(name, f"has to be a number from {low:g} to {high:g}")
        return float(value)

    def count(self, name: str, low: int, high: int, default: int) -> int:
        value = self.content.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise self.wrong(name, f"has to be a whole number from {low} to {high}")
        return value

    def flag(self, name: str) -> bool:
        value = self.content.get(name, False)
        if not isinstance(value, bool):
            raise self.wrong(name, "has to be true or false")
        return value


def headers(table: Table) -> dict[str, str]:
    given = table.get("headers")
    if given is None:
        return {}
    if not isinstance(given, dict):
        raise table.wrong("headers", "has to be a table")
    found: dict[str, str] = {}
    for name, value in given.items():
        if not HEADER_NAME.fullmatch(name):
            raise table.wrong("headers", f"has a name that no header can have: {clean(name)}")
        if name.lower() in OURS:
            raise table.wrong(f"headers.{name}", "is set by racewindow itself")
        if not isinstance(value, str) or not HEADER_VALUE.fullmatch(value):
            raise table.wrong(f"headers.{name}", "has to be a text of plain ASCII on one line")
        if name.lower() in found:
            raise table.wrong(f"headers.{name}", "is there twice")
        found[name.lower()] = value
    return found


def statuses(table: Table, key: str = "status") -> frozenset[int] | None:
    given = table.get(key)
    if given is None:
        return None
    listed = given if isinstance(given, list) else [given]
    found = {one for one in listed if type(one) is int and one in range(200, 600)}
    if not found or len(found) != len(listed):
        raise table.wrong(key, "has to be a status such as 302, or a list of them")
    return frozenset(found)


type Parts = tuple[str, str, tuple[tuple[str, str], ...], str | Tree | None, frozenset[int] | None]


def step(table: Table, target: Target, common: Mapping[str, str]) -> Parts:
    """The parts that every request has."""
    text = table.needed("request")
    whole = REQUEST.fullmatch(text)
    if whole is None or whole["method"] not in METHODS:
        raise table.wrong(
            "request",
            f"has to be one of {', '.join(METHODS)} and a path on the target, "
            "such as 'POST /cart/coupon'",
        )
    if "#" in whole["path"]:
        raise table.wrong("request", "has a # in it, which is never sent: write %23")
    body = table.get("body")
    if body is not None and (not isinstance(body, str) or "json" in table.content):
        raise table.wrong("body", "has to be a text, and not next to json")
    named = {**common, **headers(table)}
    content: str | Tree | None = body
    if "json" in table.content:
        content = Tree(table.get("json"))
        if not is_json(content.content):
            raise table.wrong("json", "has a date or a number in it that JSON does not know")
        named.setdefault("content-type", JSON_TYPE)
    elif body is not None:
        named.setdefault("content-type", FORM_TYPE)
    return (
        whole["method"],
        target.base + whole["path"],
        tuple(named.items()),
        content,
        statuses(table),
    )


def is_json(content: object) -> bool:
    if isinstance(content, dict):
        return all(is_json(one) for one in content.values())
    if isinstance(content, list):
        return all(is_json(one) for one in content)
    if isinstance(content, Decimal):
        return content.is_finite()
    return isinstance(content, str | int)


def save(table: Table, name: str, source: str) -> Save:
    if not NAME.fullmatch(name) or name in GIVEN:
        raise table.wrong("save", f"cannot use the name {clean(name)}")
    prefix, _, key = source.partition(":")
    if key and prefix in {Source.COOKIE, Source.HEADER}:
        return Save(name, Source(prefix), key.strip())
    return Save(name, Source.FIELD, source, read_path(source))


def saves(table: Table) -> tuple[Save, ...]:
    given = table.get("save")
    if given is None:
        return ()
    if isinstance(given, str):
        given = [given]
    if isinstance(given, list):
        given = {str(one): one for one in given}
    if not isinstance(given, dict) or not all(isinstance(one, str) for one in given.values()):
        raise table.wrong("save", "has to be a name, a list of names or a table of names")
    return tuple(save(table, name, str(source)) for name, source in given.items())


def listed(table: Table, name: str) -> list[tuple[object, str]]:
    """One table, or a list of them."""
    given = table.get(name)
    place = f"{table.where}.{name}"
    if not isinstance(given, list):
        return [(given, place)] if given is not None else []
    if len(given) > MOST_STEPS:
        raise table.wrong(name, f"has more than {MOST_STEPS} requests")
    return [(one, f"{place}[{index}]") for index, one in enumerate(given)]


def known(place: str, names: set[str], allowed: Collection[str], late: Collection[str]) -> None:
    """Every name between braces has to have a value at that moment."""
    for name in sorted(names):
        if name.startswith(ENVIRONMENT) or name in allowed:
            continue
        if name in late:
            raise UsageError(f"{place} uses {{{name}}}, which every racing request has its own of")
        raise UsageError(f"{place} uses {{{name}}}, which is not saved before it")


def read_case(name: str, content: object, top: Table, target: Target) -> Case:
    where = f"case.{name}"
    if not CASE_NAME.fullmatch(name):
        raise UsageError(f"the name of case {clean(name)!r} has to be letters, digits, . _ and -")
    table = Table(content, where, {"before", "race", "after", "headers", "probe"})
    common = {**headers(top), **headers(table)}
    shared = {"unique"}
    own: set[str] = set()

    before: list[Before] = []
    for one, place in listed(table, "before"):
        inner = Table(one, place, STEP_KEYS | {"save", "each"})
        made = Before(*step(inner, target, common), saves(inner), inner.flag("each"))
        usable = shared | own | {NUMBER} if made.is_for_each else shared
        known(place, made.names, usable, own | {NUMBER})
        (own if made.is_for_each else shared).update(each.name for each in made.saves)
        if clash := sorted(shared & own):
            raise UsageError(f"{place} saves {clash[0]} both once and for each request")
        before.append(made)

    race: list[Racer] = []
    for one, place in listed(table, "race"):
        inner = Table(one, place, STEP_KEYS | {"times", "refused"})
        racer = Racer(
            *step(inner, target, common),
            inner.count("times", 1, MOST_TOGETHER, 1),
            statuses(inner, "refused"),
        )
        known(place, racer.names, shared | own | {NUMBER}, ())
        race.append(racer)
    together = sum(one.times for one in race)
    if not 2 <= together <= MOST_TOGETHER:  # noqa: PLR2004 - one request is no race
        raise UsageError(
            f"{where}.race sends {together} requests at once, and 2 to {MOST_TOGETHER} are "
            "possible: see times"
        )

    after: list[After] = []
    for one, place in listed(table, "after"):
        inner = Table(one, place, STEP_KEYS | {"expect", "wait"})
        expectation = read(inner.needed("expect"))
        wait = inner.number("wait", 0, 30, 0)
        checked = After(*step(inner, target, common), expectation, wait)
        known(place, checked.names | expectation.names, shared, own | {NUMBER})
        after.append(checked)
    if not after:
        raise UsageError(f"{where}.after is missing: say what must be true afterwards")

    probe = None
    chosen = table.get("probe") if table.get("probe") is not None else top.get("probe")
    if chosen is not None:
        inner = Table(chosen, "probe", STEP_KEYS)
        probe = Step(*step(inner, target, common))
        known("probe", probe.names, shared | own | {NUMBER}, ())
    return Case(name, tuple(before), tuple(race), tuple(after), probe)


def read_target(table: Table) -> Target:
    text = table.needed("target")
    example = "has to look like http://localhost:8000"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise table.wrong("target", example) from None
    if parts.username is not None or parts.password is not None:
        raise table.wrong("target", "has a user or password in it, which belongs in a header")
    host = parts.hostname or ""
    if (
        parts.scheme not in {"http", "https"}
        or not HOST.fullmatch(host)
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"[!-~]*", parts.path, re.ASCII)
        or places(parts.path)
        or port == 0
    ):
        raise table.wrong("target", example)
    usual = 443 if parts.scheme == "https" else 80
    return Target(parts.scheme, host, port or usual, parts.path.rstrip("/"))


def read_agreement(top: Table, today: datetime.date) -> Agreement | None:
    if top.get("agreement") is None:
        return None
    table = Table(top.get("agreement"), "agreement", {"host", "by", "until"})
    until = table.get("until")
    if type(until) is not datetime.date:
        raise table.wrong("until", "has to be a date, such as 2027-01-31 without quotes")
    if until > today + LONGEST_AGREEMENT:
        raise table.wrong("until", "is more than a year away")
    return Agreement(table.needed("host").lower(), table.needed("by").strip(), until)


def parse(text: str, today: datetime.date) -> Plan:
    try:
        content = tomllib.loads(text, parse_float=Decimal)
    except (tomllib.TOMLDecodeError, RecursionError, ValueError) as error:
        raise UsageError(f"it is no TOML: {clean(str(error))}") from None
    top = Table(content, "", TOP_KEYS)
    target = read_target(top)
    http = top.content.get("http", Http.AUTO.value)
    if http not in list(Http):
        raise top.wrong("http", "has to be 'auto', '1.1' or '2'")
    cases = top.get("case")
    if not isinstance(cases, dict) or not cases:
        raise UsageError("there is no case in it, such as [case.coupon]")
    read_cases = tuple(read_case(name, one, top, target) for name, one in cases.items())
    return Plan(
        target,
        Http(str(http)),
        top.text("ca"),
        top.number("timeout", 0.1, 120, DEFAULT_TIMEOUT),
        top.count("rounds", 1, MOST_ROUNDS, DEFAULT_ROUNDS),
        read_agreement(top, today),
        read_cases,
    )


def variables(case: Case) -> set[str]:
    """The names between braces that come from the environment."""
    steps: list[Step] = [*case.before, *case.race, *case.after]
    if case.probe:
        steps.append(case.probe)
    return {name for one in steps for name in one.names if name.startswith(ENVIRONMENT)}


def environment(cases: Sequence[Case], lookup: Callable[[str], str | None]) -> dict[str, str]:
    found: dict[str, str] = {}
    for place in sorted({name for case in cases for name in variables(case)}):
        name = place.removeprefix(ENVIRONMENT)
        value = lookup(name)
        if not value:
            raise UsageError(f"the environment variable {name} is not set, and the file uses it")
        found[place] = value
    return found
