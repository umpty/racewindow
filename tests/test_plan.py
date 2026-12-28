import datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from racewindow.errors import CaseError, StopError, UsageError
from racewindow.fill import Tree, fill, in_form, in_path
from racewindow.plan import Agreement, Target, environment, parse
from racewindow.race import as_json
from racewindow.scope import Pace, allowed

TODAY = datetime.date(2026, 12, 28)
CASE = """
[case.one]
before = { request = "POST /new", save = "id" }
race = { request = "POST /act", body = "id={id}", times = 2 }
after = { request = "GET /state", expect = "a == 1" }
"""
START = 'target = "http://localhost:8000/shop"\n'
WHOLE = START + CASE


def test_reads_a_file() -> None:
    plan = parse(WHOLE, TODAY)
    assert plan.target == Target("http", "localhost", 8000, "/shop")
    [case] = plan.cases
    assert (case.together, case.race[0].path, plan.rounds) == (2, "/shop/act", 50)


def test_a_case_has_a_probe_of_its_own() -> None:
    mine = 'probe = { request = "GET /wait?s={id}" }\n'
    top = (
        START + 'probe = { request = "GET /wait" }\n' + CASE.replace("before =", mine + "before =")
    )
    [case] = parse(top, TODAY).cases
    assert case.probe is not None
    assert case.probe.path == "/shop/wait?s={id}"
    with pytest.raises(UsageError, match="is not saved before it"):
        parse(
            START
            + 'probe = { request = "GET /wait?s={id}" }\n'
            + CASE.replace('save = "id"', 'save = "other"'),
            TODAY,
        )


def test_the_environment_is_needed() -> None:
    plan = parse(WHOLE.replace("id={id}", "id={env:RW_ID}"), TODAY)
    assert environment(plan.cases, {"RW_ID": "7"}.__getitem__) == {"env:RW_ID": "7"}
    with pytest.raises(UsageError, match="RW_ID is not set"):
        environment(plan.cases, lambda _: None)


REPLACED = [
    ('target = "http://localhost:8000/shop"', "", "target is missing"),
    ("localhost:8000/shop", "user:pass@localhost", "user or password"),
    ("http://localhost:8000/shop", "ftp://localhost", "has to look like"),
    ("http://localhost:8000/shop", "localhost:8000", "has to look like"),
    ("localhost:8000/shop", "localhost:99999", "has to look like"),
    ("localhost:8000/shop", "localhost:0", "has to look like"),
    ("localhost:8000/shop", "local host", "has to look like"),
    ("localhost:8000/shop", "localhost/?a=1", "has to look like"),
    ("localhost:8000/shop", "localhost/{env:X}", "has to look like"),
    ("times = 2", "times = 31", "whole number from 1 to 30"),
    ("times = 2", "times = 1", "sends 1 requests at once"),
    ("times = 2", "times = true", "whole number"),
    ("times = 2", "tims = 2", "did you mean times"),
    ("POST /act", "POST http://other.example/", "a path on the target"),
    ("POST /act", "BREW /act", "a path on the target"),
    ("POST /act", "POST /a b", "a path on the target"),
    ("POST /act", "POST /a#b", "has a # in it"),
    ("POST /act", "POST /act/{other}", "is not saved before it"),
    ("GET /state", "GET /state/{n}", "has its own of"),
    ("a == 1", "a == {nothing}", "is not saved before it"),
    ("a == 1", "a", "cannot read the expectation"),
    ('save = "id"', 'save = "n"', "cannot use the name n"),
    ('save = "id"', 'save = "a b"', "cannot use the name"),
    ('save = "id"', "save = 3", "has to be a name"),
    ('save = "id"', "save = ['id', 3]", "has to be a name"),
    ("times = 2", 'times = 2, headers = { Host = "x" }', "is set by racewindow itself"),
    ("times = 2", 'times = 2, headers = { A = "x\\r\\nB: y" }', "plain ASCII on one line"),
    ("times = 2", 'times = 2, headers = { "A B" = "x" }', "no header can have"),
    ("times = 2", 'times = 2, headers = { A = "x", a = "y" }', "is there twice"),
    ("times = 2", "times = 2, headers = 3", "has to be a table"),
    ("times = 2", "times = 2, json = {}", "not next to json"),
    ("times = 2", "times = 2, status = 99", "has to be a status"),
    ("times = 2", "times = 2, status = []", "has to be a status"),
    ("[case.one]", '[case."a b"]', "has to be letters"),
    ("[case.one]", "[case.one]\nafterwards = 1", "did you mean after"),
    (CASE, "", "there is no case"),
    (START, START + "rounds = 1001\n", "from 1 to 1000"),
    (START, START + "timeout = 0\n", "from 0.1 to 120"),
    (START, START + "http = '3'\n", "has to be 'auto', '1.1' or '2'"),
    (START, START + "probe = 3\n", "probe has to be a table"),
    (START, START + "case = 3\n", "it is no TOML"),
    (START, START + "x = [\n", "it is no TOML"),
    ('before = { request = "POST /new", save = "id" }',
     ('before = [{ request = "GET /", save = "id" }, '
     '{ request = "GET /", save = "id", each = true }]'),
     "both once and for each"),
    ('before = { request = "POST /new", save = "id" }',
     "before = [" + '{ request = "GET /", save = "id" },' * 11 + "]", "more than 10"),
]  # fmt: skip


@pytest.mark.parametrize(("old", "new", "problem"), REPLACED)
def test_refuses_a_file_that_is_wrong(old: str, new: str, problem: str) -> None:
    assert old in WHOLE
    with pytest.raises(UsageError) as error:
        parse(WHOLE.replace(old, new, 1), TODAY)
    assert problem in str(error.value)


@given(st.text(max_size=100))
def test_any_text_is_refused_with_a_reason(text: str) -> None:
    with pytest.raises(UsageError):
        parse(text, TODAY)


def test_fills_in_for_the_place() -> None:
    values = {"a": "x&y/z é"}
    assert fill("/p/{a}", values, in_path) == "/p/x%26y%2Fz%20%C3%A9"
    assert fill("a={a}&b={b}", {**values, "b": 3}, in_form) == "a=x%26y%2Fz+%C3%A9&b=3"
    assert fill('{"a": 1} {unknown', values) == '{"a": 1} {unknown'
    with pytest.raises(CaseError):
        fill("{a}", {"a": [1]})


def test_json_keeps_its_types() -> None:
    tree = Tree({"id": "{id}", "text": "no {id}", "list": ["{flag}", 1.5], "n": None})
    filled = tree.filled({"id": Decimal("10.50"), "flag": True})
    assert as_json(filled) == '{"id": 10.50, "text": "no 10.50", "list": [true, 1.5], "n": null}'
    assert tree.places() == {"id", "flag"}


HERE = Target("http", "shop.test", 80, "")


def agreed(host: str = "shop.test", until: datetime.date = TODAY) -> Agreement:
    return Agreement(host, "Kim", until)


@pytest.mark.parametrize("address", ["127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1"])
def test_this_machine_needs_no_agreement(address: str) -> None:
    assert allowed(HERE, None, TODAY, lambda *_: [address]) == [address]


@pytest.mark.parametrize(
    "address",
    ["10.0.0.1", "192.168.1.1", "172.17.0.2", "169.254.169.254", "0.0.0.0", "::", "fe80::1",  # noqa: S104 - refused
     "::ffff:10.0.0.1", "8.8.8.8", "2001:db8::1"],
)  # fmt: skip
def test_every_other_address_does(address: str) -> None:
    with pytest.raises(UsageError, match="is not this machine"):
        allowed(HERE, None, TODAY, lambda *_: ["127.0.0.1", address])
    assert allowed(HERE, agreed(), TODAY, lambda *_: [address]) == [address]


def test_an_agreement_is_for_one_host_and_ends() -> None:
    with pytest.raises(UsageError, match="the agreement is for"):
        allowed(HERE, agreed("test"), TODAY, lambda *_: ["10.0.0.1"])
    with pytest.raises(UsageError, match="ended on"):
        allowed(HERE, agreed(until=datetime.date(2026, 12, 27)), TODAY, lambda *_: ["10.0.0.1"])


def test_a_name_without_an_address() -> None:
    with pytest.raises(StopError, match="has no address"):
        allowed(HERE, None, TODAY, lambda *_: [])
    with pytest.raises(StopError, match="has no address"):
        allowed(Target("http", "nowhere.invalid", 80, ""), None, TODAY)


def test_one_group_a_second() -> None:
    now, slept = [100.0], []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    pace = Pace(lambda: now[0], sleep)
    pace.wait()
    now[0] += 0.25
    pace.wait()
    pace.later(7)
    pace.wait()
    assert slept == [0.75, 7]
