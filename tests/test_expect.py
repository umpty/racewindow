import contextlib
import json
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from racewindow.clean import Secrets, clean
from racewindow.errors import CaseError, UsageError
from racewindow.expect import differences, document, read


def told(text: str, content: str, **saved: object) -> list[str]:
    found = differences(read(text), document(content.encode(), "GET /x"), saved, "GET /x")
    return [one.told(Secrets()) for one in found]


@pytest.mark.parametrize(
    ("text", "content"),
    [
        ("discount == 10", '{"discount": 10}'),
        ("discount == 10", '{"discount": 10.0}'),
        ("a.b[1].c >= -1.5", '{"a": {"b": [0, {"c": -1.5}]}}'),
        ("size(items) <= 1 and total == paid", '{"items": [1], "total": 3, "paid": 3}'),
        ("$ == 7", "7"),
        ("$[0] == 'x'", '["x"]'),
        ('$["odd key"] == "x y"', '{"odd key": "x y"}'),
        ("number(balance) >= 0", '{"balance": "0.00"}'),
        ("paid == null", '{"paid": null}'),
        ("paid != null", '{"paid": 3}'),
        ("done == true and size(name) == 2", '{"done": true, "name": "ab"}'),
        ("size == 3", '{"size": 3}'),
        ("total == {before}", '{"total": 0.30}'),
        ("0 <= stock", '{"stock": 0}'),
        ("x < 100000000000000000000000000001", '{"x": 100000000000000000000000000000}'),
    ],
)
def test_holds(text: str, content: str) -> None:
    assert told(text, content, before=Decimal("0.3")) == []


@pytest.mark.parametrize(
    ("text", "content", "found"),
    [
        ("discount == 10", '{"discount": 30}', ["discount is 30, expected 10"]),
        ("balance >= 0", '{"balance": -0.1}', ["balance is -0.1, expected >= 0"]),
        ("paid == null", '{"paid": 5}', ["paid is 5, expected null"]),
        ("state != 'sent'", '{"state": "sent"}', ['state is "sent", expected not "sent"']),
        ("size(a) < 2 and b == 1", '{"a": [1, 2], "b": 2}',
         ["size(a) is 2, expected < 2", "b is 2, expected 1"]),
        ("a == b", '{"a": [1], "b": [2, 3]}', ["a is a list of 1, expected a list of 2"]),
        ("a == b", '{"a": {}, "b": {"c": 1}}', ["a is an object of 0, expected an object of 1"]),
        ("x == 1", '{"x": 1.0000000000000000000000000001}',
         ["x is 1.0000000000000000000000000001, expected 1"]),
        ("done == true", '{"done": false}', ["done is false, expected true"]),
    ],
)  # fmt: skip
def test_tells_the_difference(text: str, content: str, found: list[str]) -> None:
    assert told(text, content) == found


@pytest.mark.parametrize(
    ("text", "content", "problem"),
    [
        ("discount == 10", '{"discount": "10"}', "text with number"),
        ("done == 1", '{"done": true}', "true or false with number"),
        ("discount >= 10", '{"discount": "10"}', "needs numbers"),
        ("paid >= 0", '{"paid": null}', "needs numbers"),
        ("a.b == 1", '{"a": 1}', "has no a.b"),
        ("a[1] == 1", '{"a": [1]}', "has no a[1]"),
        ("a.b == 1", '{"a": [1]}', "has no a.b"),
        ("size(a) == 1", '{"a": 1}', "has no size"),
        ("number(a) == 1", '{"a": "1e5"}', "is no number"),
        ("number(a) == 1", '{"a": "\u0661"}', "is no number"),
        ("number(a) == 1", '{"a": []}', "is no number"),
        ("a == 1", "<html>", "did not answer with JSON"),
        ("a == 1", "", "did not answer with JSON"),
        ("a == 1", '{"a": NaN}', "did not answer with JSON"),
        ("a == 1", "[" * 100_000, "did not answer with JSON"),
        ("a == 1", '{"a": ' + "9" * 5000 + "}", "did not answer with JSON"),
    ],
)
def test_never_guesses(text: str, content: str, problem: str) -> None:
    with pytest.raises(CaseError) as error:
        told(text, content)
    assert problem in str(error.value)


@pytest.mark.parametrize(
    "text",
    ["", "a", "a ==", "== 1", "a = 1", "1 == 1", "a == 1 or b == 2", "a == 1 and", "a == b c",
     "a == '", "size(a == 1", "size() == 1", "a.b. == 1", "a == 1.2.3", "a == 1x", "a[x] == 1",
     "a == 1; b", "len(a) == 1", "a == 1\nb == 2", "'a' == {b}"],
)  # fmt: skip
def test_refuses_what_it_cannot_read(text: str) -> None:
    with pytest.raises(UsageError):
        read(text)


@given(st.text(max_size=60))
def test_any_text_is_read_or_refused(text: str) -> None:
    with contextlib.suppress(UsageError):
        assert read(text).comparisons


VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(), inner, max_size=3),
    max_leaves=8,
)


@given(VALUES, st.sampled_from(["==", "!=", "<", ">="]), VALUES)
def test_any_answer_is_compared_or_refused(left: object, sign: str, right: object) -> None:
    content = json.dumps({"a": left, "b": right})
    try:
        for line in told(f"a {sign} b", content):
            assert clean(line) == line
    except CaseError:
        pass


@given(st.binary(max_size=80))
def test_any_bytes_are_read_or_refused(body: bytes) -> None:
    with contextlib.suppress(CaseError):
        document(body, "GET /x")


def test_hides_what_steers_a_terminal() -> None:
    assert clean("a\x1b[2J\u202eb\u200b\nc") == "a\\u{1b}[2J\\u{202e}b\\u{200b}\\u{a}c"


def test_hides_parts_of_a_secret() -> None:
    secrets = Secrets()
    secrets.add("session=s%3Aabcdef; other=1")
    assert secrets.hide("it is s:abcdef here") == "it is *** here"
    assert secrets.show("abcdef") == '"***"'
    assert secrets.show(10) == "10"


def test_a_long_text_is_cut() -> None:
    assert len(Secrets().show("x" * 5000)) < 100


def test_a_very_long_number_is_shown() -> None:
    assert Secrets().show(10**5000).startswith("1E+") or "..." in Secrets().show(10**5000)
