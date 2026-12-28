"""Runs the program against small shops in real frameworks, each in a container with limits.

PHP under Apache with sessions, `php -S`, Node and Flask under gunicorn. A fault has to be found,
its repair has to hold, and PHP sessions that are shared have to make it "not tested".
"""

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from tests.program import SCRIPT

HERE = Path(__file__).with_name("frameworks")
LIMITS = ["--cpus", "1", "--memory", "512m", "--pids-limit", "300"]
CASE = """
[case.coupon]
{probe}before = {before}
race = {{ request = "POST /{kind}/coupon", body = "id={{id}}", refused = 409, times = 20{headers} }}
after = {{ request = "GET /state?id={{id}}", expect = "discount == 10" }}
"""
NEW = '{ request = "POST /new", save = "id" }'
SHARED = f"""[{NEW},
  {{ request = "POST /login", save = {{ sid = "cookie:PHPSESSID" }} }}]"""
OWN = f"""[{NEW},
  {{ request = "POST /login", each = true, save = {{ sid = "cookie:PHPSESSID" }} }}]"""
LOCKED = 'probe = { request = "GET /wait?session=1", headers = { Cookie = "PHPSESSID={sid}" } }\n'
SESSION = ', headers = { Cookie = "PHPSESSID={sid}" }'


@dataclass(frozen=True)
class Run:
    title: str
    image: str
    port: int
    kind: str
    before: str
    headers: str
    wanted: str
    probe: str = ""


def web(title: str, image: str, port: int) -> list[Run]:
    return [
        Run(title, image, port, "faulty", NEW, "", "broken"),
        Run(title, image, port, "repaired", NEW, "", "held"),
    ]


def php(title: str, image: str) -> list[Run]:
    return [
        *web(title, image, 80),
        Run(title + ", one session", image, 80, "faulty", SHARED, SESSION, "not_tested", LOCKED),
        Run(
            title + ", one session, other probe", image, 80, "faulty", SHARED, SESSION, "not_tested"
        ),
        Run(title + ", a session each", image, 80, "faulty", OWN, SESSION, "broken"),
        Run(title + ", a session each", image, 80, "repaired", OWN, SESSION, "held"),
    ]


def build(name: str, directory: str, dockerfile: str) -> None:
    subprocess.run(
        [
            "docker",
            "build",
            "--quiet",
            "--tag",
            f"racewindow-fw-{name}",
            "--file",
            dockerfile,
            directory,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )


@contextmanager
def started(image: str, port: int, command: list[str] | None = None) -> Iterator[str]:
    name = f"racewindow-fw-run-{image}"
    subprocess.run(["docker", "rm", "--force", name], check=False, capture_output=True)
    subprocess.run(
        [
            "docker",
            "run",
            "--detach",
            "--init",
            "--name",
            name,
            *LIMITS,
            "--publish",
            f"127.0.0.1::{port}",
            f"racewindow-fw-{image.split('-', maxsplit=1)[0]}",
            *(command or []),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    try:
        found = subprocess.run(
            ["docker", "port", name, str(port)], check=True, capture_output=True, text=True
        ).stdout.splitlines()[0]
        target = f"http://127.0.0.1:{found.rpartition(':')[2]}"
        for _ in range(150):
            try:
                with urllib.request.urlopen(f"{target}/wait", timeout=3):  # noqa: S310 - our own container
                    break
            except OSError:
                time.sleep(0.2)
        else:
            sys.exit(f"{image} does not answer")
        yield target
    finally:
        subprocess.run(["docker", "rm", "--force", name], check=False, capture_output=True)


COMMANDS = {
    "phpserver": ["php", "-S", "0.0.0.0:8000", "/var/www/html/index.php"],
    "flask": [
        "gunicorn",
        "-b",
        "0.0.0.0:8000",
        "-w",
        "2",
        "-k",
        "gthread",
        "--threads",
        "16",
        "app:app",
    ],
    "flask-dev": [
        "flask",
        "--app",
        "app",
        "run",
        "--host",
        "0.0.0.0",  # noqa: S104 - inside its container
        "--port",
        "8000",
        "--without-threads",
    ],
}


def main() -> None:
    wrong = 0
    plan = [
        *php("PHP under Apache", "apache"),
        *[Run("PHP -S, one process", "phpserver", 8000, "faulty", NEW, "", "not_tested")],
        *web("Node", "node", 8000),
        *web("Flask under gunicorn, 16 threads", "flask", 8000),
        Run("Flask, one thread", "flask-dev", 8000, "faulty", NEW, "", "not_tested"),
    ]
    build("apache", str(HERE / "php"), str(HERE / "php" / "Dockerfile"))
    build("phpserver", str(HERE / "php"), str(HERE / "php" / "Dockerfile.server"))
    build("node", str(HERE / "node"), str(HERE / "node" / "Dockerfile"))
    build("flask", str(HERE / "flask"), str(HERE / "flask" / "Dockerfile"))
    for one in plan:
        with (
            tempfile.TemporaryDirectory() as directory,
            started(one.image, one.port, COMMANDS.get(one.image)) as target,
        ):
            path = Path(directory) / "races.toml"
            case = CASE.format(
                before=one.before, kind=one.kind, headers=one.headers, probe=one.probe
            )
            path.write_text(f'target = "{target}"\nprobe = {{ request = "GET /wait" }}\n{case}')
            done = subprocess.run(
                [SCRIPT, "run", "--json", "--rounds", "20", path],
                check=False,
                capture_output=True,
                text=True,
                timeout=300,
            )
            found = json.loads(done.stdout)["cases"][0] if done.stdout else None
            verdict = found["verdict"] if found else f"no output: {done.stderr}"
            is_right = verdict == one.wanted
            wrong += not is_right
            mark = "" if is_right else f"  WRONG, wanted {one.wanted}"
            summary = found["summary"] if found else ""
            sys.stdout.write(f"{one.title}, {one.kind}: {verdict}  {summary}{mark}\n")
            sys.stdout.flush()
    sys.stdout.write(f"{wrong} of {len(plan)} wrong\n")
    sys.exit(wrong > 0)


if __name__ == "__main__":
    main()
