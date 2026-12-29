"""The points of the third look, at 4cd3d1a."""

import json
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from tests.program import Program, case
from tests.servers import Served, serve, shop_in
from tests.shop import Reply, reply
from tests.test_judge import GOOD_PROBE, WRONG, one, result

from racewindow.clean import Secrets
from racewindow.judge import Round, Verdict

type Start = Callable[[AbstractContextManager[Served]], Served]


def run(program: Program, served: Served, text: str, **kinds: str) -> tuple[int, dict[str, object]]:
    code, found = program.json(program.write(served.target, text, **kinds))
    return code, next(iter(found.values()))


def test_a_guard_that_answers_200_to_all_but_one_is_not_held(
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
    code, found = run(program, served, case("withdraw"))
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "accepted, and 1 when they came one after another" in str(found["summary"])


def test_a_named_refusal_is_told_next_to_held(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    code, found = run(program, served, case("coupon", "repaired"))
    assert (code, found["verdict"]) == (0, "held")
    told = " ".join(found["notes"])  # type: ignore[arg-type]  # a list
    assert "409 counted as the refusal of the rule" in told
    assert "same status cannot be told apart" in told


def test_the_names_of_what_was_sent_alike_are_told_and_never_the_values(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon", "repaired").replace('body = "id={id}"', 'body = "id={id}&user=zed77"')
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (0, "held")
    told = " ".join(found["notes"])  # type: ignore[arg-type]  # a list
    assert "not by the probe: " in told
    assert "user" in told
    assert "zed77" not in told


def test_a_text_in_json_is_compared_as_it_is(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """The race sends the token in JSON and the probe in the query: the same text."""
    shop = shop_in(tmp_path)
    answer = shop.answer

    def reads_json(method: str, target: str, body: bytes) -> Reply:
        if body.startswith(b"{"):
            form = json.loads(body)
            return answer(method, target, f"id={form['id']}".encode())
        return answer(method, target, body)

    shop.answer = reads_json  # type: ignore[method-assign]  # a shop that reads JSON
    served = start(serve(shop))
    text = case("coupon", "repaired").replace(
        'body = "id={id}"', 'json = { id = "{id}", token = "{unique}" }'
    )
    probe = 'probe = { request = "GET /wait?token={unique}" }\n'
    code, found = run(program, served, text.replace("[case.coupon]\n", f"[case.coupon]\n{probe}"))
    assert (code, found["verdict"]) == (0, "held")


def test_a_repeat_key_called_request_id_is_a_key(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path)))
    text = case("coupon", "repaired").replace(
        'body = "id={id}"', 'body = "id={id}&request_id={unique}"'
    )
    code, found = run(program, served, text)
    assert (code, found["verdict"]) == (4, "not_tested")
    assert "idempotency key" in str(found["summary"])


def test_a_part_of_a_header_is_hidden_inside_a_longer_text() -> None:
    secrets = Secrets()
    secrets.add_header("authorization", "Token token=abcd1234")
    assert secrets.hide("the field says abcd1234 here") == "the field says *** here"
    assert secrets.hide("a Token header") == "a Token header"


def test_a_wrong_state_that_did_not_change_is_unclear_and_no_fault() -> None:
    unclear: Round = one(differences=WRONG, unchanged=True)
    assert unclear.is_unclear
    assert not unclear.is_broken
    found = result(one(), unclear, one(), probe=GOOD_PROBE)
    assert (found.verdict, found.broken) == (Verdict.ERROR, 0)
