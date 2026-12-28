"""Every way in which the review of 46e49aa got held, exit 0, from faulty code."""

import datetime
import json
import socket
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from tests.program import Program, case
from tests.servers import Served, changing, listen, serve, serve_two, shop_in
from tests.shop import Reply, reply

from racewindow import cli
from racewindow.clean import Secrets
from racewindow.exchange import Answer, Exchange, Request
from racewindow.expect import read
from racewindow.judge import Verdict
from racewindow.plan import Step, parse
from racewindow.race import Around, Runner, repair, seen
from racewindow.scope import Pace

type Start = Callable[[AbstractContextManager[Served]], Served]

SECOND = 1_000_000_000


def verdict(
    program: Program, served: Served, text: str, **kinds: str
) -> tuple[int, dict[str, object]]:
    code, found = program.json(program.write(served.target, text, **kinds))
    return code, next(iter(found.values()))


def with_race(text: str, extra: str) -> str:
    return text.replace("race = { ", f"race = {{ {extra}, ", 1)


def test_the_clock_cannot_make_a_shared_cookie_held(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path, tells_times=True)))
    text = with_race(case("coupon", "repaired"), 'headers = { Cookie = "s=1" }')
    code, found = verdict(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "cookie s" in str(found["summary"])


def test_an_action_that_did_nothing_is_not_held(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """A misspelled field: the answer is 200 and says no."""
    shop = shop_in(tmp_path)
    answer = shop.answer

    def refuses(method: str, target: str, body: bytes) -> Reply:
        if "/repaired/withdraw" in target:
            return reply(200, {"ok": False, "error": "amount is missing"})
        return answer(method, target, body)

    shop.answer = refuses  # type: ignore[method-assign]  # the same, and it does nothing
    served = start(serve(shop))
    code, found = verdict(program, served, case("withdraw", "repaired"))
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "changed nothing" in str(found["summary"])


@pytest.mark.parametrize("on", ["/state", "/faulty/coupon"])
def test_an_answer_from_a_cache_is_an_error(
    on: str, tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    answer = shop.answer

    def cached(method: str, target: str, body: bytes) -> Reply:
        found = answer(method, target, body)
        return (
            Reply(found.status, found.body, (*found.headers, ("Age", "30")))
            if on in target
            else found
        )

    shop.answer = cached  # type: ignore[method-assign]  # the same, with an age
    served = start(serve(shop))
    code, found = verdict(program, served, case("coupon"))
    assert (code, found["verdict"]) == (3, "error")
    assert "answered from a cache" in str(found["summary"])


def test_every_request_says_that_it_wants_no_cache(program: Program) -> None:
    heads: list[bytes] = []
    inner = changing()

    def script(connection: socket.socket) -> None:
        heads.append(connection.recv(65536, socket.MSG_PEEK))
        inner(connection)

    text = '[case.one]\nbefore = { request = "POST /new" }\n'
    text += 'race = { request = "POST /act", times = 2 }\n'
    text += 'after = { request = "GET /state", expect = "n >= 0" }\n'
    with listen(script) as port:
        program.run("run", program.write(f"http://127.0.0.1:{port}", text, probe=""))
    sent = [one for one in heads if one]
    assert len(sent) > 10
    assert all(b"cache-control: no-cache" in one.lower() for one in sent)


@pytest.mark.parametrize(
    "extra",
    [
        'headers = { Authorization = "Bearer abc" }',
        'headers = { Cookie = "sid=1; n={n}" }',
        'headers = { X-Tenant = "7" }',
    ],
)
def test_whatever_the_racing_requests_share_has_to_reach_the_probe(
    extra: str, tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = with_race(case("coupon", "repaired"), extra)
    code, found = verdict(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "does not send" in str(found["summary"])
    name = {"Authorization": "authorization", "Cookie": "cookie sid", "X-Tenant": "x-tenant"}
    assert name[extra.split("{ ")[1].split(" =", maxsplit=1)[0]] in str(found["summary"]).lower()


@pytest.mark.parametrize(
    ("extra", "probe"),
    [
        ('headers = { Authorization = "Bearer abc" }', 'Authorization = "Bearer abc"'),
        ('headers = { Cookie = "sid=1; n={n}" }', 'Cookie = "sid=1"'),
        ('headers = { X-Tenant = "7" }', 'X-Tenant = "7"'),
    ],
)
def test_a_probe_that_sends_the_same_is_held(
    extra: str, probe: str, tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = with_race(case("coupon", "repaired"), extra)
    probed = text.replace(
        "[case.coupon]\n",
        f'[case.coupon]\nprobe = {{ request = "GET /wait", headers = {{ {probe} }} }}\n',
    )
    code, found = verdict(program, served, probed)
    assert (code, found["verdict"]) == (0, "held")


def test_one_idempotency_key_for_all_is_not_held(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = with_race(case("coupon", "repaired"), 'headers = { Idempotency-Key = "{unique}" }')
    probe = 'probe = { request = "GET /wait", headers = { Idempotency-Key = "{unique}" } }\n'
    code, found = verdict(
        program, served, text.replace("[case.coupon]\n", f"[case.coupon]\n{probe}")
    )
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "one idempotency key" in str(found["summary"])
    own = with_race(case("coupon", "repaired"), 'headers = { Idempotency-Key = "{unique}-{n}" }')
    assert verdict(program, served, own)[1]["verdict"] == "held"


def test_a_state_from_an_earlier_round_is_an_error_of_the_case(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """before gives the same account again, so what the last round did is still there."""
    shop = shop_in(tmp_path)
    answer, first = shop.answer, []

    def same(method: str, target: str, body: bytes) -> Reply:
        found = answer(method, target, body)
        if method == "POST" and target == "/new":
            first.append(found)
            return first[0]
        return found

    shop.answer = same  # type: ignore[method-assign]  # the same account every time
    served = start(serve(shop))
    code, found = verdict(program, served, case("coupon", "repaired"))
    assert (code, found["verdict"]) == (3, "error")
    assert "before does not make a fresh state" in str(found["summary"])
    assert "discount" in str(found["summary"])


class Slow:
    """A client of which the connecting takes long, and which tells when a group left."""

    def __init__(self, clock: list[float]) -> None:
        self.clock, self.posts = clock, 0
        self.left: list[float] = []

    def answer(self, request: Request, seconds: float = 0.0) -> Answer:
        if request.path == "/new":
            self.posts = 0
        elif request.method == "POST":
            self.posts += 1
        body = b'{"n": %d}' % self.posts
        start = time.perf_counter_ns()
        return Answer(start, start + 1, start + int(seconds * SECOND) + 2, 200, [], bytearray(body))

    def one(self, request: Request) -> Answer:
        return self.answer(request, 0.2 if request.path == "/wait" else 0.0)

    def together(self, requests: Sequence[Request]) -> Exchange:
        if not self.left:
            self.clock[0] += 0.045 * len(requests)
        self.left.append(self.clock[0])
        return Exchange(tuple(self.answer(one) for one in requests), 0)


def test_one_group_a_second_counts_from_when_the_group_left() -> None:
    now = [100.0]
    client = Slow(now)

    def sleep(seconds: float) -> None:
        now[0] += seconds

    text = """target = "http://localhost"
probe = { request = "GET /wait" }
[case.one]
before = { request = "POST /new" }
race = { request = "POST /act", times = 20 }
after = { request = "GET /state", expect = "n >= 0" }
"""
    [one] = parse(text, datetime.date(2026, 12, 29)).cases
    around = Around(
        client, Pace(lambda: now[0], sleep), Secrets(), {}, "x", sleep, lambda: None,
        lambda *_: None, lambda _: None,
    )  # fmt: skip
    Runner(one, 3, around).run()
    assert len(client.left) == 4
    gaps = [b - a for a, b in zip(client.left, client.left[1:], strict=False)]
    assert min(gaps) > 0.999


def test_pace_waits_from_the_moment_that_the_bytes_left() -> None:
    now = [100.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    pace = Pace(lambda: now[0], sleep)
    pace.wait()
    now[0] += 0.9
    pace.left(0.0)
    now[0] += 0.25
    pace.wait()
    pace.later(7)
    pace.wait()
    assert slept == [pytest.approx(0.75), pytest.approx(7)]


STEP = Step("POST", "/a", (), None, None)


def answers(count: int, **times: int) -> Exchange:
    given = [Answer(status=200, **times) for _ in range(count)]  # type: ignore[arg-type]  # times
    return Exchange(tuple(given), 0)


def test_answers_that_came_before_the_last_byte_were_not_under_way() -> None:
    """A refusal of a proxy: the answer came at 50 ms, the last byte left at 100 ms."""
    early = seen([STEP] * 5, answers(5, released=100, arrived=50, done=60), ())
    assert early.together == 0
    assert early.flaw == "the requests were not under way at the same time"


def test_answers_that_came_after_the_last_byte_were_under_way() -> None:
    late = seen([STEP] * 5, answers(5, released=100, arrived=150, done=160), ())
    assert (late.together, late.flaw) == (5, None)


def test_requests_that_do_not_share_a_moment_were_not_under_way() -> None:
    given = [
        Answer(status=200, released=100 * n, arrived=100 * n + 50, done=100 * n + 60)
        for n in range(5)
    ]
    one_by_one = seen([STEP] * 5, Exchange(tuple(given), 0), ())
    assert one_by_one.together == 1


ODD = [
    ("header", "a\r\nb: c"), ("header", "\u00e9"), ("header", "\ud800"),
    ("path", "\ud800"), ("body", "\ud800"),
]  # fmt: skip
PLACES = {
    "header": 'headers = { X = "{sid}" }, body = "id={id}"',
    "path": 'request = "POST /repaired/coupon?x={sid}", body = "id={id}"',
    "body": 'body = "id={id}&x={sid}"',
}


@pytest.mark.parametrize("two", [False, True])
@pytest.mark.parametrize("odd", ODD)
def test_a_saved_value_that_cannot_be_sent_ends_the_case_with_3(
    odd: tuple[str, str], two: bool, tmp_path: Path, start: Start, program: Program
) -> None:
    where, value = odd
    shop = shop_in(tmp_path)
    answer = shop.answer

    def saves(method: str, target: str, body: bytes) -> Reply:
        found = answer(method, target, body)
        if method == "POST" and target == "/new":
            return reply(200, {"id": json.loads(found.body)["id"], "sid": value})
        return found

    shop.answer = saves  # type: ignore[method-assign]  # an answer with an odd value
    served = start(serve_two(shop) if two else serve(shop))
    request = 'request = "POST /repaired/coupon", ' if where != "path" else ""
    text = f"""
[case.coupon]
before = {{ request = "POST /new", save = ["id", "sid"] }}
race = {{ {request}{PLACES[where]}, times = 20 }}
after = {{ request = "GET /state?id={{id}}", expect = "discount == 10" }}
"""
    top = 'http = "2"\n' if two else ""
    done = program.run("run", program.write(served.target, text, top=top))
    assert done.returncode == 3, done.stdout + done.stderr
    assert "Traceback" not in done.stderr


def test_an_unexpected_exception_is_no_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_: object) -> int:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(cli.Run, "go", fail)
    monkeypatch.setattr(sys, "argv", ["racewindow", "run", "x"])
    assert cli.main() == 3
    err = capsys.readouterr().err
    assert "RuntimeError" in err
    assert "secret detail" not in err


def test_a_clock_in_one_answer_of_a_round_is_no_clock() -> None:
    given = [Answer(status=200, released=100, arrived=150, done=160) for _ in range(5)]
    given[0].headers.append(("racewindow-handled", "1.0 2.0"))
    assert seen([STEP] * 5, Exchange(tuple(given), 0), ()).handled is None


def test_a_probe_answered_with_an_error_when_together_is_an_error(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    answer, calls = shop.answer, []

    def breaks(method: str, target: str, body: bytes) -> Reply:
        if target == "/wait":
            calls.append(1)
            if len(calls) > 2:
                return reply(500, {})
        return answer(method, target, body)

    shop.answer = breaks  # type: ignore[method-assign]  # the group of probes fails
    served = start(serve(shop))
    code, found = verdict(program, served, case("coupon", "repaired"))
    assert (code, found["verdict"]) == (3, "error")
    assert "answered 500" in str(found["summary"])


def test_a_header_value_is_a_secret_in_what_is_told(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    answer = shop.answer

    def tells(method: str, target: str, body: bytes) -> Reply:
        found = answer(method, target, body)
        if target.startswith("/state"):
            return reply(200, {**json.loads(found.body), "note": "hunter22"})
        return found

    shop.answer = tells  # type: ignore[method-assign]  # the state tells the key
    served = start(serve(shop))
    text = case("coupon", "repaired").replace(
        'expect = "discount == 10"', """expect = 'discount == 10 and note == "other"'"""
    )
    text = with_race(text, 'headers = { X-Key = "hunter22" }')
    probe = 'probe = { request = "GET /wait", headers = { X-Key = "hunter22" } }\n'
    done = program.run("run", "--json", program.write(served.target, text, probe=probe))
    assert "hunter22" not in done.stdout
    assert "***" in done.stdout


def test_short_secrets_are_hidden_as_well() -> None:
    secrets = Secrets()
    secrets.add("777")
    assert secrets.hide("777") == "***"
    assert secrets.hide("cookie 777 here") == "cookie *** here"
    assert secrets.hide("17770") == "17770"
    assert secrets.show("777") == '"***"'


def test_the_agreement_is_looked_at_before_a_group_leaves(
    tmp_path: Path, start: Start, program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = shop_in(tmp_path)
    served = start(serve(shop))
    last = datetime.date(2026, 12, 30)
    path = program.write(served.target, case("coupon", "repaired"))
    agreement = f'\n[agreement]\nhost = "127.0.0.1"\nby = "Kim, operations"\nuntil = {last}\n'
    path.write_text(path.read_text() + agreement)

    def today() -> datetime.date:
        news = sum(target == "/new" for _, target in shop.seen)
        return last + datetime.timedelta(days=news >= 4)

    monkeypatch.setattr(cli, "today", today)
    monkeypatch.setattr(sys, "argv", ["racewindow", "run", str(path)])
    assert cli.main() == 2
    sent = [target for _, target in shop.seen if "coupon" in target]
    assert len(sent) == 20  # only the turn


def test_the_advice_for_a_limit_names_the_parent_row() -> None:
    [one] = parse(
        'target = "http://localhost"\n[case.a]\nrace = { request = "POST /a", times = 2 }\n'
        'after = { request = "GET /a", expect = "uses <= 3" }\n',
        datetime.date(2026, 12, 29),
    ).cases
    assert "the row that the counted rows belong to" in repair(one)


def test_a_balance_that_is_used_up_gets_the_advice_for_a_limit() -> None:
    assert read("balance == 0").is_limit
    assert not read("discount == 10").is_limit


def test_the_verdicts_are_known() -> None:
    assert Verdict.HELD.value == "held"
