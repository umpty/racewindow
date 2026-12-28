"""Reads what must be true afterwards, and compares it with an answer."""

import json
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import NoReturn, cast

from racewindow.clean import Secrets, clean
from racewindow.errors import CaseError, UsageError
from racewindow.fill import Values

TOKEN = re.compile(
    r"\s*(?:(?P<op>==|!=|<=|>=|<|>)"
    r"|(?P<number>-?\d+(?:\.\d+)?(?![\w.]))"
    r"|(?P<text>\"[^\"\\]*\"|'[^'\\]*')"
    r"|\{(?P<name>[A-Za-z_][A-Za-z0-9_]*)\}"
    r"|(?P<path>(?:\$|[A-Za-z_][\w-]*)(?:\.[A-Za-z_][\w-]*|\[\d{1,9}\]|\[\"[^\"\\]+\"\])*)"
    r"|(?P<open>\()|(?P<close>\)))"
)
PART = re.compile(r"\.?([A-Za-z_][\w-]*)|\[(\d+)\]|\[\"([^\"]+)\"\]")
WORDS: dict[str, bool | None] = {"true": True, "false": False, "null": None}
COMPARE: dict[str, Callable[[Decimal, Decimal], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
FORM = "write it like 'discount == 10', 'balance >= 0' or 'size(items) <= 1 and total == paid'"
FUNCTIONS = ("size", "number")


@dataclass(frozen=True, slots=True)
class Constant:
    value: object


@dataclass(frozen=True, slots=True)
class Saved:
    name: str


@dataclass(frozen=True, slots=True)
class Path:
    text: str
    parts: tuple[str | int, ...]
    function: str | None = None

    @property
    def shown(self) -> str:
        return f"{self.function}({self.text})" if self.function else self.text


type Term = Constant | Saved | Path


@dataclass(frozen=True, slots=True)
class Comparison:
    left: Term
    sign: str
    right: Term


@dataclass(frozen=True, slots=True)
class Expectation:
    text: str
    comparisons: tuple[Comparison, ...]

    @property
    def names(self) -> set[str]:
        terms = [one for each in self.comparisons for one in (each.left, each.right)]
        return {one.name for one in terms if isinstance(one, Saved)}

    @property
    def is_limit(self) -> bool:
        """Whether it holds an amount above or below something."""
        return any(one.sign in COMPARE or is_zero(one) for one in self.comparisons)


@dataclass(frozen=True, slots=True)
class Difference:
    """A comparison that does not hold."""

    left: str
    found: object
    sign: str
    wanted: object

    def told(self, secrets: Secrets) -> str:
        sign = {"==": "", "!=": "not "}.get(self.sign, f"{self.sign} ")
        left = clean(self.left)
        return f"{left} is {secrets.show(self.found)}, expected {sign}{secrets.show(self.wanted)}"


def is_zero(one: Comparison) -> bool:
    """Something that has to come to nothing, such as a balance that is used up."""
    right = one.right
    return (
        one.sign == "=="
        and isinstance(right, Constant)
        and right.value == 0
        and not isinstance(right.value, bool)
    )


def parse_path(text: str) -> tuple[str | int, ...]:
    parts: list[str | int] = []
    for name, index, quoted in PART.findall(text.removeprefix("$")):
        parts.append(int(index) if index else name or quoted)
    return tuple(parts)


def read_path(text: str) -> Path:
    whole = TOKEN.fullmatch(text)
    if whole is None or not whole["path"]:
        raise UsageError(f"{text!r} is no field of an answer, such as 'cart.id' or 'items[0].id'")
    return Path(text.strip(), parse_path(text.strip()))


class Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens: list[tuple[str, str]] = []
        place = 0
        text = text.rstrip()
        while place < len(text):
            token = TOKEN.match(text, place)
            if token is None or token.lastgroup is None:
                self.refuse()
            self.tokens.append((token.lastgroup, token[token.lastgroup]))
            place = token.end()
        self.place = 0

    def refuse(self) -> NoReturn:
        raise UsageError(f"cannot read the expectation {self.text!r}: {FORM}")

    def take(self, *kinds: str) -> tuple[str, str]:
        if self.place == len(self.tokens) or self.tokens[self.place][0] not in kinds:
            self.refuse()
        self.place += 1
        return self.tokens[self.place - 1]

    def term(self) -> Term:
        kind, text = self.take("number", "text", "name", "path")
        if kind == "number":
            return Constant(Decimal(text) if "." in text else int(text))
        if kind == "text":
            return Constant(text[1:-1])
        if kind == "name":
            return Saved(text)
        if text in WORDS:
            return Constant(WORDS[text])
        if text in FUNCTIONS and self.is_next("open"):
            self.take("open")
            _, path = self.take("path")
            self.take("close")
            return Path(path, parse_path(path), text)
        return Path(text, parse_path(text))

    def is_next(self, kind: str) -> bool:
        return self.place < len(self.tokens) and self.tokens[self.place][0] == kind

    def comparison(self) -> Comparison:
        left = self.term()
        _, sign = self.take("op")
        found = Comparison(left, sign, self.term())
        if not any(isinstance(one, Path) for one in (found.left, found.right)):
            self.refuse()
        return found

    def all(self) -> Expectation:
        comparisons = [self.comparison()]
        while self.place < len(self.tokens):
            if self.take("path")[1] != "and":
                self.refuse()
            comparisons.append(self.comparison())
        return Expectation(self.text.strip(), tuple(comparisons))


def read(text: str) -> Expectation:
    return Reader(text).all()


def refuse_constant(_: str) -> NoReturn:
    raise ValueError


def document(body: bytes, where: str) -> object:
    """The content of an answer. Numbers keep every digit."""
    try:
        return json.loads(
            body.decode("utf-8-sig"), parse_float=Decimal, parse_constant=refuse_constant
        )
    except ValueError, RecursionError, InvalidOperation:
        raise CaseError(f"{where} did not answer with JSON that can be read") from None


def entry(content: object, part: str | int) -> tuple[object] | None:
    if isinstance(content, dict):
        return (content[part],) if isinstance(part, str) and part in content else None
    if isinstance(part, str) or not isinstance(content, list):
        return None
    return (content[part],) if part < len(content) else None


def follow(path: Path, content: object, where: str) -> object:
    for part in path.parts:
        inside = entry(content, part)
        if inside is None:
            raise CaseError(f"the answer of {where} has no {clean(path.text)}")
        [content] = inside
    if path.function == "size":
        if not isinstance(content, list | dict | str):
            raise CaseError(f"{clean(path.text)} in the answer of {where} has no size")
        return len(content)
    if path.function == "number":
        return as_number(content, path, where)
    return content


def as_number(content: object, path: Path, where: str) -> object:
    if kind(content) == "number":
        return content
    text = content if isinstance(content, str) else ""
    if not re.fullmatch(r"-?\d{1,100}(?:\.\d{1,100})?", text, re.ASCII):
        raise CaseError(f"{clean(path.text)} in the answer of {where} is no number")
    return Decimal(text)


def kind(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, int | Decimal):
        return "number"
    if isinstance(value, str):
        return "text"
    return "list" if isinstance(value, list) else "object"


def holds(left: object, sign: str, right: object, told: str) -> bool:
    kinds = {kind(left), kind(right)}
    if sign in COMPARE:
        if kinds != {"number"}:
            named = " and ".join(sorted(kinds))
            raise CaseError(f"{told} compares {named}, and {sign} needs numbers: see number()")
        return COMPARE[sign](cast(Decimal, left), cast(Decimal, right))
    if len(kinds) == 1 or "null" in kinds:
        return (left == right) == (sign == "==")
    named = " with ".join((kind(left), kind(right)))
    raise CaseError(f"{told} compares {named}: number(...) reads a text as a number")


def differences(
    expectation: Expectation, content: object, values: Values, where: str
) -> list[Difference]:
    """What does not hold. Empty when everything is as expected."""

    def value(term: Term) -> object:
        if isinstance(term, Constant):
            return term.value
        if isinstance(term, Saved):
            return values[term.name]
        return follow(term, content, where)

    found: list[Difference] = []
    for one in expectation.comparisons:
        left, right = value(one.left), value(one.right)
        if not holds(left, one.sign, right, f"'{clean(expectation.text)}'"):
            found.append(Difference(name_of(one.left), left, one.sign, right))
    return found


class Missing:
    """What is not there yet: a refused answer, an empty list, a field that comes later."""

    def __repr__(self) -> str:
        return "not there"


NOT_THERE = Missing()


def paths(expectation: Expectation) -> list[Path]:
    return [
        term
        for one in expectation.comparisons
        for term in (one.left, one.right)
        if isinstance(term, Path)
    ]


def compared(
    expectation: Expectation, content: object, where: str, *, lenient: bool = False
) -> list[object]:
    """The values of the answer that the expectation looks at. Before the action a value that
    is not there is a state of its own."""
    found: list[object] = []
    for term in paths(expectation):
        try:
            found.append(follow(term, content, where))
        except CaseError:
            if not lenient:
                raise
            found.append(NOT_THERE)
    return found


def name_of(term: Term) -> str:
    if isinstance(term, Path):
        return term.shown
    return f"{{{term.name}}}" if isinstance(term, Saved) else str(term.value)
