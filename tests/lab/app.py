"""The shop on PostgreSQL behind any WSGI server."""

import os
import re
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import pg8000.dbapi  # type: ignore[import-untyped]  # it has no types
from tests.shop import Shop

type Respond = Callable[[str, list[tuple[str, str]]], object]


class Postgres:
    def __init__(self) -> None:
        self.connection = pg8000.dbapi.connect(
            user="postgres", password=os.environ["PGPASSWORD"], host=os.environ["PGHOST"]
        )
        self.connection.autocommit = True
        self.cursor = self.connection.cursor()

    def run(self, sql: str, values: Sequence[object] = ()) -> int:
        self.cursor.execute(sql.replace("?", "%s"), tuple(values))
        return int(self.cursor.rowcount)

    def one(self, sql: str, values: Sequence[object] = ()) -> tuple[Any, ...]:
        self.run(sql, values)
        found = self.cursor.fetchone()
        return tuple(found) if found else ()

    def wait(self, seconds: float) -> None:
        self.run("SELECT pg_sleep(?)", (seconds,))

    def close(self) -> None:
        self.connection.close()


SHOP = Shop(
    Postgres,
    float(os.environ.get("SHOP_PAUSE", "0")),
    "SHOP_TELLS_TIMES" in os.environ,
)


def make() -> None:
    """Waits for the database, and makes the tables once."""
    while True:
        try:
            SHOP.make()
        except pg8000.dbapi.InterfaceError:
            time.sleep(0.2)
        except pg8000.dbapi.DatabaseError as error:
            if re.search("starting up|does not accept", str(error)):
                time.sleep(0.2)
                continue
            return
        else:
            return


def app(environ: dict[str, Any], respond: Respond) -> Iterable[bytes]:
    body = environ["wsgi.input"].read(int(environ.get("CONTENT_LENGTH") or 0))
    query = environ.get("QUERY_STRING", "")
    target = environ["PATH_INFO"] + (f"?{query}" if query else "")
    found = SHOP.answer(environ["REQUEST_METHOD"], target, body)
    respond(f"{found.status} -", [*found.headers, ("Content-Length", str(len(found.body)))])
    return [found.body]


if __name__ == "__main__":
    make()
