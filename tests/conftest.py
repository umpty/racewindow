import signal
import ssl
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path

import pytest
import trustme
from tests.program import Program
from tests.servers import Served, serve, shop_in


@pytest.fixture
def program(tmp_path: Path) -> Program:
    return Program(tmp_path)


@pytest.fixture
def start() -> Iterator[Callable[[AbstractContextManager[Served]], Served]]:
    """Starts a server that stops with the test."""
    with ExitStack() as stack:
        yield stack.enter_context


@pytest.fixture
def shop(tmp_path: Path) -> Iterator[Served]:
    with serve(shop_in(tmp_path)) as served:
        yield served


@pytest.fixture
def authority(tmp_path: Path) -> tuple[ssl.SSLContext, Path]:
    """A certificate for 127.0.0.1 and localhost, and the file with who signed it."""
    made = trustme.CA()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    made.issue_cert("127.0.0.1", "localhost").configure_cert(context)
    path = tmp_path / "ca.pem"
    made.cert_pem.write_to_path(path)
    return context, path


@pytest.fixture(autouse=True)
def keep_signals() -> Iterator[None]:
    """A test that runs the program in this process may not leave its handlers behind."""
    kept = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    yield
    for number, handler in kept.items():
        signal.signal(number, handler)
