"""Fills in the names between braces in a request."""

import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import quote, quote_plus

from racewindow.clean import plain
from racewindow.errors import CaseError

PLACE = re.compile(r"\{(env:[A-Za-z_][A-Za-z0-9_]*|[A-Za-z_][A-Za-z0-9_]*)\}")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ENVIRONMENT = "env:"
NUMBER, UNIQUE = "n", "unique"
GIVEN = frozenset({NUMBER, UNIQUE})

type Values = Mapping[str, object]


def unique() -> str:
    return secrets.token_hex(8)


def places(text: str) -> set[str]:
    return set(PLACE.findall(text))


def in_path(text: str) -> str:
    return quote(text, safe="")


def in_form(text: str) -> str:
    return quote_plus(text)


def as_is(text: str) -> str:
    return text


def written(name: str, values: Values) -> str:
    """The value for a text. Something without one meaning as text is refused."""
    value = values[name]
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | Decimal):
        return plain(value)
    if isinstance(value, str):
        return value
    raise CaseError(f"{{{name}}} is no text or number, and cannot be filled in")


def fill(text: str, values: Values, escape: Callable[[str], str] = as_is) -> str:
    return PLACE.sub(lambda place: escape(written(place[1], values)), text)


@dataclass(frozen=True, slots=True)
class Tree:
    """The content of a JSON body."""

    content: object

    def places(self) -> set[str]:
        return found(self.content)

    def filled(self, values: Values) -> object:
        return replaced(self.content, values)


def found(content: object) -> set[str]:
    if isinstance(content, str):
        return places(content)
    if isinstance(content, dict):
        return {name for one in content.values() for name in found(one)}
    if isinstance(content, list):
        return {name for one in content for name in found(one)}
    return set()


def replaced(content: object, values: Values) -> object:
    """A text that is nothing but one name becomes the value itself, so a number stays one."""
    if isinstance(content, str):
        whole = PLACE.fullmatch(content)
        return values[whole[1]] if whole else fill(content, values)
    if isinstance(content, dict):
        return {name: replaced(one, values) for name, one in content.items()}
    if isinstance(content, list):
        return [replaced(one, values) for one in content]
    return content
