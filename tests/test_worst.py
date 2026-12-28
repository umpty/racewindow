"""The ways in which this program could do harm or give a wrong answer with confidence."""

import itertools
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from tests.program import SCRIPT, Program, case
from tests.servers import Served, listen, raw, serve, serve_two, shop_in
from tests.shop import Reply, reply

type Start = Callable[[AbstractContextManager[Served]], Served]

ELSEWHERE = "198.51.100.7"
STATE = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
SIMPLE = """
[case.one]
race = { request = "POST /act", times = 5 }
after = { request = "GET /state", expect = "size($) >= 0" }
"""


@pytest.mark.parametrize("is_two", [False, True])
@pytest.mark.parametrize("name", ["coupon", "withdraw"])
def test_one_at_a_time_is_not_tested(
    name: str, is_two: bool, tmp_path: Path, start: Start, program: Program
) -> None:
    """A server that handles one request at a time never shows the fault, and is not held."""
    shop = shop_in(tmp_path, pause=0.01)
    if is_two:
        lock = threading.Lock()
        answer = shop.answer

        def in_turn(method: str, target: str, body: bytes) -> object:
            with lock:
                return answer(method, target, body)

        shop.answer = in_turn  # type: ignore[assignment, method-assign]  # the same with a lock
        served = start(serve_two(shop))
    else:
        served = start(serve(shop, is_one=True))
    top = 'http = "2"\n' if is_two else ""
    code, found = program.json(program.write(served.target, case(name), top=top))
    assert (code, found[name]["verdict"]) == (4, "not_tested")
    assert found[name]["summary"] == "the server handled the probes one after another"


def test_without_evidence_nothing_is_held(shop: Served, program: Program) -> None:
    done = program.run("run", program.write(shop.target, case("coupon", "repaired"), probe=""))
    assert done.returncode == 4
    assert "nothing shows that the server handles two requests at the same time" in done.stdout
    assert "add a probe" in done.stdout


def test_a_fault_is_found_without_evidence_too(shop: Served, program: Program) -> None:
    code, _ = program.json(program.write(shop.target, case("coupon"), probe=""))
    assert code == 1


def test_a_quick_probe_proves_nothing(shop: Served, program: Program) -> None:
    probe = 'probe = { request = "POST /new" }\n'
    code, found = program.json(program.write(shop.target, case("guess", "repaired"), probe=probe))
    assert code == 4
    assert "does not wait long enough" in found["guess"]["summary"]


def test_the_clock_of_the_server_is_evidence(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve(shop_in(tmp_path, tells_times=True)))
    path = program.write(served.target, case("coupon", "repaired"), probe="")
    code, found = program.json(path)
    assert code == 0
    assert found["coupon"]["evidence"] == "times"
    assert found["coupon"]["arrived_within_ms"] is not None
    assert " arrived within " in found["coupon"]["summary"]


def test_the_clock_of_the_server_outweighs_the_probe(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """The probe runs at the same time as others, and the action never does."""
    shop = shop_in(tmp_path, pause=0.002, tells_times=True)
    lock, answer = threading.Lock(), shop.answer

    def mixed(method: str, target: str, body: bytes) -> object:
        if target == "/wait":
            return answer(method, target, body)
        with lock:
            return answer(method, target, body)

    shop.answer = mixed  # type: ignore[assignment, method-assign]  # the same with a lock
    served = start(serve(shop))
    code, found = program.json(program.write(served.target, case("coupon")))
    assert (code, found["coupon"]["verdict"]) == (4, "not_tested")
    assert "the server handled the requests one after another" in found["coupon"]["summary"]


def test_an_action_that_is_always_refused_is_not_tested(shop: Served, program: Program) -> None:
    """Nothing happens twice when nothing happens at all."""
    path = program.write(shop.target, case("withdraw").replace("faulty", "nowhere"))
    code, found = program.json(path)
    assert code == 4
    assert found["withdraw"]["summary"].startswith("no request was accepted")


def test_one_of_two_requests_that_is_always_refused_is_named(
    shop: Served, program: Program
) -> None:
    race = 'race = [{ request = "POST /repaired/withdraw", body = "id={id}", times = 5 },'
    race += ' { request = "POST /nowhere?token=hush-hush", times = 5 }]\n'
    text = re.sub(r"race = .*\n", race, case("withdraw", "repaired"))
    code, found = program.json(program.write(shop.target, text))
    assert code == 4
    assert found["withdraw"]["summary"] == "POST /nowhere?... was never accepted"


def test_a_wrong_expectation_is_no_race(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon", "repaired").replace("== 10", "== 11"))
    code, found = program.json(path)
    assert code == 1
    assert found["coupon"]["broken_in_turn"]
    assert "already when the requests came one after another" in found["coupon"]["summary"]
    assert found["coupon"]["rounds_run"] == 0


@pytest.mark.parametrize(
    "target", [f"http://{ELSEWHERE}", "http://0.0.0.0:80", "http://[2001:db8::1]:80"]
)
def test_refuses_a_host_that_is_not_this_machine(target: str, program: Program) -> None:
    done = program.run("run", program.write(target, case("coupon")))
    assert done.returncode == 2
    assert "is not this machine" in done.stderr


@pytest.mark.parametrize(
    ("agreement", "problem"),
    [
        ('host = "other.example"\nby = "Kim"\nuntil = 2999-01-01', "more than a year away"),
        ('host = "other.example"\nby = "Kim"\nuntil = 2020-01-01', "is for other.example"),
        (f'host = "{ELSEWHERE}"\nby = "Kim"\nuntil = 2020-01-01', "ended on 2020-01-01"),
        (f'host = "{ELSEWHERE}"\nuntil = 2020-01-01', "agreement.by is missing"),
        (f'host = "{ELSEWHERE}"\nby = " "\nuntil = 2020-01-01', "agreement.by has to be"),
        (f'host = "{ELSEWHERE}"\nby = "Kim"', "agreement.until has to be a date"),
        (f'host = "{ELSEWHERE}"\nby = "Kim"\nuntil = "2020-01-01"', "has to be a date"),
        ('by = "Kim"\nuntil = 2020-01-01', "agreement.host is missing"),
    ],
)
def test_refuses_an_agreement_that_does_not_cover_it(
    agreement: str, problem: str, program: Program
) -> None:
    text = f"{case('coupon')}\n[agreement]\n{agreement}\n"
    done = program.run("run", program.write(f"http://{ELSEWHERE}", text))
    assert done.returncode == 2
    assert problem in done.stderr


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_never_follows_a_redirect(status: int, program: Program) -> None:
    visits: list[bool] = []

    def other(connection: socket.socket) -> None:
        visits.append(bool(connection.recv(1)))

    with listen(other) as elsewhere:
        answer = f"HTTP/1.1 {status} Go\r\nLocation: http://127.0.0.1:{elsewhere}/\r\n"
        with listen(raw(f"{answer}Content-Length: 0\r\n\r\n".encode())) as port:
            done = program.run("run", program.write(f"http://127.0.0.1:{port}", SIMPLE, probe=""))
    assert done.returncode == 3
    assert f"answered {status}, expected 2xx" in done.stdout
    assert visits == []


def test_a_failure_before_a_round_stops_the_case(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    make, made = shop.new, []

    def twice(database: object) -> object:
        made.append(database)
        if len(made) > 3:
            raise ConnectionError
        return make(database)  # type: ignore[arg-type]  # only passed on

    shop.new = twice  # type: ignore[assignment, method-assign]  # fails after a while
    served = start(serve(shop))
    path = program.write(served.target, case("coupon", "repaired"))
    code, found = program.json(path, "--rounds", "20")
    assert (code, found["coupon"]["verdict"]) == (3, "error")
    assert "POST /new: the connection was closed" in found["coupon"]["summary"]
    assert "after 1 of 20 rounds" in found["coupon"]["summary"]


def test_a_fault_that_was_seen_is_told_when_the_case_stops(
    tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    make, made = shop.new, []

    def twice(database: object) -> object:
        made.append(database)
        if len(made) > 3:
            raise ConnectionError
        return make(database)  # type: ignore[arg-type]  # only passed on

    shop.new = twice  # type: ignore[assignment, method-assign]  # fails after a while
    served = start(serve(shop))
    code, found = program.json(program.write(served.target, case("coupon")), "--rounds", "20")
    assert (code, found["coupon"]["verdict"]) == (1, "broken")
    assert found["coupon"]["notes"][0].startswith("stopped: POST /new")


def test_holds_its_limits(tmp_path: Path, start: Start, program: Program) -> None:
    """Counted at the server: never more than 30 at once, and one group a second."""
    now = most = 0
    groups: list[float] = []
    lock = threading.Lock()
    shop = shop_in(tmp_path, pause=0.1)
    route = shop.route

    def counting(database: object, name: str, form: dict[str, str]) -> object:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
            if now == 2:
                groups.append(time.monotonic())
        try:
            return route(database, name, form)  # type: ignore[arg-type]  # only passed on
        finally:
            with lock:
                now -= 1

    shop.route = counting  # type: ignore[assignment, method-assign]  # the same, counted
    served = start(serve(shop))
    text = case("coupon", "repaired").replace("times = 20", "times = 30")
    code, _ = program.json(program.write(served.target, text), "--rounds", "3")
    assert code == 0
    assert most <= 30
    starts = [groups[0], *(b for a, b in itertools.pairwise(groups) if b - a > 0.5)]
    assert len(starts) == 4
    gaps = [b - a for a, b in itertools.pairwise(starts)]
    assert min(gaps) > 0.5, gaps
    assert sum(gaps) > 2.8, gaps


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends the process at once")
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_stops_it_at_once_and_what_was_seen_is_told(
    number: signal.Signals, shop: Served, program: Program
) -> None:
    path = program.write(shop.target, case("coupon"), case("buy"))
    command: list[str | Path] = [SCRIPT, "run", "--json", "--rounds", "500", path]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as running:
        while sum(target == "/faulty/coupon" for _, target in shop.shop.seen) < 60:
            time.sleep(0.01)
        running.send_signal(number)
        asked = time.monotonic()
        output, _ = running.communicate(timeout=30)
        assert time.monotonic() - asked < 5
    assert running.returncode == 128 + number
    coupon, buy = json.loads(output)["cases"]
    assert coupon["verdict"] == "broken"
    assert "stopped by a signal" in coupon["notes"][0]
    assert (buy["verdict"], buy["summary"]) == ("error", "not started")


MARKERS = {
    "RW_PLACE": "marker-environment-7781",
    "cookie": "marker%2Bcookie-5512",
    "field": "marker-token-3345",
}


def test_no_secret_shows_up_anywhere(tmp_path: Path, program: Program) -> None:
    """The server repeats every secret in each place that can reach an output."""

    def script(connection: socket.socket) -> None:
        got = connection.recv(65536).decode()
        while "\r\n\r\n" not in got:
            got += connection.recv(65536).decode()
        said = f"{MARKERS['RW_PLACE']} marker+cookie-5512 {MARKERS['cookie']} {MARKERS['field']}"
        body = json.dumps({"token": MARKERS["field"], "said": said, "part": "token-3345"})
        connection.sendall(
            f"HTTP/1.1 200 OK\r\nSet-Cookie: sid={MARKERS['cookie']}; Path=/\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode()
        )

    text = """
[case.one]
before = { request = "POST /login/{env:RW_PLACE}", save = { sid = "cookie:sid", mine = "token" } }
race = { request = "POST /a/{mine}?t={sid}", headers = { Cookie = "sid={sid}" }, times = 3 }
after = { request = "GET /b/{mine}", expect = "said == 'x' and part == 'y'" }
"""
    with listen(script) as port:
        path = program.write(f"http://127.0.0.1:{port}", text, probe="")
        junit = tmp_path / "report.xml"
        outputs = [
            program.run("run", *args, "--junit", junit, path, RW_PLACE=MARKERS["RW_PLACE"])
            for args in (["--json"], ["--verbose"], ["--color", "always"])
        ]
    everything = "".join(one.stdout + one.stderr for one in outputs) + junit.read_text()
    assert all(one.returncode == 1 for one in outputs)
    assert "said is " in everything
    for marker in (*MARKERS.values(), "marker+cookie", "token-3345", "5512", "7781"):
        assert marker not in everything


def test_an_error_answer_does_not_leak_what_the_server_said(program: Program) -> None:
    with listen(raw(b"marker-in-a-broken-answer\r\n\r\n")) as port:
        path = program.write(f"http://127.0.0.1:{port}", SIMPLE, probe="")
        done = program.run("run", "--verbose", path)
    assert done.returncode == 3
    assert "breaks the rules of HTTP" in done.stdout
    assert "marker" not in done.stdout + done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has other permissions")
def test_only_the_owner_can_read_the_report(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon", "repaired"), probe="")
    program.run("run", "--junit", "report.xml", path)
    assert (program.directory / "report.xml").stat().st_mode & 0o777 == 0o600
    assert not [name for name in os.listdir(program.directory) if name.startswith(".race")]  # noqa: PTH208 - hidden names too


SAVES = [
    ("sid = 'cookie:sid'", "sets no cookie sid"),
    ("sid = 'header:x-csrf'", "has no header x-csrf"),
    ("sid = 'token'", "has no token"),
]


@pytest.mark.parametrize(("save", "problem"), SAVES)
def test_what_cannot_be_saved_stops_the_case(save: str, problem: str, program: Program) -> None:
    text = f"""
[case.one]
before = {{ request = "POST /new", save = {{ {save} }} }}
race = {{ request = "POST /act", headers = {{ X = "{{sid}}" }}, times = 2 }}
after = {{ request = "GET /state", expect = "size($) >= 0" }}
"""
    with listen(raw(STATE)) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", text, probe=""))
    assert (code, found["one"]["verdict"]) == (3, "error")
    assert problem in found["one"]["summary"]


def test_a_value_from_an_answer_cannot_add_a_header(program: Program) -> None:
    body = json.dumps({"sid": "x\r\nHost: other.example"}).encode()
    answer = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%b" % (len(body), body)
    text = """
[case.one]
before = { request = "POST /new", save = "sid" }
race = { request = "POST /act", headers = { X = "{sid}" }, times = 2 }
after = { request = "GET /state", expect = "size($) >= 0" }
"""
    with listen(raw(answer)) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", text, probe=""))
    assert code == 3
    assert "cannot go into a request" in found["one"]["summary"]


@pytest.mark.parametrize("times", ["1 2 3", "2 1", "x y", "1766880000000 1766880000001", ""])
def test_times_that_make_no_sense_are_refused(times: str, program: Program) -> None:
    answer = STATE.replace(b"\r\n\r\n", f"\r\nRacewindow-Handled: {times}\r\n\r\n".encode())
    with listen(raw(answer)) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", SIMPLE, probe=""))
    assert code == 3
    assert "has to be two times in seconds" in found["one"]["summary"]


def test_a_probe_from_a_cache_proves_nothing(program: Program) -> None:
    def script(connection: socket.socket) -> None:
        got = connection.recv(65536)
        while b"\r\n\r\n" not in got:
            got += connection.recv(65536)
        time.sleep(0.2 if b"/wait" in got else 0)
        connection.sendall(STATE.replace(b"\r\n\r\n", b"\r\nAge: 1\r\n\r\n"))

    with listen(script) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", SIMPLE))
    assert (code, found["one"]["verdict"]) == (3, "error")
    assert "answered from a cache" in found["one"]["summary"]


def test_answers_that_come_too_early_are_no_race(program: Program) -> None:
    """Such as a refusal of a proxy, which does not wait for the whole request."""

    def script(connection: socket.socket) -> None:
        got = connection.recv(65536)
        if got.startswith(b"GET"):
            while b"\r\n\r\n" not in got:
                got += connection.recv(65536)
        connection.sendall(STATE)
        connection.recv(65536)

    text = SIMPLE.replace("times = 5", "times = 5, body = 'a=1'")
    with listen(script) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", text, probe=""))
    assert (code, found["one"]["verdict"]) == (4, "not_tested")
    assert "were not under way at the same time" in found["one"]["summary"]


def test_ignores_a_proxy_of_the_environment(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"), probe="")
    proxy = "http://127.0.0.1:9"
    code, _ = program.json(path, http_proxy=proxy, HTTP_PROXY=proxy, ALL_PROXY=proxy)
    assert code == 1


def test_a_shop_that_refuses_a_crowd_is_not_broken(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """The coupon is used by nobody then, which is another state than expected too."""
    shop = shop_in(tmp_path)
    answer = shop.answer
    coupons: list[str] = []

    def crowded(method: str, target: str, body: bytes) -> Reply:
        coupons.extend([target] * ("coupon" in target))
        is_crowd = "coupon" in target and len(coupons) > 20
        return reply(503, {}) if is_crowd else answer(method, target, body)

    shop.answer = crowded  # type: ignore[method-assign]  # the same, and refuses a crowd
    served = start(serve(shop))
    done = program.run("run", program.write(served.target, case("coupon", "repaired"), probe=""))
    assert done.returncode == 3
    assert "no request was accepted" in done.stdout
    assert "the state was wrong after that: discount is 0, expected 10" in done.stdout


def test_two_requests_to_one_place_are_told_apart(shop: Served, program: Program) -> None:
    race = 'race = [{ request = "POST /repaired/coupon", body = "id={id}", times = 5 },'
    race += ' { request = "POST /repaired/coupon", body = "id={id}", status = 418, times = 5 }]\n'
    text = re.sub(r"race = .*\n", race, case("coupon", "repaired"))
    code, found = program.json(program.write(shop.target, text))
    assert code == 4
    assert found["coupon"]["summary"] == "POST /repaired/coupon was never accepted"


def test_a_probe_through_the_same_lock_shows_that_the_race_is_hidden(
    tmp_path: Path, start: Start, program: Program
) -> None:
    """The session file of PHP: the action and a probe with that session wait for each other."""
    shop = shop_in(tmp_path, pause=0.02)
    lock = threading.Lock()
    answer = shop.answer

    def in_turn(method: str, target: str, body: bytes) -> object:
        if "/faulty/" not in target and "session=" not in target:
            return answer(method, target, body)
        with lock:
            return answer(method, target, body)

    shop.answer = in_turn  # type: ignore[assignment, method-assign]  # the same with a lock
    served = start(serve(shop))
    text = case("coupon").replace(
        "[case.coupon]\n", '[case.coupon]\nprobe = { request = "GET /wait?session={id}" }\n'
    )
    code, found = program.json(program.write(served.target, text))
    assert (code, found["coupon"]["verdict"]) == (4, "not_tested")
    assert found["coupon"]["summary"] == "the server handled the probes one after another"


def test_a_shared_cookie_that_the_probe_does_not_use_is_not_held(
    shop: Served, program: Program
) -> None:
    """Only a probe with the cookie would show a lock on the session, as PHP has."""
    text = case("coupon", "repaired").replace(
        "race = { ", 'race = { headers = { Cookie = "s=1" }, '
    )
    done = program.run("run", "--json", program.write(shop.target, text))
    found = json.loads(done.stdout)["cases"][0]
    assert (done.returncode, found["verdict"]) == (4, "not_tested")
    assert found["summary"] == "the racing requests share a cookie, and the probe does not use it"
    probe = 'probe = { request = "GET /wait", headers = { Cookie = "s=1" } }\n'
    done = program.run("run", program.write(shop.target, text, probe=probe))
    assert done.returncode == 0
    each = text.replace('Cookie = "s=1"', 'Cookie = "s={n}"')
    assert program.run("run", program.write(shop.target, each)).returncode == 0
