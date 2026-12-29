"""Decides what a number of rounds shows. Knows nothing of files or connections."""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from statistics import median

from racewindow.clean import clean
from racewindow.expect import Difference

SHORTEST_PROBE = 0.1
LEAST_AT_ONCE = 1.5
CONFIDENCE = 0.95

NO_PROBE = "nothing shows that the server handles two requests at the same time"
ONE_BY_ONE = "the server handled the probes one after another"
SHORT_PROBE = "the probe does not wait long enough in the application to prove anything"
DOOR = "the racing requests share something that the probe does not send"
KEY = "all racing requests share one idempotency key, and only one reaches the action"
UNCHANGED_ROUND = "the requests changed nothing that after compares"
UNCHANGED = f"{UNCHANGED_ROUND}, so nothing shows that they did anything"
UNANSWERED_PROBE = "the server did not answer every probe when they came together"
HINTS = {
    UNANSWERED_PROBE: "look at the number of workers or threads, and at timeout in the file",
    NO_PROBE: "add a probe to the file: a request that waits 200 ms in your application",
    ONE_BY_ONE: "start the application with as many workers or threads as in production, "
    "and give each request a session of its own",
    DOOR: "a lock on it, such as the session file of PHP, would make the requests wait for each "
    "other and the probe would not show it: let the probe send it under the same name, in a "
    "header, the query or the body, or give each request its own",
    KEY: "give each request a key of its own, such as {unique}-{n}",
    UNCHANGED_ROUND: "look at what the requests answer: a field may be misspelled, or the "
    "application refuses with a 200 and a message, or the work goes on after the answer: see wait",
    "nothing says that the rule under test does that": "a limit in front of the application "
    "refuses too, and only you know which one this is: name the status of the rule in the race "
    "request with refused",
    "which no refused in the file names": "something else than the rule refused them, "
    "perhaps a limit in front of the application",
    SHORT_PROBE: "let it wait 200 ms longer than the other requests take",
}

type Span = tuple[float, float]


class Verdict(StrEnum):
    HELD = "held"
    BROKEN = "broken"
    NOT_TESTED = "not tested"
    ERROR = "error"


class Evidence(StrEnum):
    """What showed that the server handles more than one request at a time."""

    TIMES = "times"
    PROBE = "probe"


@dataclass(frozen=True, slots=True)
class Round:
    """What one round showed."""

    sent: int
    accepted: int
    unanswered: int
    limited: int
    failed: int
    together: int
    """How many requests were under way at the same time, seen from here."""
    spread: float
    """Seconds in which the held back bytes left."""
    handled: int | None = None
    """How many the server handled at the same time by its own clock."""
    arrived: float | None = None
    """Seconds in which they reached the application by its own clock."""
    differences: tuple[Difference, ...] = ()
    unchanged: bool = False
    """After the requests the values that after compares were what they were before."""
    at_most: int | None = None
    """How many requests were accepted when they came one after another, if that tells."""
    loose: int | None = None
    """The same when different requests race: the order changes it, so it is no verdict."""
    unnamed: tuple[int, ...] = ()
    """Statuses of refusals that nothing in the file calls the rule under test."""
    stray: tuple[int, ...] = ()
    """Statuses that are neither accepted nor the refusal that the file names."""

    @property
    def is_broken(self) -> bool:
        return bool(self.differences) and not self.is_unclear

    @property
    def is_unclear(self) -> bool:
        """The state is wrong, and something else than a race can be the reason."""
        return bool(self.differences) and (
            self.accepted == 0 or self.unanswered > 0 or self.unchanged
        )

    @property
    def flaw(self) -> str | None:
        """Why this round says nothing when it holds."""
        if self.unanswered:
            return "a request got no complete answer"
        if self.accepted == 0:
            return "no request was accepted"
        return self.not_treated or self.not_together

    @property
    def kind(self) -> str:
        """What sort of flaw, without the numbers in its words."""
        if self.at_most is not None and self.accepted > self.at_most and not self.differences:
            return "more accepted than one after another"
        if self.unnamed:
            return "refusal that nothing names"
        if self.stray:
            return "refusal that is no rule"
        return self.flaw or ""

    @property
    def not_treated(self) -> str | None:
        """Why the action may not have been what answered."""
        if self.unchanged:
            return UNCHANGED_ROUND
        if self.stray:
            return (
                f"requests were answered {listed(self.stray)}, which no refused in the file names"
            )
        if self.at_most is not None and self.accepted > self.at_most and not self.differences:
            return (
                f"{self.accepted} requests were accepted, and {self.at_most} when they came one "
                "after another: look at what the accepted answers say, or at work that "
                "goes on after them"
            )
        if self.unnamed:
            return (
                f"requests were answered {listed(self.unnamed)}, and nothing says that the rule "
                f"under test does that: refused = {min(self.unnamed)}"
            )
        return None

    @property
    def not_together(self) -> str | None:
        if self.together < 2:  # noqa: PLR2004 - two make a race
            if self.limited:
                return "all but one request came back with 429, 502, 503 or 504"
            return "the requests were not under way at the same time"
        if self.handled is not None and self.handled < 2:  # noqa: PLR2004 - two make a race
            return "the server handled the requests one after another"
        return None


def listed(statuses: Iterable[int]) -> str:
    return " and ".join(map(str, sorted(set(statuses))))


@dataclass(frozen=True, slots=True)
class Result:
    name: str
    verdict: Verdict
    reason: str = ""
    planned: int = 0
    rounds: tuple[Round, ...] = ()
    in_turn: tuple[Difference, ...] = ()
    """What did not hold when the requests came one after another."""
    evidence: Evidence | None = None
    at_once: int | None = None
    hint: str = ""
    """What to do about a case that was not tested."""
    repair: str | None = None
    skipped: Counter[str] = field(default_factory=Counter)
    refusals: tuple[int, ...] = ()
    """The statuses that the file names as the refusal of the rule."""
    refusal_unseen: bool = False
    """A named refusal that did not come when the requests went one after another."""
    alike: tuple[str, ...] = ()
    """Names of what all racing requests sent alike, and the probe did not."""

    @property
    def broken(self) -> int:
        return sum(one.is_broken for one in self.rounds)

    @property
    def counted(self) -> int:
        return sum(one.flaw is None for one in self.rounds)

    @property
    def first_broken(self) -> Round | None:
        return next((one for one in self.rounds if one.is_broken), None)

    @property
    def first_unclear(self) -> Round | None:
        return next((one for one in self.rounds if one.is_unclear), None)

    @property
    def spread(self) -> float | None:
        return median(one.spread for one in self.rounds) if self.rounds else None

    @property
    def arrived(self) -> float | None:
        known = [one.arrived for one in self.rounds if one.arrived is not None]
        return median(known) if known else None

    @property
    def missed(self) -> float | None:
        """A fault that shows in a larger part of the rounds would have been seen, 95% sure."""
        if self.verdict is not Verdict.HELD:
            return None
        return float(1 - (1 - CONFIDENCE) ** (1 / self.counted))


def most_at_once(spans: Iterable[Span]) -> int:
    """The largest number of spans that share a moment. Touching ends do not count."""
    edges = sorted(
        (moment, change)
        for start, end in spans
        if start < end
        for moment, change in ((start, 1), (end, -1))
    )
    now = most = 0
    for _, change in edges:
        now += change
        most = max(most, now)
    return most


@dataclass(frozen=True, slots=True)
class Probe:
    """How long a waiting request took alone, and how long a group of them took."""

    alone: tuple[float, ...]
    together: float
    count: int
    delay: float
    """The time of the fastest other request, which is the most that the way there can take."""
    unanswered: int = 0

    @property
    def work(self) -> float:
        return max(0.0, min(self.alone) - self.delay)

    @property
    def flaw(self) -> str | None:
        if self.work < SHORTEST_PROBE:
            return SHORT_PROBE
        if self.unanswered:
            return UNANSWERED_PROBE
        if self.ratio < LEAST_AT_ONCE:
            return ONE_BY_ONE
        return None

    @property
    def ratio(self) -> float:
        """One after another, the group cannot be faster than the work of all of them."""
        return self.count * self.work / self.together if self.together else 0.0

    @property
    def at_once(self) -> int:
        return max(2, min(self.count, round(self.ratio)))


@dataclass
class Facts:
    """Everything a case brought to light, for the verdict."""

    name: str
    planned: int
    rounds: list[Round] = field(default_factory=list)
    in_turn: tuple[Difference, ...] = ()
    probe: Probe | None = None
    never_accepted: Sequence[str] = ()
    problem: str | None = None
    """Why the case could not go on."""
    obstacle: str | None = None
    """Why the case tests nothing."""
    repair: str = ""
    shared: set[str] = field(default_factory=set)
    """What every racing request sends alike, and the probe does not."""
    key: str | None = None
    """The header with an idempotency key that all racing requests share."""
    refusals: set[int] = field(default_factory=set)
    turn_refused: set[int] = field(default_factory=set)
    alike: set[str] = field(default_factory=set)


def judge(facts: Facts) -> Result:
    rounds = tuple(facts.rounds)
    texts: dict[str, str] = {}
    flaws: Counter[str] = Counter()
    for each in rounds:
        if each.flaw is not None:
            flaws[each.kind] += 1
            texts.setdefault(each.kind, each.flaw)
    evidence, at_once, doubt = shown(facts)
    verdict, reason = Verdict.HELD, ""
    if facts.in_turn or any(one.is_broken for one in rounds):
        verdict, reason = Verdict.BROKEN, facts.problem or ""
    elif facts.problem:
        verdict, reason = Verdict.ERROR, facts.problem
    elif unclear := next((one for one in rounds if one.is_unclear), None):
        verdict, reason = Verdict.ERROR, unclear.flaw or ""
    elif untested := facts.obstacle or missing(facts, flaws, texts) or doubt:
        verdict, reason = Verdict.NOT_TESTED, untested
    return Result(
        name=facts.name,
        verdict=verdict,
        reason=reason,
        planned=facts.planned,
        rounds=rounds,
        in_turn=facts.in_turn,
        evidence=evidence,
        at_once=at_once,
        hint=hint(reason) if verdict is Verdict.NOT_TESTED else "",
        repair=facts.repair if verdict is Verdict.BROKEN else None,
        refusals=tuple(sorted(facts.refusals)),
        refusal_unseen=bool(facts.refusals) and not facts.refusals & facts.turn_refused,
        alike=tuple(sorted(facts.alike)),
        skipped=Counter({texts[kind]: times for kind, times in flaws.items()}),
    )


def hint(reason: str) -> str:
    return next((advice for flaw, advice in HINTS.items() if flaw in reason), "")


def missing(facts: Facts, flaws: Counter[str], texts: Mapping[str, str]) -> str:
    """Why the rounds say too little. Empty when they say enough."""
    if facts.never_accepted:
        return f"{', '.join(facts.never_accepted)} was never accepted"
    if flaws.total() * 2 > len(facts.rounds):
        [(kind, times)] = flaws.most_common(1)
        return f"in {times} of {len(facts.rounds)} rounds {texts[kind]}"
    return ""


def shown(facts: Facts) -> tuple[Evidence | None, int | None, str]:
    """Every proof that a held case needs, or the first one that is missing.

    The clock of the application can only lower this: it is not a proof of its own.
    """
    probe = facts.probe
    if probe is None:
        return None, None, NO_PROBE
    if probe.flaw:
        return None, None, probe.flaw
    if facts.shared:
        return None, None, f"{DOOR}: {clean(', '.join(sorted(facts.shared)))}"
    if facts.key:
        return None, None, KEY
    known = [one.handled for one in facts.rounds if one.handled is not None]
    if known and len(known) == len(facts.rounds) and median(known) < 2:  # noqa: PLR2004 - two make a race
        return None, None, ONE_BY_ONE
    return Evidence.PROBE, probe.at_once, ""
