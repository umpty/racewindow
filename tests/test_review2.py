"""The five points of the second review of e90a5bb, and two breaks that nobody noticed."""

import datetime
import json
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from tests.program import Program, case
from tests.servers import Served, serve, shop_in
from tests.shop import Reply, reply
from tests.test_judge import GOOD_PROBE, one, result
from tests.test_review import Slow

from racewindow.clean import Secrets
from racewindow.errors import CaseError
from racewindow.exchange import Exchange, Request
from racewindow.judge import ONE_BY_ONE, Verdict
from racewindow.plan import parse
from racewindow.race import Around, Runner
from racewindow.scope import Pace

type Start = Callable[[AbstractContextManager[Served]], Served]

TODAY = datetime.date(2026, 12, 29)


def run(program: Program, served: Served, text: str, **kinds: str) -> tuple[int, dict[str, object]]:
    code, found = program.json(program.write(served.target, text, **kinds))
    return code, next(iter(found.values()))


def without_refusal(text: str) -> str:
    return text.replace(" refused = 409,", "")


def test_a_round_in_which_the_action_did_nothing_does_not_count(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """The application answers 200 and says no as soon as a crowd is there."""
    shop = shop_in(tmp_path)
    answer, lock, arrivals = shop.answer, threading.Lock(), []

    def crowded(method: str, target: str, body: bytes) -> Reply:
        if "/faulty/withdraw" not in target:
            return answer(method, target, body)
        mine = time.monotonic()
        with lock:
            arrivals.append(mine)
        time.sleep(0.1)
        with lock:
            crowd = sum(abs(one - mine) < 0.05 for one in arrivals)
        if crowd > 1:
            return reply(200, {"ok": False, "error": "too many requests"})
        return answer(method, target, body)

    shop.answer = crowded  # type: ignore[method-assign]  # a limit in front, with a 200
    served = start(serve(shop))
    code, found = run(program, served, case("withdraw"))
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "changed nothing" in str(found["summary"])


def test_a_refusal_that_nothing_names_is_not_held(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    code, found = run(program, served, without_refusal(case("coupon", "repaired")))
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "409" in str(found["summary"])
    assert "refused = 409" in str(found["summary"])
    assert "name the status of the rule" in " ".join(found["notes"])  # type: ignore[arg-type]


def test_a_refusal_that_is_named_is_held(tmp_path: Path, start: Start, program: Program) -> None:
    served = start(serve(shop_in(tmp_path)))
    assert run(program, served, case("coupon", "repaired"))[1]["verdict"] == "held"


def test_a_refusal_by_something_else_is_not_held(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """A limit in front says 403, and the rule under test says 409."""
    shop = shop_in(tmp_path)
    answer, seen = shop.answer, []

    def limited(method: str, target: str, body: bytes) -> Reply:
        if "/repaired/coupon" in target:
            seen.append(1)
            if len(seen) % 20 == 5:
                return reply(403, {})
        return answer(method, target, body)

    shop.answer = limited  # type: ignore[method-assign]  # one in twenty is stopped in front
    served = start(serve(shop))
    code, found = run(program, served, case("coupon", "repaired"))
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "403" in str(found["summary"])


def hidden_until_done(
    shop_answer: Callable[[str, str, bytes], Reply], *, as_list: bool
) -> Callable[..., Reply]:
    def answer(method: str, target: str, body: bytes) -> Reply:
        found = shop_answer(method, target, body)
        if not target.startswith("/state"):
            return found
        discount = json.loads(found.body)["discount"]
        if as_list:
            return reply(200, {"items": [{"paid": 1}] * (discount // 10)})
        return found if discount else reply(404, {})

    return answer


@pytest.mark.parametrize("as_list", [False, True])
@pytest.mark.parametrize("kind", ["faulty", "repaired"])
def test_a_state_that_is_not_there_before_the_action_is_a_start(
    as_list: bool, kind: str, tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    shop.answer = hidden_until_done(shop.answer, as_list=as_list)  # type: ignore[method-assign]  # none yet
    served = start(serve(shop))
    text = case("coupon", kind)
    if as_list:
        text = text.replace("discount == 10", "size(items) == 1 and items[0].paid == 1")
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == ((1, "broken") if kind == "faulty" else (0, "held"))


def test_the_names_in_a_message_are_not_hidden(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon", "repaired").replace(
        "race = { ", 'race = { headers = { Cookie = "session=abc12345" }, '
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "cookie session" in str(found["summary"])
    assert "session file of PHP" in " ".join(found["notes"])  # type: ignore[arg-type]  # a list
    assert "abc12345" not in json.dumps(found)


def test_a_number_in_a_header_does_not_hide_the_counts(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon").replace("race = { ", 'race = { headers = { X-Version = "20" }, ')
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (1, "broken")
    assert "(20 of 20 accepted)" in str(found["summary"])


def test_a_value_is_hidden_and_a_name_is_not() -> None:
    secrets = Secrets()
    secrets.add_header("cookie", "session=abc12345; theme=dark1")
    secrets.add_header("authorization", "Bearer tok12345")
    secrets.add_header("x-version", "20")
    assert secrets.hide("cookie session, theme and Bearer") == "cookie session, theme and Bearer"
    assert secrets.hide("abc12345 dark1 tok12345") == "*** *** ***"
    assert secrets.hide("20 of 20") == "20 of 20"
    secrets.add("20")
    assert secrets.hide("20 of 20") == "*** of ***"


class Fail(Slow):
    """A client of which the first group of each case fails in the way that is asked."""

    def __init__(self, clock: list[float], how: str) -> None:
        super().__init__(clock)
        self.how = how

    def together(self, requests: Sequence[Request]) -> Exchange:
        self.left.append(self.clock[0])
        if len(self.left) == 1:
            if self.how == "raise":
                raise CaseError("gone")
            answers = tuple(self.answer(one) for one in requests)
            for each in answers:
                each.status = 500
            return Exchange(answers, 0)
        return Exchange(tuple(self.answer(one) for one in requests), 0)


@pytest.mark.parametrize("how", ["raise", "refused"])
def test_one_group_a_second_also_after_a_group_that_failed_and_over_cases(how: str) -> None:
    now = [100.0]
    client = Fail(now, how)

    def sleep(seconds: float) -> None:
        now[0] += seconds

    case_text = """
[case.{name}]
before = {{ request = "POST /new" }}
race = {{ request = "POST /act", times = 20 }}
after = {{ request = "GET /state", expect = "n >= 0" }}
"""
    text = 'target = "http://localhost"\nprobe = { request = "GET /wait" }\n'
    text += case_text.format(name="a") + case_text.format(name="b")
    pace = Pace(lambda: now[0], sleep)
    around = Around(
        client, pace, Secrets(), {}, "x", sleep, lambda: None, lambda *_: None, lambda _: None
    )  # fmt: skip
    for one_case in parse(text, TODAY).cases:
        Runner(one_case, 1, around).run()
    gaps = [b - a for a, b in zip(client.left, client.left[1:], strict=False)]
    assert len(client.left) >= 3
    assert min(gaps) > 0.999, gaps


def test_what_all_requests_send_in_the_body_counts_like_a_header(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    for extra, word in (("&idempotency_key={unique}", "idempotency"), ("&token={unique}", "token")):
        text = case("coupon", "repaired").replace('body = "id={id}"', f'body = "id={{id}}{extra}"')
        code, found = run(program, served, text)
        assert (code, found["verdict"]) == (4, "not_tested"), extra
        assert word in str(found["summary"])
    probe = 'probe = { request = "GET /wait?token={unique}" }\n'
    text = case("coupon", "repaired").replace('body = "id={id}"', 'body = "id={id}&token={unique}"')
    code, found = run(program, served, text.replace("[case.coupon]\n", f"[case.coupon]\n{probe}"))
    assert (code, found["verdict"]) == (0, "held")


def test_what_all_requests_send_in_the_path_counts_like_a_header(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon", "repaired").replace(
        "POST /repaired/coupon", "POST /repaired/coupon?session={unique}"
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "session" in str(found["summary"])


def test_the_clock_that_shows_one_after_another_in_half_the_rounds_lowers_the_verdict() -> None:
    found = result(one(handled=1, arrived=0.1), one(handled=2, arrived=0.0001), probe=GOOD_PROBE)
    assert found.verdict is Verdict.NOT_TESTED
    assert found.reason == ONE_BY_ONE


def test_what_is_shared_is_decided_from_all_requests() -> None:
    text = """target = "http://localhost"
probe = { request = "GET /wait" }
[case.one]
race = { request = "POST /act", headers = { Cookie = "a=1" }, times = 3 }
after = { request = "GET /state", expect = "n >= 0" }
"""
    [one_case] = parse(text, TODAY).cases
    around = Around(
        Slow([0.0]), Pace(), Secrets(), {}, "x", time.sleep, lambda: None,
        lambda *_: None, lambda _: None,
    )  # fmt: skip
    runner = Runner(one_case, 1, around)
    step = one_case.race[0]

    def make(cookies: Sequence[str]) -> list[tuple[object, Request]]:
        return [(step, Request("POST", "/act", (("Cookie", value),), None)) for value in cookies]

    runner.share(make(["a=1", "a=1", "a=2"]))  # type: ignore[arg-type]  # steps
    assert runner.facts.shared == set()
    runner.share(make(["a=1", "a=1", "a=1"]))  # type: ignore[arg-type]  # steps
    assert runner.facts.shared == {"cookie a"}
