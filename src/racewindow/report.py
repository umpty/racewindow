"""Turns results into text for people, JSON for programs and JUnit for a pipeline."""

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass

from racewindow.clean import Secrets, clean
from racewindow.judge import Evidence, Result, Round, Verdict
from racewindow.plan import Case, Plan

FORMAT = 1
COLORS = {
    Verdict.HELD: "32",
    Verdict.BROKEN: "1;31",
    Verdict.NOT_TESTED: "33",
    Verdict.ERROR: "31",
}
WORDS = {Verdict.BROKEN: "BROKEN"}
WIDTH = max(len(one) for one in Verdict)


@dataclass(frozen=True, slots=True)
class About:
    """The run as a whole."""

    version: str
    target: str
    address: str
    http: str
    started: str


def seconds(value: float) -> str:
    milliseconds = value * 1000
    if milliseconds < 0.1:  # noqa: PLR2004 - below this one digit says nothing
        return f"{milliseconds:.2f} ms"
    return f"{milliseconds:.1f} ms" if milliseconds < 1000 else f"{value:.1f} s"  # noqa: PLR2004 - a second


def counted(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def summary(result: Result, secrets: Secrets) -> str:
    """The one line that says it all."""
    if result.verdict is Verdict.HELD:
        together = result.rounds[0].sent
        text = f"{counted(result.counted, 'round')}, {together} requests"
        if result.arrived is not None:
            text += f" arrived within {seconds(result.arrived)}"
        else:
            text += f" sent within {seconds(result.spread or 0)}"
        return f"{text} (median), at least {result.at_once} handled at once"
    if result.verdict is Verdict.BROKEN:
        if result.in_turn:
            told = "; ".join(one.told(secrets) for one in result.in_turn)
            return f"{told}, already when the requests came one after another"
        first = result.first_broken
        if first is not None:
            told = "; ".join(one.told(secrets) for one in first.differences)
            accepted = f"{first.accepted} of {first.sent} accepted"
            rounds = counted(len(result.rounds), "round")
            return f"{told} ({accepted}), in {result.broken} of {rounds}"
    return result.reason


def held_notes(result: Result) -> list[str]:
    """What next to held is worth a look, and is no verdict."""
    found: list[str] = []
    if result.refusals:
        named = ", ".join(map(str, result.refusals))
        found.append(
            f"{named} counted as the refusal of the rule: a limit in front with the same "
            "status cannot be told apart"
        )
        if result.refusal_unseen:
            found.append(f"{named} did not come when the requests went one after another")
    if result.alike:
        found.append(
            "sent alike by all requests, and not by the probe: "
            + clean(", ".join(result.alike))
            + " (a lock on one of them would not show)"
        )
    loose = [one for one in result.rounds if one.loose is not None and one.accepted > one.loose]
    if loose and not any(one.differences for one in loose):
        most = max(loose, key=lambda one: one.accepted)
        found.append(
            f"{most.accepted} requests were accepted, and {most.loose} when they came one "
            "after another"
        )
    for flaw, times in result.skipped.most_common():
        found.append(f"{times} of {counted(len(result.rounds), 'round')} not counted: {flaw}")
    return found


def notes(result: Result, secrets: Secrets) -> list[str]:
    """What else there is to know, each on its own line."""
    found: list[str] = []
    if result.verdict is Verdict.BROKEN:
        if result.reason:
            found.append(f"stopped: {result.reason}")
        if result.repair and not result.in_turn:
            found.append(f"usual repair: {result.repair}")
        return found
    if (unclear := result.first_unclear) is not None:
        told = "; ".join(one.told(secrets) for one in unclear.differences)
        found.append(f"the state was wrong after that: {told}")
    if result.hint:
        found.append(result.hint)
    if result.verdict is Verdict.HELD:
        found += held_notes(result)
    for name, amount in (
        ("answered with a server error", sum(one.failed for one in result.rounds)),
        ("answered with 429, 502, 503 or 504", sum(one.limited for one in result.rounds)),
    ):
        if amount:
            sent = sum(one.sent for one in result.rounds)
            found.append(f"{amount} of {counted(sent, 'request')} {name}")
    return found


def lines(result: Result, secrets: Secrets, width: int, *, has_color: bool) -> str:
    word = WORDS.get(result.verdict, result.verdict.value).ljust(WIDTH)
    if has_color:
        word = f"\x1b[{COLORS[result.verdict]}m{word}\x1b[0m"
    text = f"{result.name.ljust(width)}  {word}  {secrets.hide(summary(result, secrets))}\n"
    margin = " " * (width + WIDTH + 4)
    return text + "".join(f"{margin}{secrets.hide(note)}\n" for note in notes(result, secrets))


def of_round(one: Round, secrets: Secrets) -> dict[str, object]:
    return {
        "broken": one.is_broken,
        "unclear": one.is_unclear,
        "found": [each.told(secrets) for each in one.differences],
        "not_counted": one.flaw,
        "sent": one.sent,
        "accepted": one.accepted,
        "unanswered": one.unanswered,
        "server_errors": one.failed,
        "limited": one.limited,
        "sent_within_ms": round(one.spread * 1000, 4),
        "arrived_within_ms": None if one.arrived is None else round(one.arrived * 1000, 4),
        "under_way_at_once": one.together,
        "handled_at_once": one.handled,
    }


def of_case(result: Result, secrets: Secrets) -> dict[str, object]:
    spread, arrived, missed = result.spread, result.arrived, result.missed
    return {
        "name": result.name,
        "verdict": result.verdict.value.replace(" ", "_"),
        "summary": secrets.hide(summary(result, secrets)),
        "notes": [secrets.hide(note) for note in notes(result, secrets)],
        "broken_in_turn": bool(result.in_turn),
        "rounds_planned": result.planned,
        "rounds_run": len(result.rounds),
        "rounds_counted": result.counted,
        "rounds_broken": result.broken,
        "sent_within_ms": None if spread is None else round(spread * 1000, 4),
        "arrived_within_ms": None if arrived is None else round(arrived * 1000, 4),
        "handled_at_once": result.at_once,
        "evidence": result.evidence.value if isinstance(result.evidence, Evidence) else None,
        "chance_not_excluded": None if missed is None else round(missed, 4),
        "rounds": [of_round(one, secrets) for one in result.rounds],
    }


def document(
    about: About, results: Sequence[Result], secrets: Secrets, code: int
) -> dict[str, object]:
    return {
        "format": FORMAT,
        "racewindow": about.version,
        "target": about.target,
        "address": about.address,
        "http": about.http,
        "started": about.started,
        "exit_code": code,
        "cases": [of_case(one, secrets) for one in results],
    }


def junit(about: About, results: Sequence[Result], secrets: Secrets) -> bytes:
    """What was not tested counts as an error: a pipeline shows skipped tests as fine."""
    failures = sum(one.verdict is Verdict.BROKEN for one in results)
    errors = sum(one.verdict in {Verdict.ERROR, Verdict.NOT_TESTED} for one in results)
    totals = {"tests": str(len(results)), "failures": str(failures), "errors": str(errors)}
    top = ET.Element("testsuites", totals)
    suite = ET.SubElement(
        top, "testsuite", {"name": "racewindow", "timestamp": about.started, **totals}
    )
    for one in results:
        case = ET.SubElement(suite, "testcase", {"classname": "racewindow", "name": one.name})
        text = secrets.hide(summary(one, secrets))
        details = "\n".join([text, *(secrets.hide(note) for note in notes(one, secrets))])
        if one.verdict is Verdict.HELD:
            ET.SubElement(case, "system-out").text = details
        else:
            name = "failure" if one.verdict is Verdict.BROKEN else "error"
            kind = one.verdict.value.replace(" ", "_")
            ET.SubElement(case, name, {"type": kind, "message": text}).text = details
    ET.indent(top)
    text = ET.tostring(top, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{text}\n'.encode()


def planned(plan: Plan, cases: Sequence[Case], address: str, rounds: int) -> str:
    """What a run would send. Nothing is sent for it."""
    text = [f"{plan.target} at {address}"]
    if plan.agreement:
        agreement = plan.agreement
        text.append(f"agreed by {clean(agreement.by)}, until {agreement.until}")
    for case in cases:
        text.append(f"{case.name}, 1 time one after another, before once more, and {rounds} rounds")
        for before in case.before:
            each = f", for each of the {case.together}" if before.is_for_each else ""
            text.append(f"  before  {before.shown}{each}")
        text += [f"  race    {racer.shown}, {racer.times} at once" for racer in case.race]
        text += [f"  after   {one.shown}: {clean(one.expectation.text)}" for one in case.after]
        if case.probe:
            text.append(f"  probe   {case.probe.shown}, 3 alone and {case.together} at once")
        else:
            text.append("  probe   none, so it cannot be called held")
    return "\n".join(text) + "\n"
