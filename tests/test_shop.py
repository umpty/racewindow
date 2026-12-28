"""Every fault of the shop is found, and every repair holds. The same over HTTP/2."""

import ssl
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from tests.program import EXPECTATIONS, Program, case, pay
from tests.servers import Served, serve, serve_two, shop_in

type Start = Callable[[AbstractContextManager[Served]], Served]


def cases(kind: str) -> list[str]:
    return [*(case(name, kind) for name in EXPECTATIONS), pay(kind)]


def test_finds_all_six_faults(shop: Served, program: Program) -> None:
    code, found = program.json(program.write(shop.target, *cases("faulty")))
    assert code == 1
    assert {name: one["verdict"] for name, one in found.items()} == dict.fromkeys(
        [*EXPECTATIONS, "pay"], "broken"
    )
    assert found["coupon"]["summary"].startswith("discount is ")
    assert not any(one["broken_in_turn"] for one in found.values())


def test_says_held_of_all_six_repairs(shop: Served, program: Program) -> None:
    code, found = program.json(program.write(shop.target, *cases("repaired")))
    assert code == 0, found
    assert {one["verdict"] for one in found.values()} == {"held"}
    assert {one["evidence"] for one in found.values()} == {"probe"}
    assert all(one["handled_at_once"] > 1 for one in found.values())


def test_finds_the_fault_over_http_2(tmp_path: Path, start: Start, program: Program) -> None:
    served = start(serve_two(shop_in(tmp_path)))
    path = program.write(served.target, case("coupon"), top='http = "2"\n')
    code, found = program.json(path)
    assert (code, found["coupon"]["verdict"]) == (1, "broken")
    assert found["coupon"]["rounds"][0]["accepted"] > 1


@pytest.mark.parametrize("http", ["auto", "1.1"])
def test_checks_the_certificate(
    http: str,
    tmp_path: Path,
    start: Start,
    program: Program,
    authority: tuple[ssl.SSLContext, Path],
) -> None:
    context, ca = authority
    served = start(serve(shop_in(tmp_path), tls=context))
    target = served.target.replace("http:", "https:")
    top = f'http = "{http}"\n'
    path = program.write(target, case("coupon", "repaired"), top=top)
    refused = program.run("run", path)
    assert refused.returncode == 3
    assert "the certificate is refused" in refused.stderr
    assert served.shop.seen == []
    path = program.write(target, case("coupon", "repaired"), top=f"{top}ca = '{ca}'\n")
    code, _ = program.json(path)
    assert code == 0


def test_takes_http_2_when_the_server_offers_it(
    tmp_path: Path, start: Start, program: Program, authority: tuple[ssl.SSLContext, Path]
) -> None:
    context, ca = authority
    context.set_alpn_protocols(["h2"])
    served = start(serve_two(shop_in(tmp_path), tls=context))
    target = served.target.replace("http:", "https:")
    path = program.write(target, case("coupon", "repaired"), top=f"ca = '{ca}'\n")
    done = program.run("run", "--json", path)
    assert '"http": "2"' in done.stdout
    assert done.returncode == 0


def test_refuses_http_2_that_is_not_there(
    tmp_path: Path, start: Start, program: Program, authority: tuple[ssl.SSLContext, Path]
) -> None:
    context, ca = authority
    served = start(serve(shop_in(tmp_path), tls=context))
    target = served.target.replace("http:", "https:")
    done = program.run(
        "run", program.write(target, case("coupon"), top=f"http = '2'\nca = '{ca}'\n")
    )
    assert done.returncode == 3
    assert "does not offer HTTP/2" in done.stderr


def test_a_body_larger_than_the_window_arrives(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve_two(shop_in(tmp_path), window=1000))
    padding = "x" * 5000
    long = case("coupon", "repaired").replace('id={id}", times', f'id={{id}}&p={padding}", times')
    code, _ = program.json(program.write(served.target, long, top='http = "2"\n'))
    assert code == 0


def test_a_server_that_takes_few_streams_is_not_tested(
    tmp_path: Path, start: Start, program: Program
) -> None:
    served = start(serve_two(shop_in(tmp_path), most=5))
    path = program.write(served.target, case("coupon"), top='http = "2"\n', probe="")
    code, found = program.json(path)
    assert (code, found["coupon"]["verdict"]) == (3, "error")
    assert "allows only 5 requests" in found["coupon"]["summary"]
