"""The points of the last look, at 36e63ed."""

import json
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

from tests.program import Program, case
from tests.servers import Served, serve, shop_in
from tests.shop import Reply, reply
from tests.test_judge import GOOD_PROBE, one, result
from tests.test_review import Slow
from tests.test_review2 import TODAY

from racewindow.clean import Secrets
from racewindow.exchange import Answer, Exchange, Request
from racewindow.judge import Facts, Verdict, judge
from racewindow.plan import parse
from racewindow.race import Around, Runner
from racewindow.report import notes
from racewindow.scope import Pace

type Start = Callable[[AbstractContextManager[Served]], Served]


def run(program: Program, served: Served, text: str, **kinds: str) -> tuple[int, dict[str, object]]:
    code, found = program.json(program.write(served.target, text, **kinds))
    return code, next(iter(found.values()))


def told(found: dict[str, object]) -> str:
    return " ".join(found["notes"])  # type: ignore[arg-type]  # a list


def test_a_token_in_a_json_body_written_as_text_is_seen(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    answer = shop.answer

    def reads_json(method: str, target: str, body: bytes) -> Reply:
        if body.startswith(b"{"):
            return answer(method, target, f"id={json.loads(body)['id']}".encode())
        return answer(method, target, body)

    shop.answer = reads_json  # type: ignore[method-assign]  # a shop that reads JSON
    served = start(serve(shop))
    text = case("coupon", "repaired").replace(
        'body = "id={id}"',
        """body = '{"id":"{id}","token":"{unique}"}',"""
        ' headers = { Content-Type = "application/json" }',
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "value token" in str(found["summary"])


def test_request_id_in_a_body_is_no_repeat_key_but_a_name_to_look_at(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon", "repaired").replace(
        'body = "id={id}"', 'body = "id={id}&refund_request_id={id}"'
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (0, "held")
    assert "refund_request_id" in told(found)


def test_a_body_that_is_no_form_gives_no_names_from_its_text(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    answer = shop.answer

    def reads_text(method: str, target: str, body: bytes) -> Reply:
        return answer(method, target, b"id=" + body.partition(b"|")[0])

    shop.answer = reads_text  # type: ignore[method-assign]  # a shop that reads a text
    served = start(serve(shop))
    text = case("coupon", "repaired").replace(
        'body = "id={id}"', 'body = "{id}|PIN-9876", headers = { Content-Type = "text/plain" }'
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (0, "held")
    assert "PIN-9876" not in told(found)
    assert "the body" in told(found)
    assert "would not show" in told(found)


def test_several_entries_of_the_same_request_are_compared_with_the_turn(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    answer, lock, arrivals = shop.answer, threading.Lock(), []

    def guard(method: str, target: str, body: bytes) -> Reply:
        if "/faulty/withdraw" not in target:
            return answer(method, target, body)
        mine = time.monotonic()
        with lock:
            arrivals.append(mine)
        time.sleep(0.1)
        with lock:
            first = min(one for one in arrivals if abs(one - mine) < 0.05)
        if first != mine:
            return reply(200, {"ok": False, "error": "busy"})
        return answer(method, target, body)

    shop.answer = guard  # type: ignore[method-assign]  # one at a time, the rest is told 200
    served = start(serve(shop))
    text = (
        case("withdraw")
        .replace("race = {", "race = [{", 1)
        .replace(
            "times = 20 }",
            'times = 10 }, { request = "POST /faulty/withdraw", body = "id={id}", '
            "refused = 409, times = 10 }]",
        )
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")


def test_the_message_about_the_numbers_speaks_of_the_accepted_answers() -> None:
    found = result(
        one(accepted=20, at_most=1), one(accepted=20, at_most=1), one(accepted=20, at_most=1)
    )
    assert found.verdict is Verdict.NOT_TESTED
    assert "what the accepted answers say" in found.reason


def test_rounds_with_another_count_are_one_reason() -> None:
    found = result(
        one(accepted=20, at_most=1), one(accepted=19, at_most=1), one(accepted=18, at_most=1), one()
    )
    assert found.verdict is Verdict.NOT_TESTED
    assert "in 3 of 4 rounds" in found.reason


def test_a_loose_comparison_is_a_note_next_to_held() -> None:
    held = result(one(accepted=20, loose=1), one(), one(), probe=GOOD_PROBE)
    assert held.verdict is Verdict.HELD
    assert "20 requests were accepted, and 1 when they came one after another" in " ".join(
        notes(held, Secrets())
    )


def test_the_comparison_is_only_exact_for_the_same_request() -> None:
    plain = result(one(accepted=20, at_most=None), one(), one())
    assert plain.verdict is Verdict.HELD


def test_a_named_refusal_that_did_not_come_in_turn_is_told() -> None:
    facts = Facts(
        "x", 2, rounds=[one(), one()], probe=GOOD_PROBE, refusals={409}, turn_refused={403}
    )
    text = " ".join(notes(judge(facts), Secrets()))
    assert "409 did not come when the requests went one after another" in text
    facts = Facts(
        "x", 2, rounds=[one(), one()], probe=GOOD_PROBE, refusals={409}, turn_refused={409}
    )
    assert "did not come" not in " ".join(notes(judge(facts), Secrets()))


def test_what_the_probe_sends_is_not_told_as_sent_alike(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon", "repaired").replace('body = "id={id}"', 'body = "id={id}&user=zed77"')
    probe = 'probe = { request = "GET /wait?user=zed77" }\n'
    code, found = run(program, served, text.replace("[case.coupon]\n", f"[case.coupon]\n{probe}"))
    assert (code, found["verdict"]) == (0, "held")
    assert "user" not in told(found)


def test_the_names_in_the_path_are_told() -> None:
    text = """target = "http://localhost"
probe = { request = "GET /wait" }
[case.one]
before = { request = "POST /new", save = "id" }
race = { request = "POST /act/{id}", times = 2 }
after = { request = "GET /state", expect = "n >= 0" }
"""
    [one_case] = parse(text, TODAY).cases
    around = Around(
        Slow([0.0]), Pace(), Secrets(), {}, "x", time.sleep, lambda: None,
        lambda *_: None, lambda _: None,
    )  # fmt: skip
    runner = Runner(one_case, 1, around)
    step = one_case.race[0]
    pairs = [(step, Request("POST", "/act/7", (), None))] * 2
    runner.share(pairs)
    assert runner.facts.alike == {"id"}


class Guarded(Slow):
    """One request is accepted one after another, and all of them when they come together."""

    def together(self, requests: Sequence[Request]) -> Exchange:
        base = time.perf_counter_ns()
        self.left.append(self.clock[0])
        found = tuple(self.answer(one) for one in requests)
        for index, each in enumerate(found):
            each.released, each.arrived, each.done = base, base + 100 + index, base + 200 + index
        return Exchange(found, 0)

    def one(self, request: Request) -> Answer:
        found = super().one(request)
        if request.method == "POST" and request.path != "/new":
            self.turns = getattr(self, "turns", 0) + 1
            if self.turns > 1:
                found.status = 409
        return found


def test_different_requests_are_compared_with_a_note_and_no_verdict() -> None:
    now = [100.0]
    text = """target = "http://localhost"
probe = { request = "GET /wait" }
[case.one]
before = { request = "POST /new" }
race = [
  { request = "POST /a", refused = 409, times = 10 },
  { request = "POST /b", refused = 409, times = 10 },
]
after = { request = "GET /state", expect = "n >= 0" }
"""
    [one_case] = parse(text, TODAY).cases

    def sleep(seconds: float) -> None:
        now[0] += seconds

    around = Around(
        Guarded(now), Pace(lambda: now[0], sleep), Secrets(), {}, "x", sleep, lambda: None,
        lambda *_: None, lambda _: None,
    )  # fmt: skip
    found = Runner(one_case, 2, around).run()
    assert found.verdict is Verdict.HELD
    assert any(
        "accepted, and 1 when they came one after another" in n for n in notes(found, Secrets())
    )
