"""Runs one case: once in turn, then together in every round, and looks at the state after each."""

import json
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol
from urllib.parse import unquote_plus, urlsplit

from racewindow import expect
from racewindow.clean import Secrets, clean, plain
from racewindow.errors import CaseError
from racewindow.exchange import Answer, Exchange, Request
from racewindow.expect import Difference
from racewindow.fill import NUMBER, UNIQUE, Tree, as_is, fill, in_form, in_path, places, unique
from racewindow.judge import UNCHANGED, Facts, Probe, Result, Round, Span, judge, most_at_once
from racewindow.plan import FORM_TYPE, HEADER_VALUE, After, Before, Case, Save, Source, Step

TIMES_HEADER = "racewindow-handled"
IDEMPOTENT = re.compile(r"idempot", re.IGNORECASE)
IDEMPOTENT_HEADER = re.compile(r"idempot|request-?id|dedup", re.IGNORECASE)
SENSITIVE = re.compile(
    r"idempot|token|secret|passw|session|csrf|xsrf|jwt|auth|api_?key|^sid$",
    re.IGNORECASE,
)
THE_BODY = "the body"
PATH = re.compile(r"[!-~]*", re.ASCII)
OWN_HEADERS = frozenset(
    {"user-agent", "accept", "content-type", "content-length", "cache-control", "host"}
)
TIME = re.compile(r"\d{1,12}(?:\.\d{1,9})?", re.ASCII)
LATEST_TIME = 10**11
NOT_HANDLED = frozenset({429, 502, 503, 504})
SERVER_FAULT = 500
LONGEST_PAUSE = 60
OPEN_HEADERS = frozenset(
    {"accept", "accept-language", "accept-encoding", "cache-control", "content-type"}
    | {"user-agent", "origin", "referer", "x-requested-with", "pragma"}
)
SECRET_NAME = re.compile(
    r"token|secret|passw|session|csrf|xsrf|jwt|auth|api_?key|^sid$", re.IGNORECASE
)
REPAIR_ONCE = (
    "make the check and the write one step: a unique index on what may exist once, "
    "or an UPDATE that only matches while it is unused"
)
REPAIR_LIMIT = (
    "make the check and the write one step: an UPDATE with the limit in its WHERE and a look at "
    "the number of changed rows, or SELECT ... FOR UPDATE on the row that the counted rows belong "
    "to, and not on the counted rows"
)
REPAIR_TWO = (
    "let both requests lock the same row before they read, with SELECT ... FOR UPDATE, "
    "or write only while the other has not happened yet"
)


class Sender(Protocol):
    def one(self, request: Request) -> Answer: ...
    def together(self, requests: Sequence[Request]) -> Exchange: ...


class Pacer(Protocol):
    def wait(self) -> None: ...
    def left(self, ago: float) -> None: ...
    def later(self, seconds: float) -> None: ...


@dataclass
class Around:
    """What a case needs of the world."""

    client: Sender
    pace: Pacer
    secrets: Secrets
    environment: Mapping[str, str]
    agent: str
    sleep: Callable[[float], None]
    may_go_on: Callable[[], None]
    log: Callable[[str, str], None]
    progress: Callable[[str], None]


@dataclass
class Values:
    """What was saved: once for the round, and for each racing request on its own."""

    shared: dict[str, object]
    own: list[dict[str, object]]

    def of(self, index: int) -> dict[str, object]:
        return {**self.shared, **self.own[index], NUMBER: index + 1}


@dataclass
class Runner:
    case: Case
    rounds: int
    around: Around
    accepted: set[int] = field(default_factory=set)
    delays: list[float] = field(default_factory=list)
    probe_items: dict[str, str] = field(default_factory=dict)
    probe_all: dict[str, str] = field(default_factory=dict)
    probe_places: set[str] = field(default_factory=set)
    turn_accepted: int = 0
    start: tuple[object, ...] = ()

    def __post_init__(self) -> None:
        self.facts = Facts(self.case.name, self.rounds, repair=repair(self.case))
        self.facts.refusals = {s for one in self.case.race for s in one.refusals or ()}

    def run(self) -> Result:
        case, facts = self.case, self.facts
        try:
            self.turn(facts)
            if not facts.in_turn and facts.obstacle is None:
                self.measure(facts)
                for number in range(1, self.rounds + 1):
                    broken = sum(one.is_broken for one in facts.rounds)
                    self.around.progress(
                        f"{case.name}  round {number} of {self.rounds}, {broken} broken"
                    )
                    facts.rounds.append(self.round())
        except CaseError as error:
            return self.ended(str(error))
        facts.never_accepted = [
            one.shown for index, one in enumerate(case.race) if index not in self.accepted
        ]
        return judge(facts)

    def ended(self, reason: str) -> Result:
        """What is known when the case could not go on."""
        done = len(self.facts.rounds)
        self.facts.problem = f"{reason}, after {done} of {self.rounds} rounds" if done else reason
        return judge(self.facts)

    def turn(self, facts: Facts) -> None:
        """Everything one after another. Has to hold, or it is no matter of a race."""
        self.around.progress(f"{self.case.name}  one after another")
        values = self.prepare()
        start = self.start = self.look(values, start=True)[1]
        refused: Counter[int] = Counter()
        is_accepted = False
        for step, request in self.requests(values):
            answer = self.send(step, request)
            self.count(step, answer)
            if step.accepts(answer.status):
                is_accepted = True
                self.turn_accepted += 1
            else:
                refused[answer.status or 0] += 1
                facts.turn_refused.add(answer.status or 0)
        differences, end = self.look(values)
        again = self.look(self.prepare(), start=True)[1]
        if again != start:
            raise CaseError(
                "before does not make a fresh state: after it, "
                f"{self.compared()} was not the same twice"
            )
        if is_accepted:
            facts.in_turn = differences
            if end == start:
                facts.obstacle = UNCHANGED
            return
        said = ", ".join(f"{times} times {status}" for status, times in refused.most_common())
        facts.obstacle = f"no request was accepted, also one after another: {said}"

    @staticmethod
    def begun(step: After, answer: Answer) -> list[object]:
        if step.accepts(answer.status):
            try:
                content = expect.document(bytes(answer.body), step.shown)
            except CaseError:
                pass
            else:
                return expect.compared(step.expectation, content, step.shown, lenient=True)
        return [expect.NOT_THERE] * len(expect.paths(step.expectation))

    def compared(self) -> str:
        paths = [
            term.shown
            for one in self.case.after
            for each in one.expectation.comparisons
            for term in (each.left, each.right)
            if isinstance(term, expect.Path)
        ]
        return clean(", ".join(dict.fromkeys(paths)))

    def measure(self, facts: Facts) -> None:
        """Sends the request that waits: alone, together and alone again."""
        step = self.case.probe
        if step is None:
            return
        self.probe_items = step_items(step)
        self.probe_all = step_items(step, every=True)
        self.probe_places = places(step.path.partition("?")[0])
        self.around.progress(f"{self.case.name}  probe")
        values = self.prepare()
        delay = min(self.delays)
        requests = [self.request(step, values.of(index)) for index in range(self.case.together)]
        alone = [self.probe(step, requests[index]) for index in range(2)]
        exchange = self.group(requests)
        for answer in exchange.answers:
            self.note(step, answer)
            if answer.is_complete:
                self.succeeded(step, answer)
        alone.append(self.probe(step, requests[-1]))
        started = min(answer.released for answer in exchange.answers)
        ended = max(answer.done or started for answer in exchange.answers)
        unanswered = sum(not answer.is_complete for answer in exchange.answers)
        facts.probe = Probe(tuple(alone), (ended - started) / 1e9, len(requests), delay, unanswered)

    def probe(self, step: Step, request: Request) -> float:
        answer = self.send(step, request)
        self.succeeded(step, answer)
        return answer.seconds

    def round(self) -> Round:
        values = self.prepare()
        pairs = self.requests(values)
        self.share(pairs)
        exchange = self.group([request for _, request in pairs])
        for (step, _), answer in zip(pairs, exchange.answers, strict=True):
            self.note(step, answer)
            self.count(step, answer)
        self.back_off(exchange.answers)
        steps = [step for step, _ in pairs]
        differences, state = self.look(values)
        same = len({(one.method, one.path) for one in self.case.race}) == 1
        return seen(
            steps,
            exchange,
            differences,
            unchanged=state == self.start,
            turn=(self.turn_accepted, same),
        )

    def group(self, requests: Sequence[Request]) -> Exchange:
        """Sends a group. The second counts from the moment that the last bytes left."""
        self.around.may_go_on()
        self.around.pace.wait()
        try:
            exchange = self.around.client.together(requests)
        except BaseException:
            self.around.pace.left(0.0)
            raise
        self.around.pace.left(since(exchange))
        return exchange

    def share(self, pairs: Sequence[tuple[Step, Request]]) -> None:
        """What every racing request sends alike, and a probe has to send too."""
        found = [sent_items(request) for _, request in pairs]
        templates = step_items(pairs[0][0])
        for key, value in found[0].items():
            if all(one.get(key) == value for one in found):
                is_key = (IDEMPOTENT if key.startswith("value ") else IDEMPOTENT_HEADER).search(key)
                if is_key:
                    self.facts.key = key
                elif key not in templates or self.probe_items.get(key) != templates[key]:
                    self.facts.shared.add(key)
        self.alike(pairs, found)

    def alike(self, pairs: Sequence[tuple[Step, Request]], found: list[dict[str, str]]) -> None:
        """Names of what all racing requests send alike without the probe: no verdict."""
        every = [sent_items(request, every=True) for _, request in pairs]
        own = step_items(pairs[0][0], every=True)
        for key, value in every[0].items():
            is_alike = key not in found[0] and all(one.get(key) == value for one in every)
            if is_alike and (key not in own or self.probe_all.get(key) != own[key]):
                self.facts.alike.add(key.partition(" ")[2])
        paths = {request.path.partition("?")[0] for _, request in pairs}
        if len(paths) == 1:
            self.facts.alike |= places(pairs[0][0].path.partition("?")[0]) - self.probe_places

    def prepare(self) -> Values:
        """Makes a fresh state. When that fails the state is unknown, and the case ends."""
        values = Values(
            {**self.around.environment, UNIQUE: unique()},
            [{} for _ in range(self.case.together)],
        )
        for step in self.case.before:
            if step.is_for_each:
                for index in range(self.case.together):
                    values.own[index] |= self.saved(step, values.of(index))
            else:
                values.shared |= self.saved(step, values.shared)
        return values

    def saved(self, step: Before, values: Mapping[str, object]) -> dict[str, object]:
        answer = self.send(step, self.request(step, values))
        self.succeeded(step, answer)
        found = {}
        for one in step.saves:
            found[one.name] = value = taken(one, answer, step)
            if one.source is not Source.FIELD or SECRET_NAME.search(f"{one.name} {one.key}"):
                self.around.secrets.add(str(value))
        return found

    def check(self, values: Values) -> tuple[Difference, ...]:
        return self.look(values)[0]

    def look(
        self, values: Values, *, start: bool = False
    ) -> tuple[tuple[Difference, ...], tuple[object, ...]]:
        """What does not hold, and the values that were compared.

        At the start nothing needs to be there yet: that is a state too.
        """
        found: list[Difference] = []
        state: list[object] = []
        for step in self.case.after:
            if step.wait:
                self.around.sleep(step.wait)
            answer = self.send(step, self.request(step, values.shared))
            if start:
                state += self.begun(step, answer)
                continue
            self.succeeded(step, answer)
            content = expect.document(bytes(answer.body), step.shown)
            found += expect.differences(step.expectation, content, values.shared, step.shown)
            state += expect.compared(step.expectation, content, step.shown)
        return tuple(found), tuple(state)

    def requests(self, values: Values) -> list[tuple[Step, Request]]:
        steps = [one for one in self.case.race for _ in range(one.times)]
        return [(step, self.request(step, values.of(index))) for index, step in enumerate(steps)]

    def request(self, step: Step, values: Mapping[str, object]) -> Request:
        headers = {"user-agent": self.around.agent, "accept": "*/*", "cache-control": "no-cache"}
        for name, value in step.headers:
            headers[name] = fill(value, values)
            if name not in OPEN_HEADERS:
                self.around.secrets.add_header(name, headers[name])
            if not HEADER_VALUE.fullmatch(headers[name]):
                raise CaseError(f"a saved value cannot go into the header {clean(name)}")
        for value in self.around.environment.values():
            self.around.secrets.add(value)
        try:
            body = None
            if isinstance(step.body, Tree):
                body = as_json(step.body.filled(values)).encode()
            elif step.body is not None:
                is_form = headers["content-type"].partition(";")[0].strip().lower() == FORM_TYPE
                body = fill(step.body, values, in_form if is_form else as_is).encode()
            path = fill(step.path, values, in_path)
        except UnicodeError:
            raise CaseError(f"a saved value cannot be sent in {step.shown}") from None
        if not PATH.fullmatch(path):
            raise CaseError(f"a saved value cannot be sent in the path of {step.shown}")
        return Request(step.method, path, tuple(headers.items()), body)

    def send(self, step: Step, request: Request) -> Answer:
        self.around.may_go_on()
        try:
            answer = self.around.client.one(request)
        except CaseError as error:
            raise CaseError(f"{step.shown}: {error}") from None
        self.note(step, answer)
        if answer.fault:
            raise CaseError(f"{step.shown}: {answer.fault}")
        self.delays.append(answer.seconds)
        return answer

    def note(self, step: Step, answer: Answer) -> None:
        if answer.header("age"):
            raise CaseError(f"{step.shown} was answered from a cache, and proves nothing")
        said = answer.fault or f"{answer.status} in {answer.seconds * 1000:.1f} ms"
        self.around.log(self.case.name, f"{step.shown}  {said}")

    def count(self, step: Step, answer: Answer) -> None:
        if step.accepts(answer.status) and answer.is_complete:
            self.accepted |= {index for index, one in enumerate(self.case.race) if one is step}

    def succeeded(self, step: Step, answer: Answer) -> None:
        if answer.fault:
            raise CaseError(f"{step.shown}: {answer.fault}")
        if not step.accepts(answer.status):
            wanted = " or ".join(map(str, sorted(step.statuses))) if step.statuses else "2xx"
            raise CaseError(f"{step.shown} answered {answer.status}, expected {wanted}")

    def back_off(self, answers: Sequence[Answer]) -> None:
        waits = [
            int(value)
            for answer in answers
            if answer.status in NOT_HANDLED
            for value in answer.header("retry-after")
            if re.fullmatch(r"\d{1,9}", value, re.ASCII)
        ]
        if waits:
            if max(waits) > LONGEST_PAUSE:
                raise CaseError(f"the server asks for a pause of {max(waits)} s")
            self.around.pace.later(max(waits))


def since(exchange: Exchange) -> float:
    """Seconds since the last bytes of the group left."""
    return max(0.0, (time.perf_counter_ns() - max(one.released for one in exchange.answers)) / 1e9)


def items(headers: Iterable[tuple[str, str]]) -> dict[str, str]:
    """What a request sends that a lock can be keyed on: each cookie, and each other header."""
    found: dict[str, str] = {}
    for given, value in headers:
        name = given.lower()
        if name in OWN_HEADERS:
            continue
        if name != "cookie":
            found[name] = value
            continue
        for pair in value.split(";"):
            cookie, _, rest = pair.strip().partition("=")
            found[f"cookie {cookie}"] = rest
    return found


def flat(content: object, prefix: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(content, dict):
        for name, one in content.items():
            yield from flat(one, f"{prefix}.{name}" if prefix else str(name))
    elif isinstance(content, list):
        for index, one in enumerate(content):
            yield from flat(one, f"{prefix}.{index}")
    else:
        yield prefix, content if isinstance(content, str) else json.dumps(content, default=str)


def named(prefix: str, pairs: Iterable[tuple[str, str]], *, every: bool = False) -> dict[str, str]:
    """What is sent in a query or a body, but only what a lock or a key can hang on."""
    return {
        f"{prefix} {name}": value
        for name, value in pairs
        if every or SENSITIVE.search(name.rpartition(".")[2])
    }


def form_pairs(text: str) -> Iterator[tuple[str, str]]:
    """The fields of a form or a query. A piece without = is no field."""
    for part in text.split("&"):
        if not part:
            continue
        name, equals, value = part.partition("=")
        if equals:
            yield unquote_plus(name), unquote_plus(value)
        else:
            yield THE_BODY, unquote_plus(part)


def body_pairs(text: str, kind: str) -> list[tuple[str, str]]:
    """The fields of a body by what it says that it is. Anything else is only the body."""
    lower = kind.lower()
    try:
        if "json" in lower:
            return list(flat(json.loads(text)))
        if lower.partition(";")[0].strip() == FORM_TYPE:
            return list(form_pairs(text))
    except ValueError:
        pass
    return [(THE_BODY, text)]


def kind_of(headers: Iterable[tuple[str, str]]) -> str:
    return {name.lower(): value for name, value in headers}.get("content-type", "")


def sent_items(request: Request, *, every: bool = False) -> dict[str, str]:
    """Everything that this request sends of which sharing it with the others matters."""
    found = items(request.headers)
    found |= named("value", form_pairs(urlsplit(request.path).query), every=every)
    if request.body:
        text = request.body.decode("utf-8", "replace")
        found |= named("value", body_pairs(text, kind_of(request.headers)), every=every)
    return found


def step_items(step: Step, *, every: bool = False) -> dict[str, str]:
    """The same, from the file: a value there is a text with names between braces."""
    found = items(step.headers)
    found |= named("value", form_pairs(urlsplit(step.path).query), every=every)
    if isinstance(step.body, Tree):
        found |= named("value", flat(step.body.content), every=every)
    elif step.body is not None:
        found |= named("value", body_pairs(step.body, kind_of(step.headers)), every=every)
    return found


def seen(
    steps: Sequence[Step],
    exchange: Exchange,
    differences: tuple[Difference, ...],
    *,
    unchanged: bool = False,
    turn: tuple[int, bool] | None = None,
) -> Round:
    answers = exchange.answers
    unnamed: list[int] = []
    stray: list[int] = []
    for step, answer in zip(steps, answers, strict=True):
        if not answer.is_complete or answer.status is None or answer.status in NOT_HANDLED:
            continue
        if step.accepts(answer.status):
            continue
        named = getattr(step, "refusals", None)
        if named is None:
            unnamed.append(answer.status)
        elif answer.status not in named:
            stray.append(answer.status)
    spans = [
        (answer.released, answer.arrived)
        for answer in answers
        if answer.is_complete and answer.arrived is not None and answer.status not in NOT_HANDLED
    ]
    times = [span for answer in answers if (span := handled(answer)) is not None]
    return Round(
        sent=len(answers),
        accepted=sum(
            step.accepts(answer.status) and answer.is_complete
            for step, answer in zip(steps, answers, strict=True)
        ),
        unanswered=sum(not answer.is_complete for answer in answers),
        limited=sum(answer.status in NOT_HANDLED for answer in answers),
        failed=sum(
            (answer.status or 0) >= SERVER_FAULT and answer.status not in NOT_HANDLED
            for answer in answers
        ),
        together=most_at_once(spans),
        spread=exchange.spread / 1e9,
        handled=most_at_once(times) if len(times) > 1 else None,
        arrived=max(times)[0] - min(times)[0] if len(times) > 1 else None,
        differences=differences,
        unchanged=unchanged,
        at_most=turn[0] if turn and turn[1] else None,
        loose=turn[0] if turn and not turn[1] else None,
        unnamed=tuple(unnamed),
        stray=tuple(stray),
    )


def handled(answer: Answer) -> Span | None:
    """When the application began and ended, by its own clock, if it says so."""
    values = answer.header(TIMES_HEADER)
    if not values or answer.status in NOT_HANDLED:
        return None
    parts = values[0].split()
    if len(values) == 1 and len(parts) == 2 and all(map(TIME.fullmatch, parts)):  # noqa: PLR2004 - begin and end
        start, end = map(float, parts)
        if start <= end < LATEST_TIME:
            return start, end
    raise CaseError(
        "the header Racewindow-Handled has to be two times in seconds, the begin and the end"
    )


def taken(one: Save, answer: Answer, step: Step) -> object:
    """The value that a step saves from its answer."""
    if one.source is Source.HEADER:
        if found := answer.header(one.key.lower()):
            return found[0]
        raise CaseError(f"the answer of {step.shown} has no header {clean(one.key)}")
    if one.source is Source.COOKIE:
        for line in reversed(answer.header("set-cookie")):
            name, sign, value = line.partition(";")[0].partition("=")
            if sign and name.strip() == one.key:
                return value.strip()
        raise CaseError(f"the answer of {step.shown} sets no cookie {clean(one.key)}")
    if one.path is None:
        raise CaseError(f"nothing says where {clean(one.name)} is")
    return expect.follow(one.path, expect.document(bytes(answer.body), step.shown), step.shown)


def as_json(content: object) -> str:
    """JSON in which a number keeps the digits it had."""
    if isinstance(content, dict):
        parts = (f"{json.dumps(str(name))}: {as_json(one)}" for name, one in content.items())
        return f"{{{', '.join(parts)}}}"
    if isinstance(content, list):
        return f"[{', '.join(map(as_json, content))}]"
    if isinstance(content, int | Decimal) and not isinstance(content, bool):
        return plain(content)
    return json.dumps(content)


def repair(case: Case) -> str:
    if len(case.race) > 1:
        return REPAIR_TWO
    if any(one.expectation.is_limit for one in case.after):
        return REPAIR_LIMIT
    return REPAIR_ONCE
