import argparse
import contextlib
import datetime
import errno
import io
import json
import os
import re
import signal
import sys
import time
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path
from typing import NoReturn, override
lazy import tempfile

from racewindow.clean import Secrets, clean
from racewindow.errors import StopError, UsageError
lazy from racewindow import plan as plans
lazy from racewindow import report, scope, wire
lazy from racewindow.exchange import Client
lazy from racewindow.judge import Result, Verdict
lazy from racewindow.race import Around, Runner

PROGRAM = "racewindow"
CLOSED_PIPE = errno.EINVAL if sys.platform == "win32" else errno.EPIPE
HELD, BROKEN, WRONG_USAGE, UNFINISHED, NOT_TESTED = range(5)
SIGNALLED = 128
SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP")
LARGEST_FILE = 1024 * 1024
CODES = (
    "exit codes: 0 every case held, 1 a case is broken, 2 wrong usage or a file that is refused, "
    "3 a case could not be finished, 4 a case was not tested, because the requests did not overlap "
    "or nothing showed that the server handles more than one at a time. "
    "The lowest of 1, 3 and 4 counts"
)


class Stopped(BaseException):
    """A signal asked the program to end."""

    def __init__(self, number: int) -> None:
        super().__init__("stopped")
        self.number = number


class Parser(argparse.ArgumentParser):
    @override
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(WRONG_USAGE, f"{self.prog}: {clean(message)}\n")


def say(text: str) -> None:
    """Writes to standard error. No message is worth an exception when nobody can read it."""
    if sys.stderr is not None:
        with contextlib.suppress(OSError, ValueError):
            sys.stderr.write(text)
            sys.stderr.flush()


class Progress:
    """One line on the terminal that says what is going on."""

    def __init__(self, *, is_shown: bool) -> None:
        self.is_shown = is_shown and sys.stderr is not None and sys.stderr.isatty()

    def __call__(self, text: str) -> None:
        if self.is_shown:
            say(f"\r\x1b[K{clean(text)}")


def rounds(text: str) -> int:
    if re.fullmatch(r"[1-9][0-9]{0,3}", text) and int(text) <= plans.MOST_ROUNDS:
        return int(text)
    raise argparse.ArgumentTypeError(f"{text!r} is not a number from 1 to {plans.MOST_ROUNDS}")


def arguments() -> argparse.ArgumentParser:
    parser = Parser(
        prog=PROGRAM,
        allow_abbrev=False,
        description="Tests whether an action that may happen once can happen twice when requests "
        "arrive together. It judges by the state afterwards.",
        epilog=f"{CODES}. example: %(prog)s run races.toml",
    )
    parser.add_argument("--version", action="version", version=version(PROGRAM))
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    run = commands.add_parser(
        "run",
        help="run the cases of a file",
        description="Run the cases of a file, or only the ones that are named.",
        epilog=CODES,
        allow_abbrev=False,
    )
    run.add_argument("file", help="the TOML file with the cases, or - for the input")
    run.add_argument("cases", nargs="*", metavar="case", help="only these cases")
    run.add_argument(
        "--rounds", type=rounds, metavar="number", help="rounds for each case, over the file (50)"
    )
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="check the file, show what would be sent, send nothing",
    )
    run.add_argument("--json", action="store_true", help="one JSON document")
    run.add_argument("--junit", metavar="file", help="also write a JUnit report, - for the output")
    run.add_argument(
        "--color", choices=("always", "never", "auto"), default="auto", help="colored text (auto)"
    )
    amount = run.add_mutually_exclusive_group()
    amount.add_argument("--quiet", action="store_true", help="only cases that did not hold")
    amount.add_argument(
        "--verbose", action="store_true", help="every request on standard error, with its time"
    )
    return parser


def read_text(name: str) -> str:
    try:
        if name == "-":
            content = sys.stdin.buffer.read(LARGEST_FILE + 1) if sys.stdin else b""
        else:
            with Path(name).open("rb") as file:
                content = file.read(LARGEST_FILE + 1)
    except (OSError, ValueError) as error:
        raise UsageError(getattr(error, "strerror", None) or "cannot be opened") from None
    if len(content) > LARGEST_FILE:
        raise UsageError("larger than 1 MiB")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise UsageError("not UTF-8 text") from None


def today() -> datetime.date:
    return datetime.datetime.now().astimezone().date()


def has_color(choice: str) -> bool:
    if choice != "auto":
        return choice == "always"
    is_plain = os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb"
    return sys.stdout.isatty() and not is_plain


def chosen(plan: plans.Plan, names: Sequence[str]) -> list[plans.Case]:
    known = {one.name: one for one in plan.cases}
    for name in names:
        if name not in known:
            raise UsageError(f"there is no case {clean(name)}, only {', '.join(known)}")
    return [one for one in plan.cases if not names or one.name in names]


def check_junit(options: argparse.Namespace) -> None:
    if options.junit is None:
        return
    if options.junit == "-":
        if options.json:
            raise UsageError("--json and --junit - both write to the output")
    elif Path(options.junit).is_dir() or not Path(options.junit).parent.is_dir():
        raise UsageError(f"--junit {clean(options.junit)}: no such place for a file")


def write_file(name: str, content: bytes) -> None:
    """The file is complete or not there. Only its owner can read it."""
    place = Path(name)
    try:
        with tempfile.NamedTemporaryFile(
            dir=place.parent, prefix=".racewindow-", delete=False
        ) as made:
            temporary = Path(made.name)
            try:
                made.write(content)
                made.close()
                temporary.replace(place)
            except BaseException:
                made.close()
                temporary.unlink(missing_ok=True)
                raise
    except OSError as error:
        raise StopError(f"{clean(name)}: {error.strerror or 'cannot be written'}") from None


def code_for(results: Sequence[Result]) -> int:
    verdicts = {one.verdict for one in results}
    for verdict, code in (
        (Verdict.BROKEN, BROKEN),
        (Verdict.ERROR, UNFINISHED),
        (Verdict.NOT_TESTED, NOT_TESTED),
    ):
        if verdict in verdicts:
            return code
    return HELD


class Run:
    """One run of the program, with everything it found so far."""

    def __init__(self, options: argparse.Namespace) -> None:
        self.options = options
        self.secrets = Secrets()
        self.progress = Progress(is_shown=not (options.quiet or options.verbose))
        self.results: list[Result] = []
        self.runner: Runner | None = None

    def show(self, text: str) -> None:
        self.progress("")
        sys.stdout.write(text)
        sys.stdout.flush()

    def go(self) -> int:
        options = self.options
        check_junit(options)
        try:
            plan = plans.parse(read_text(options.file), today())
        except UsageError as error:
            raise UsageError(f"{clean(options.file)}: {error}") from None
        cases = chosen(plan, options.cases)
        environment = plans.environment(cases, os.environ.get)
        for value in environment.values():
            self.secrets.add(value)
        addresses = scope.allowed(plan.target, plan.agreement, today())
        tls = wire.context(plan.ca) if plan.target.is_encrypted else None
        count = options.rounds or plan.rounds
        if options.dry_run:
            self.show(report.planned(plan, cases, " or ".join(addresses), count))
            return HELD
        client = Client(plan.target, addresses, plan.http, tls, plan.timeout)
        started = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
        client.start()
        around = Around(
            client=client,
            pace=scope.Pace(),
            secrets=self.secrets,
            environment=environment,
            agent=f"{PROGRAM}/{version(PROGRAM)}",
            sleep=time.sleep,
            may_go_on=lambda: scope.in_force(plan.agreement, today()),
            log=self.log,
            progress=self.progress,
        )
        about = report.About(
            version(PROGRAM), str(plan.target), client.address, client.http.value, started
        )
        stopped: Stopped | None = None
        width = max(len(one.name) for one in cases)
        for case in cases:
            self.runner = Runner(case, count, around)
            try:
                if stopped is None:
                    self.results.append(self.runner.run())
                else:
                    self.results.append(self.runner.ended("not started"))
            except Stopped as error:
                stopped = error
                self.results.append(self.runner.ended("stopped by a signal"))
            self.tell(self.results[-1], width)
        code = SIGNALLED + stopped.number if stopped else code_for(self.results)
        self.finish(about, code)
        return code

    def tell(self, result: Result, width: int) -> None:
        options = self.options
        is_wanted = not options.quiet or result.verdict is not Verdict.HELD
        if is_wanted and not options.json and options.junit != "-":
            color = has_color(options.color)
            self.show(report.lines(result, self.secrets, width, has_color=color))

    def finish(self, about: report.About, code: int) -> None:
        self.progress("")
        if self.options.json:
            found = report.document(about, self.results, self.secrets, code)
            self.show(json.dumps(found) + "\n")
        if self.options.junit is not None:
            content = report.junit(about, self.results, self.secrets)
            if self.options.junit == "-":
                self.show(content.decode())
                return
            try:
                write_file(self.options.junit, content)
            except StopError as error:
                if code not in {HELD, NOT_TESTED}:
                    say(f"{PROGRAM}: {error}\n")
                    return
                raise

    def log(self, case: str, text: str) -> None:
        if self.options.verbose:
            now = datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds")
            say(f"{now}  {case}  {clean(self.secrets.hide(text))}\n")


def receive(number: int, _: object) -> None:
    """The first signal ends the work, a second one the program."""
    for name in SIGNALS:
        if (one := getattr(signal, name, None)) and signal.getsignal(one) is receive:
            signal.signal(one, signal.SIG_DFL)
    raise Stopped(number)


def watch() -> None:
    """Leaves a signal alone that was switched off before the start, as nohup does."""
    for name in SIGNALS:
        number = getattr(signal, name, None)
        if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, receive)


def main() -> int:
    if sys.stdout is None:
        sys.exit(f"{PROGRAM}: there is no standard output")
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace", newline="\n")
    try:
        try:
            options = arguments().parse_args()
            watch()
            return Run(options).go()
        finally:
            sys.stdout.flush()
    except Stopped as stopped:
        return SIGNALLED + stopped.number
    except StopError as error:
        say(f"{PROGRAM}: {error}\n")
        return WRONG_USAGE if isinstance(error, UsageError) else UNFINISHED
    except OSError as error:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        if error.errno != CLOSED_PIPE:
            say(f"{PROGRAM}: {error.strerror}\n")
        return UNFINISHED
    except Exception as error:  # noqa: BLE001 - whatever it is, it is no verdict about the application
        say(f"{PROGRAM}: stopped by an unexpected {type(error).__name__}\n")
        return UNFINISHED
