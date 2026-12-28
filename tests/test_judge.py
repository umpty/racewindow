import pytest
from hypothesis import given
from hypothesis import strategies as st

from racewindow.expect import Difference
from racewindow.judge import (
    NO_PROBE,
    ONE_BY_ONE,
    SHORT_PROBE,
    UNANSWERED_PROBE,
    Evidence,
    Facts,
    Probe,
    Result,
    Round,
    Verdict,
    judge,
    most_at_once,
)

WRONG = (Difference("discount", 20, "==", 10),)
GOOD_PROBE = Probe((0.2, 0.2, 0.2), 0.25, 20, 0.001)


def one(**changes: object) -> Round:
    values: dict[str, object] = {
        "sent": 20, "accepted": 1, "unanswered": 0, "limited": 0, "failed": 0, "together": 20,
        "spread": 0.0004,
    }  # fmt: skip
    return Round(**{**values, **changes})  # type: ignore[arg-type]  # the fields of a round


def result(*rounds: Round, probe: Probe | None = GOOD_PROBE, **changes: object) -> Result:
    return judge(Facts("x", len(rounds), rounds=list(rounds), probe=probe, **changes))  # type: ignore[arg-type]  # the fields of the facts


def test_held_needs_rounds_that_count_and_evidence() -> None:
    held = result(one(), one())
    assert (held.verdict, held.evidence, held.at_once) == (Verdict.HELD, Evidence.PROBE, 16)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"together": 1}, "were not under way at the same time"),
        ({"together": 1, "limited": 19}, "429, 502, 503 or 504"),
        ({"accepted": 0}, "no request was accepted"),
        ({"unanswered": 1}, "no complete answer"),
        ({"handled": 1, "arrived": 0.1}, "one after another"),
    ],
)
def test_rounds_that_show_nothing_are_not_held(changes: dict[str, object], reason: str) -> None:
    found = result(one(), one(**changes), one(**changes))
    assert found.verdict is Verdict.NOT_TESTED
    assert "in 2 of 3 rounds" in found.reason
    assert reason in found.reason


def test_a_round_that_does_not_count_is_named() -> None:
    held = result(one(), one(), one(together=1))
    assert (held.verdict, held.counted) == (Verdict.HELD, 2)
    assert held.skipped.total() == 1


@pytest.mark.parametrize(
    ("probe", "reason"),
    [
        (None, NO_PROBE),
        (Probe((0.2, 0.2, 0.2), 4.0, 20, 0.001), ONE_BY_ONE),
        (Probe((0.2, 0.2, 0.2), 2.8, 20, 0.001), ONE_BY_ONE),
        (Probe((0.2, 0.2, 0.003), 0.03, 20, 0.001), SHORT_PROBE),
        (Probe((0.2, 0.2, 0.2), 0.2, 20, 0.15), SHORT_PROBE),
        (Probe((0.2, 0.2, 0.2), 0.2, 20, 0.001, 1), UNANSWERED_PROBE),
    ],
)
def test_a_probe_has_to_prove_it(probe: Probe | None, reason: str) -> None:
    found = result(one(), probe=probe)
    assert (found.verdict, found.reason) == (Verdict.NOT_TESTED, reason)
    assert found.hint


def test_one_broken_round_is_enough_whatever_else_went_wrong() -> None:
    found = result(one(), one(differences=WRONG, together=1), probe=None,
                   problem="it stopped", never_accepted=["GET /x"])  # fmt: skip
    assert (found.verdict, found.broken) == (Verdict.BROKEN, 1)
    assert found.reason == "it stopped"


def test_a_case_that_stopped_is_an_error() -> None:
    assert result(one(), problem="it stopped").verdict is Verdict.ERROR


def test_never_says_that_nothing_can_be_missed() -> None:
    assert result(*[one()] * 50).missed == pytest.approx(0.0582, abs=0.0001)


SPANS = st.lists(st.tuples(st.integers(0, 30), st.integers(0, 30)), max_size=12)


@given(SPANS)
def test_counts_what_shares_a_moment(spans: list[tuple[int, int]]) -> None:
    slow = max((sum(a <= moment < b for a, b in spans) for moment in range(31)), default=0)
    assert most_at_once(spans) == slow


@given(st.integers(2, 30), st.floats(0.1, 2), st.floats(0, 0.05))
def test_one_after_another_never_passes(count: int, work: float, delay: float) -> None:
    probe = Probe((work + delay,) * 3, count * work + delay, count, 0)
    assert probe.flaw in {ONE_BY_ONE, SHORT_PROBE}


@pytest.mark.parametrize("changes", [{"accepted": 0}, {"unanswered": 1}])
def test_a_wrong_state_without_a_good_race_is_an_error(changes: dict[str, object]) -> None:
    """Nothing accepted leaves no discount at all, and that is no coupon used twice."""
    found = result(one(), one(differences=WRONG, **changes), one())
    assert (found.verdict, found.broken) == (Verdict.ERROR, 0)
    assert found.first_unclear is not None
    assert result(one(differences=WRONG), found.first_unclear).verdict is Verdict.BROKEN
