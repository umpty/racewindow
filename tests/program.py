"""Runs the installed program the way a user does."""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT = Path(sys.executable).with_name("racewindow")
CASE = """
[case.{name}]
before = {{ request = "POST /new", save = "id" }}
race = {{ request = "POST /{kind}/{name}", body = "id={{id}}", refused = 409, times = 20 }}
after = {{ request = "GET /state?id={{id}}", expect = "{expect}" }}
"""
PROBE = 'probe = { request = "GET /wait" }\n'
EXPECTATIONS = {
    "coupon": "discount == 10",
    "withdraw": "balance >= 0",
    "buy": "stock >= 0 and sold <= 5",
    "redeem": "balance == 150",
    "guess": "tried <= 3",
}


def case(name: str, kind: str = "faulty") -> str:
    return CASE.format(name=name, kind=kind, expect=EXPECTATIONS[name])


def pay(kind: str = "faulty") -> str:
    return f"""
[case.pay]
before = {{ request = "POST /new", save = "id" }}
race = [
  {{ request = "POST /{kind}/add", body = "id={{id}}", refused = 409, times = 10 }},
  {{ request = "POST /{kind}/pay", body = "id={{id}}", refused = 409 }},
]
after = {{ request = "GET /state?id={{id}}", expect = "paid == total" }}
"""


@dataclass
class Program:
    directory: Path

    def write(self, target: str, *cases: str, probe: str = PROBE, top: str = "") -> Path:
        path = self.directory / "races.toml"
        path.write_text(f'target = "{target}"\nrounds = 2\n{top}{probe}{"".join(cases)}')
        return path

    def run(self, *args: str | Path, **environment: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [SCRIPT, *args],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            cwd=self.directory,
            env={**os.environ, **environment},
            timeout=120,
        )

    def json(self, *args: str | Path, **environment: str) -> tuple[int, dict[str, Any]]:
        """The exit code, and what each case came to."""
        done = self.run("run", "--json", *args, **environment)
        assert done.stdout, done.stderr
        document = json.loads(done.stdout)
        assert document["exit_code"] == done.returncode
        return done.returncode, {one["name"]: one for one in document["cases"]}
