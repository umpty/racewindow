import datetime
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import AbstractContextManager
from importlib.metadata import version
from pathlib import Path

import pytest
from tests.program import SCRIPT, Program, case, pay
from tests.servers import Served, listen, raw, serve, serve_two, shop_in

from racewindow import cli

type Start = Callable[[AbstractContextManager[Served]], Served]


def test_prints_version(program: Program) -> None:
    assert program.run("--version").stdout == f"{version('racewindow')}\n"


@pytest.mark.parametrize("args", [["--help"], ["run", "--help"], ["run", "-h"]])
def test_prints_help(args: list[str], program: Program) -> None:
    done = program.run(*args)
    assert done.returncode == 0
    assert "exit codes: 0 every case held" in " ".join(done.stdout.split())


@pytest.mark.parametrize(
    "args",
    [[], ["--unknown"], ["run"], ["run", "x", "--round", "3"], ["run", "x", "--rounds", "0"],
     ["run", "x", "--rounds", "1001"], ["run", "x", "--rounds", "many"],
     ["run", "x", "--quiet", "--verbose"]],
)  # fmt: skip
def test_refuses_wrong_usage(args: list[str], program: Program) -> None:
    done = program.run(*args)
    assert done.returncode == 2
    assert "usage: racewindow" in done.stderr


def test_refuses_files_that_cannot_be_read(program: Program) -> None:
    (program.directory / "big").write_bytes(b"#" * (1024 * 1024 + 1))
    (program.directory / "odd").write_bytes(b"\xff\xfe")
    for name in ("missing", ".", "big", "odd"):
        done = program.run("run", name)
        assert done.returncode == 2
        assert done.stderr.startswith(f"racewindow: {name}: ")


def test_reads_the_input(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon", "repaired"))
    done = subprocess.run(
        [SCRIPT, "run", "-", "--dry-run"], input=path.read_bytes(), check=False, capture_output=True
    )
    assert (done.returncode, done.stderr) == (0, b"")


def test_a_dry_run_shows_everything_and_sends_nothing(shop: Served, program: Program) -> None:
    done = program.run("run", "--dry-run", program.write(shop.target, case("coupon"), pay()))
    assert done.returncode == 0
    assert done.stdout == (
        f"{shop.target} at 127.0.0.1\n"
        "coupon, 1 time one after another and 2 rounds\n"
        "  before  POST /new\n"
        "  race    POST /faulty/coupon, 20 at once\n"
        "  after   GET /state?...: discount == 10\n"
        "  probe   GET /wait, 3 alone and 20 at once\n"
        "pay, 1 time one after another and 2 rounds\n"
        "  before  POST /new\n"
        "  race    POST /faulty/add, 10 at once\n"
        "  race    POST /faulty/pay, 1 at once\n"
        "  after   GET /state?...: paid == total\n"
        "  probe   GET /wait, 3 alone and 11 at once\n"
    )
    assert shop.shop.seen == []


def test_a_dry_run_names_who_agreed(program: Program) -> None:
    agreement = '\n[agreement]\nhost = "198.51.100.7"\nby = "Kim\\u001b"\nuntil = 2027-06-30\n'
    path = program.write("https://198.51.100.7", case("coupon"), agreement, probe="")
    done = program.run("run", "--dry-run", path)
    assert "agreed by Kim\\u{1b}, until 2027-06-30\n" in done.stdout
    assert "probe   none" in done.stdout


def test_sends_what_a_dry_run_showed(shop: Served, program: Program) -> None:
    program.run("run", program.write(shop.target, case("coupon", "repaired")))
    sent = [target.partition("?")[0] for _, target in shop.shop.seen]
    assert {name: sent.count(name) for name in set(sent)} == {
        "/new": 4,
        "/repaired/coupon": 60,
        "/state": 3,
        "/wait": 23,
    }


def test_runs_only_the_named_cases(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"), case("buy", "repaired"))
    code, found = program.json(path, "buy")
    assert (code, list(found)) == (0, ["buy"])
    done = program.run("run", path, "bye")
    assert done.returncode == 2
    assert "there is no case bye, only coupon, buy" in done.stderr


def test_the_text_for_people(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"), case("buy", "repaired"))
    lines = program.run("run", path, "--rounds", "1").stdout.splitlines()
    assert lines[0].startswith("coupon  BROKEN      discount is ")
    assert lines[0].endswith(" of 20 accepted), in 1 of 1 round")
    assert "usual repair: " in lines[1]
    assert lines[2].startswith("buy     held        1 round, 20 requests sent within ")
    assert "at least" in lines[2]
    assert len(lines) == 3


def test_quiet_leaves_out_only_what_held(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"), case("buy", "repaired"))
    done = program.run("run", path, "--quiet")
    assert "coupon" in done.stdout
    assert "buy" not in done.stdout


def test_color_is_a_choice(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("buy", "repaired"), probe="")
    assert "\x1b[33mnot tested\x1b[0m" in program.run("run", path, "--color", "always").stdout
    assert "\x1b" not in program.run("run", path).stdout


def test_verbose_names_every_request(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon", "repaired"))
    done = program.run("run", "--verbose", path)
    assert len(done.stderr.splitlines()) == len(shop.shop.seen)
    assert "  coupon  POST /repaired/coupon  409 in " in done.stderr


def test_the_junit_report_counts_what_was_not_tested(shop: Served, program: Program) -> None:
    quick = case("guess", "repaired").replace("/repaired/", "/nowhere/")
    path = program.write(shop.target, case("coupon"), case("buy", "repaired"), quick)
    done = program.run("run", "--junit", "-", path)
    assert done.returncode == 1
    suite = ET.fromstring(done.stdout)[0]  # noqa: S314 - our own output
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors")) == ("3", "1", "1")
    assert [[one.tag for one in each] for each in suite] == [["failure"], ["system-out"], ["error"]]


def test_a_place_for_the_report_is_checked_first(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"))
    for args in (["--junit", "no/where.xml"], ["--junit", "."], ["--json", "--junit", "-"]):
        done = program.run("run", path, *args)
        assert done.returncode == 2
    assert shop.shop.seen == []


@pytest.mark.skipif(sys.platform == "win32" or os.getuid() == 0, reason="needs permissions")
def test_a_report_that_cannot_be_written_is_told(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon", "repaired"), case("buy"))
    closed = program.directory / "closed"
    closed.mkdir(mode=0o500)
    done = program.run("run", path, "coupon", "--junit", closed / "x.xml")
    assert (done.returncode, "Permission denied" in done.stderr) == (3, True)
    done = program.run("run", path, "buy", "--junit", closed / "x.xml")
    assert (done.returncode, "Permission denied" in done.stderr) == (1, True)


def test_nothing_listens(program: Program) -> None:
    with listen(raw(b"")) as port:
        pass
    done = program.run("run", program.write(f"http://localhost:{port}", case("coupon")))
    assert (done.returncode, done.stdout) == (3, "")
    assert "nothing listens there" in done.stderr


ANSWERS = [
    (b"", "the connection was closed before the answer was complete"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{}", "closed before the answer was complete"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: x\r\n\r\n{}", "breaks the rules of HTTP"),
    (b"\x00\xff" * 100_000, "breaks the rules of HTTP"),
    (b"HTTP/1.1 200 OK\r\nX: " + b"a" * 200_000, "breaks the rules of HTTP"),
    (b"HTTP/1.1 200 OK\r\n\r\n" + b"a" * 2_000_000, "larger than 1 MiB"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\n{", "did not answer with JSON"),
    (b"HTTP/1.1 500 No\r\nContent-Length: 0\r\n\r\n", "answered 500, expected 2xx"),
]


@pytest.mark.parametrize(("answer", "problem"), ANSWERS)
def test_a_hostile_answer_is_an_error(answer: bytes, problem: str, program: Program) -> None:
    text = """
[case.one]
before = { request = "POST /new", save = "id" }
race = { request = "POST /act", times = 2 }
after = { request = "GET /state", expect = "$ == 1" }
"""
    with listen(raw(answer)) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", text, probe=""))
    assert (code, found["one"]["verdict"]) == (3, "error")
    assert problem in found["one"]["summary"]


def test_a_server_that_never_ends_costs_no_more_than_the_timeout(program: Program) -> None:
    def drip(connection: object) -> None:
        connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")  # type: ignore[attr-defined]  # a socket
        while True:
            connection.sendall(b" ")  # type: ignore[attr-defined]  # a socket
            time.sleep(0.05)

    text = '[case.one]\nrace = { request = "GET /", times = 2 }\n'
    text += 'after = { request = "GET /", expect = "$ == 1" }\n'
    with listen(drip) as port:
        path = program.write(f"http://127.0.0.1:{port}", text, probe="", top="timeout = 0.5\n")
        code, found = program.json(path)
    assert code == 3
    assert "no complete answer in time" in found["one"]["summary"]


@pytest.mark.parametrize("is_two", [False, True])
def test_everything_that_can_be_sent(
    is_two: bool, tmp_path: Path, start: Start, program: Program
) -> None:
    shop = shop_in(tmp_path)
    got: list[tuple[str, str, bytes]] = []
    answer = shop.answer

    def keep(method: str, target: str, body: bytes) -> object:
        got.append((method, target, body))
        return answer("GET", "/wait", b"") if "/act" in target else answer("POST", "/new", b"")

    shop.answer = keep  # type: ignore[assignment, method-assign]  # keeps what came in
    served = start(serve_two(shop) if is_two else serve(shop))
    text = """
[case.one]
before = [
  { request = "POST /user/{unique}", save = { user = "id" } },
  { request = "POST /login/{n}", json = { user = "{user}" }, each = true, save = { own = "id" } },
]
race = [
  { request = "PUT /act/{own}?n={n}", json = { user = "{user}", n = "{n}" }, times = 2 },
  { request = "GET /act/{env:RW_X}" },
]
after = { request = "GET /state", expect = "id != {user}", wait = 0.01 }
"""
    top = 'http = "2"\n' if is_two else ""
    path = program.write(f"{served.target}/base", text, probe="", top=top)
    code, _ = program.json(path, "--rounds", "1", RW_X="a b")
    assert code == 4
    user = json.loads(got[1][2])["user"]
    assert isinstance(user, int)
    assert [one[1] for one in got[1:4]] == [f"/base/login/{n}" for n in (1, 2, 3)]
    method, target, body = got[4]
    assert (method, target.endswith("?n=1"), json.loads(body)) == (
        "PUT",
        True,
        {"user": user, "n": 1},
    )
    assert got[6] == ("GET", "/base/act/a%20b", b"")
    assert got[0][1] != got[8][1]


def test_a_pause_that_the_server_asks_for_is_too_long(program: Program) -> None:
    calls: list[bytes] = []

    def script(connection: object) -> None:
        got = connection.recv(65536)  # type: ignore[attr-defined]  # a socket
        while b"\r\n\r\n" not in got:
            got += connection.recv(65536)  # type: ignore[attr-defined]  # a socket
        calls.append(got)
        is_limited = got.startswith(b"POST") and len(calls) > 4
        status = b"429 Slow\r\nRetry-After: 3600" if is_limited else b"200 OK"
        connection.sendall(  # type: ignore[attr-defined]  # a socket
            b"HTTP/1.1 " + status + b"\r\nContent-Length: 1\r\nConnection: close\r\n\r\n1"
        )

    text = '[case.one]\nrace = { request = "POST /", times = 3 }\n'
    text += 'after = { request = "GET /", expect = "$ == 1" }\n'
    with listen(script) as port:
        code, found = program.json(program.write(f"http://127.0.0.1:{port}", text, probe=""))
    assert code == 3
    assert "asks for a pause of 3600 s" in found["one"]["summary"]


def test_stops_quietly_when_output_is_closed(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"))
    reader, writer = os.pipe()
    os.close(reader)
    try:
        done = subprocess.run(
            [SCRIPT, "run", "--dry-run", path], check=False, stdout=writer, stderr=subprocess.PIPE
        )
    finally:
        os.close(writer)
    assert (done.returncode, done.stderr) == (3, b"")


def test_reports_output_that_cannot_be_written(shop: Served, program: Program) -> None:
    path = program.write(shop.target, case("coupon"))
    with Path(os.devnull).open("rb") as read_only:
        done = subprocess.run(
            [SCRIPT, "run", "--dry-run", path],
            check=False,
            stdout=read_only,
            stderr=subprocess.PIPE,
            text=True,
        )
    assert done.returncode == 3
    assert done.stderr.startswith("racewindow: ")


@pytest.mark.skipif(sys.platform == "win32", reason="there is no shell that closes it")
def test_fails_without_output() -> None:
    done = subprocess.run(["/bin/sh", "-c", '"$0" >&-', SCRIPT], check=False, capture_output=True)
    assert done.returncode == 1
    assert done.stderr.endswith(b": there is no standard output\n")


def test_an_agreement_that_ends_while_it_runs_stops_before_the_next_request(
    shop: Served,
    program: Program,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    last = datetime.date(2026, 12, 30)
    path = program.write(shop.target, case("coupon"))
    agreement = f'\n[agreement]\nhost = "127.0.0.1"\nby = "Kim, operations"\nuntil = {last}\n'
    path.write_text(path.read_text() + agreement)
    dates = iter([last, last])
    monkeypatch.setattr(cli, "today", lambda: next(dates, last + datetime.timedelta(days=1)))
    monkeypatch.setattr(sys, "argv", ["racewindow", "run", str(path)])
    assert cli.main() == 2
    assert "ended on 2026-12-30" in capsys.readouterr().err
    assert shop.shop.seen == []
