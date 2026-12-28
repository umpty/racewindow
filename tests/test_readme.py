"""Everything the README shows is read or run."""

import datetime
import io
import re
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from tests.program import Program
from tests.servers import Served, serve, shop_in

from racewindow.plan import STEP_KEYS, TOP_KEYS, parse

type Start = Callable[[AbstractContextManager[Served]], Served]

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
TODAY = datetime.date(2026, 12, 28)


def blocks(language: str) -> list[str]:
    found = re.findall(rf"^( *)```{language}\n(.*?)^ *```", README, re.MULTILINE | re.DOTALL)
    return [re.sub(rf"^{margin}", "", text, flags=re.MULTILINE) for margin, text in found]


def test_every_example_is_a_good_file() -> None:
    whole, locked, agreement, pay = blocks("toml")
    assert parse(whole, TODAY).cases[0].together == 20
    assert parse(f"{agreement}\n{whole.partition('\n\n')[2]}", TODAY).agreement is not None
    assert parse(f'target = "http://localhost"\n{pay}', TODAY).cases[0].together == 11
    [shared] = parse(f'target = "http://localhost"\n{locked}', TODAY).cases
    assert shared.probe is not None


def test_names_every_key() -> None:
    for key in (*STEP_KEYS, *(TOP_KEYS - {"case"}), "save", "each", "times", "expect", "wait"):
        assert f"`{key}`" in README, key


def test_the_example_of_the_shop(tmp_path: Path, start: Start, program: Program) -> None:
    served = start(serve(shop_in(tmp_path, pause=0.02)))
    text = (ROOT / "examples" / "shop.toml").read_text(encoding="utf-8")
    path = program.directory / "shop.toml"
    path.write_text(text.replace("http://localhost:8000", served.target))
    code, found = program.json(path, "--rounds", "2")
    assert code == 1
    assert [one["verdict"] for one in found.values()] == ["broken", "held", "broken"]
    for name in (*found["coupon"], *found["coupon"]["rounds"][0]):
        assert f"`{name}`" in README, name


def test_the_times_of_the_example_are_read() -> None:
    [example] = blocks("python")
    names: dict[str, object] = {"time": time, "io": io}
    exec(example, names)  # noqa: S102 - our own README
    wrap = names["times"]
    assert callable(wrap)

    def app(_: object, start_response: Callable[..., object]) -> list[bytes]:
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"x"]

    seen: list[tuple[str, str]] = []
    environ: dict[str, object] = {"CONTENT_LENGTH": "3", "wsgi.input": io.BytesIO(b"a=1")}
    assert wrap(app)(environ, lambda _, headers: seen.extend(headers)) == [b"x"]
    assert environ["wsgi.input"].read() == b"a=1"  # type: ignore[attr-defined]  # a file
    begin, end = map(float, dict(seen)["Racewindow-Handled"].split())
    assert 0 <= end - begin < 10


def test_every_fence_is_one_that_github_shows() -> None:
    """A closing fence with text after it stays open, and the rest becomes part of the block."""
    is_open = False
    for number, line in enumerate(README.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("```"):
            assert "```" not in line or is_open, f"line {number}: a fence in the middle of a line"
            continue
        if is_open:
            assert stripped == "```", f"line {number}: the closing fence has text after it"
        is_open = not is_open
    assert not is_open
