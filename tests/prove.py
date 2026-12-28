"""Runs the program against real servers in containers, with PostgreSQL and without any pause.

Every fault has to be found, every repair has to hold, and a server with one worker is not tested.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import trustme
from tests.program import EXPECTATIONS, PROBE, SCRIPT, case, pay

LAB = Path(__file__).with_name("lab") / "compose.yaml"
SERVERS = {
    "gunicorn, 32 threads": ("many", 8000, "http", "1.1", "held"),
    "gunicorn, tells its times": ("timed", 8000, "http", "1.1", "held"),
    "gunicorn, 1 worker": ("one", 8000, "http", "1.1", "not_tested"),
    "nginx, HTTP/2 without encryption": ("nginx", 8081, "http", "2", "held"),
    "nginx, HTTP/2": ("nginx", 8443, "https", "2", "held"),
    "nginx, HTTPS and HTTP/1.1": ("nginx", 8443, "https", "1.1", "held"),
    "caddy, HTTP/2": ("caddy", 9443, "https", "auto", "held"),
}


GROUPS = {
    "gunicorn": ["gunicorn, 32 threads", "gunicorn, tells its times"],
    "nginx": ["nginx, HTTP/2 without encryption", "nginx, HTTP/2"],
    "other": ["gunicorn, 1 worker", "nginx, HTTPS and HTTP/1.1", "caddy, HTTP/2"],
}


def compose(*args: str, certificates: str) -> str:
    return subprocess.run(
        ["docker", "compose", "--file", LAB, *args],
        check=True,
        env={**os.environ, "CERTS": certificates},
        stdout=subprocess.PIPE,
        text=True,
    ).stdout


@contextmanager
def lab() -> Iterator[str]:
    with tempfile.TemporaryDirectory() as directory:
        place = Path(directory)
        place.chmod(0o755)
        authority = trustme.CA()
        made = authority.issue_cert("localhost")
        authority.cert_pem.write_to_path(place / "ca.pem")
        made.private_key_pem.write_to_path(place / "server.key")
        for part in made.cert_chain_pems:
            part.write_to_path(place / "server.pem", append=True)
        (place / "server.key").chmod(0o644)
        try:
            compose("up", "--build", "--detach", "--quiet-pull", certificates=directory)
            yield directory
        finally:
            compose("down", "--volumes", "--timeout", "2", certificates=directory)


def wait(address: str) -> None:
    """Until the application behind it answers."""
    for _ in range(300):
        try:
            with urllib.request.urlopen(address, timeout=2):  # noqa: S310 - our own container
                return
        except urllib.error.HTTPError as error:
            if error.code < 500:
                return
        except OSError:
            pass
        time.sleep(0.2)
    sys.exit(f"{address} does not answer")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", default="10")
    parser.add_argument("--group", choices=sorted(GROUPS))
    options = parser.parse_args()
    wrong = 0
    names = [*EXPECTATIONS, "pay"]
    with lab() as certificates:
        app = compose("port", "many", "8000", certificates=certificates).strip().rpartition(":")[2]
        wait(f"http://localhost:{app}")
        for title, (service, port, scheme, http, repaired) in SERVERS.items():
            if options.group and title not in GROUPS[options.group]:
                continue
            found = compose("port", service, str(port), certificates=certificates)
            target = f"{scheme}://localhost:{found.strip().rpartition(':')[2]}"
            if scheme == "http" and http != "2":
                wait(target)
            for kind in ("faulty", "repaired"):
                cases = [*(case(name, kind) for name in EXPECTATIONS), pay(kind)]
                ca = f"ca = '{certificates}/ca.pem'\n" if scheme == "https" else ""
                path = Path(certificates) / "races.toml"
                path.write_text(
                    f'target = "{target}"\nhttp = "{http}"\n{ca}{PROBE}{"".join(cases)}'
                )
                done = subprocess.run(
                    [SCRIPT, "run", "--json", "--rounds", options.rounds, path],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if not done.stdout:
                    sys.exit(f"{title}: {done.stderr}")
                results = json.loads(done.stdout)["cases"]
                wanted = "broken" if kind == "faulty" and repaired == "held" else repaired
                sys.stdout.write(f"{title}, {kind}\n")
                for one in results:
                    is_right = one["verdict"] == wanted
                    wrong += not is_right
                    mark = "" if is_right else f"  WRONG, wanted {wanted}"
                    sys.stdout.write(
                        f"  {one['name']:10}{one['verdict']:12}{one['summary']}{mark}\n"
                    )
                sys.stdout.flush()
    chosen = GROUPS[options.group] if options.group else SERVERS
    sys.stdout.write(f"{wrong} of {len(chosen) * 2 * len(names)} wrong\n")
    sys.exit(wrong > 0)


if __name__ == "__main__":
    main()
