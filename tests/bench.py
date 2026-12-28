"""Measures the budgets in docs/brief.md."""

import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from tests.program import SCRIPT, Program, case
from tests.servers import serve, serve_two, shop_in

from racewindow.exchange import Client, Request
from racewindow.plan import Http, Target

RUNS = 50


def spread(port: int, http: Http, count: int) -> tuple[float, float]:
    """Milliseconds between the first and the last request, the median and the largest."""
    client = Client(Target("http", "127.0.0.1", port, ""), ["127.0.0.1"], http, None, 10)
    client.start()
    request = Request("POST", "/new", (), b"a=1")
    found = [client.together([request] * count).spread / 1e6 for _ in range(RUNS)]
    return statistics.median(found), max(found)


def timed(work: Callable[[], object]) -> float:
    started = time.perf_counter()
    work()
    return time.perf_counter() - started


def main() -> None:
    def show(text: str) -> None:
        sys.stdout.write(f"{text}\n")
        sys.stdout.flush()

    def start() -> None:
        subprocess.run([SCRIPT, "--version"], check=True, capture_output=True)

    show(f"start: {statistics.median(timed(start) for _ in range(RUNS)) * 1000:.0f} ms (median)")
    with tempfile.TemporaryDirectory() as directory:
        place = Path(directory)
        with serve(shop_in(place, pause=0)) as served:
            for count in (20, 30):
                usual, most = spread(served.port, Http.ONE, count)
                show(f"HTTP/1.1, {count} requests: {usual:.3f} ms (median), {most:.3f} ms (most)")
            program = Program(place)
            path = program.write(served.target, case("coupon", "repaired"))
            seconds = timed(lambda: program.run("run", "--rounds", "10", path))
            show(f"10 rounds: {seconds:.1f} s")
    with (
        tempfile.TemporaryDirectory() as directory,
        serve_two(shop_in(Path(directory), pause=0)) as served,
    ):
        usual, most = spread(served.port, Http.TWO, 30)
        show(f"HTTP/2, 30 requests: {usual:.3f} ms (median), {most:.3f} ms (most)")


if __name__ == "__main__":
    main()
