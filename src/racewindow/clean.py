"""Makes text from files and servers safe to show."""

import re
import unicodedata
from decimal import Decimal
from urllib.parse import quote, quote_plus, unquote, unquote_plus

HIDDEN = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
MASK = "***"
SHORTEST_SECRET = 4
SHORTEST_WHOLE = 2
LONGEST = 80


def clean(text: str) -> str:
    """One line, with nothing in it that steers a terminal or hides itself."""
    return "".join(
        f"\\u{{{ord(sign):x}}}"
        if unicodedata.category(sign) in HIDDEN or (sign.isspace() and sign != " ")
        else sign
        for sign in text
    )


class Secrets:
    """Remembers what may not be shown: what came from the environment or goes into a header."""

    def __init__(self) -> None:
        self.known: set[str] = set()
        self.short: set[str] = set()

    def add(self, text: str) -> None:
        if SHORTEST_WHOLE <= len(text) < SHORTEST_SECRET:
            self.short.add(text)
        for part in (text, *text.replace(";", " ").replace(",", " ").replace("=", " ").split()):
            if len(part) >= SHORTEST_SECRET:
                self.known |= {part, unquote(part), unquote_plus(part), quote(part, safe="")}
                self.known.add(quote_plus(part))

    def add_header(self, name: str, value: str) -> None:
        """What a header carries is secret, but not its name, and not a plain number."""
        if name.lower() == "cookie":
            values = [pair.partition("=")[2].strip() for pair in value.split(";")]
        else:
            values = [value, value.partition(" ")[2]]
        for one in values:
            if one and not one.isdecimal():
                self.add_whole(one)
                for part in re.split(r"[=:]", one)[1:]:
                    if part.strip() and not part.strip().isdecimal():
                        self.add_whole(part.strip())

    def add_whole(self, text: str) -> None:
        """This text and nothing of its parts."""
        if SHORTEST_WHOLE <= len(text) < SHORTEST_SECRET:
            self.short.add(text)
        elif len(text) >= SHORTEST_SECRET:
            self.known |= {text, unquote(text), unquote_plus(text), quote(text, safe="")}
            self.known.add(quote_plus(text))

    def hide(self, text: str) -> str:
        """A secret in the text is covered, and so is a text that is part of a secret."""
        if len(text) >= SHORTEST_SECRET and any(text in secret for secret in self.known):
            return MASK
        for secret in sorted(self.known, key=len, reverse=True):
            text = text.replace(secret, MASK)
        for secret in self.short:
            text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", MASK, text)
        return text

    def show(self, value: object) -> str:
        """A value from an answer, short and without secrets. Of a list only the size is told."""
        if value is None or isinstance(value, bool):
            return {None: "null", True: "true", False: "false"}[value]
        if isinstance(value, list):
            return f"a list of {len(value)}"
        if isinstance(value, dict):
            return f"an object of {len(value)}"
        hidden = self.hide(plain(value) if isinstance(value, int | Decimal) else str(value))
        short = clean(hidden if len(hidden) <= LONGEST else f"{hidden[:LONGEST]}...")
        return f'"{short}"' if isinstance(value, str) else short


def plain(number: int | Decimal) -> str:
    """Python refuses to write out very long numbers, and those become a power of ten here."""
    return str(number if isinstance(number, Decimal) else Decimal(number))
