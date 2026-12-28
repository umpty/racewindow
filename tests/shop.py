"""A small shop with six faults that only show when requests arrive together, and their repairs."""

import argparse
import json
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from typing import Any, Protocol, override
from urllib.parse import parse_qs, urlsplit

TABLES = (
    (
        "CREATE TABLE account (id INTEGER PRIMARY KEY, balance INTEGER, stock INTEGER,"
        " sold INTEGER, tried INTEGER, total INTEGER, paid INTEGER)"
    ),
    "CREATE TABLE coupon (account INTEGER NOT NULL)",
    "CREATE TABLE coupon_once (account INTEGER NOT NULL UNIQUE)",
    "CREATE TABLE card (account INTEGER PRIMARY KEY, redeemed INTEGER NOT NULL)",
)
LIMIT = 3


class Database(Protocol):
    def run(self, sql: str, values: Sequence[object] = ()) -> int: ...
    def one(self, sql: str, values: Sequence[object] = ()) -> tuple[Any, ...]: ...
    def wait(self, seconds: float) -> None: ...
    def close(self) -> None: ...


class Sqlite:
    def __init__(self, path: str) -> None:
        self.connection = sqlite3.connect(path, timeout=60, isolation_level=None)

    def run(self, sql: str, values: Sequence[object] = ()) -> int:
        return self.connection.execute(sql, tuple(values)).rowcount

    def one(self, sql: str, values: Sequence[object] = ()) -> tuple[Any, ...]:
        found = self.connection.execute(sql, tuple(values)).fetchone()
        return tuple(found) if found else ()

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)

    def close(self) -> None:
        self.connection.close()


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: bytes
    headers: tuple[tuple[str, str], ...] = (("Content-Type", "application/json"),)


def reply(status: int, content: object) -> Reply:
    return Reply(status, json.dumps(content).encode())


@dataclass
class Shop:
    """Answers requests. `pause` is the time between a check and the write that relies on it."""

    connect: Callable[[], Database]
    pause: float = 0.0
    tells_times: bool = False
    seen: list[tuple[str, str]] = field(default_factory=list)

    def make(self) -> None:
        with closing(self.connect()) as database:
            for table in TABLES:
                database.run(table)

    def answer(self, method: str, target: str, body: bytes) -> Reply:
        started = time.time()
        self.seen.append((method, target))
        address = urlsplit(target)
        form = {name: values[0] for name, values in parse_qs(address.query).items()}
        form |= {name: values[0] for name, values in parse_qs(body.decode()).items()}
        with closing(self.connect()) as database:
            found = self.route(database, f"{method} {address.path}", form)
        if not self.tells_times:
            return found
        times = ("Racewindow-Handled", f"{started:.6f} {time.time():.6f}")
        return Reply(found.status, found.body, (*found.headers, times))

    def route(self, database: Database, name: str, form: dict[str, str]) -> Reply:
        if name == "POST /new":
            return self.new(database)
        if name == "GET /wait":
            database.wait(0.2)
            return reply(200, {})
        if name == "GET /state":
            return self.state(database, int(form["id"]))
        method, _, path = name.partition(" /")
        kind, _, action = path.partition("/")
        steps = ACTIONS.get(action)
        if method != "POST" or steps is None or kind not in {"faulty", "repaired"}:
            return reply(404, {})
        is_done = steps[kind == "repaired"](self, database, int(form["id"]))
        return reply(200 if is_done else 409, {"done": is_done})

    def new(self, database: Database) -> Reply:
        account = time.time_ns() % 2**31
        database.run(
            "INSERT INTO account VALUES (?, 100, 5, 0, 0, 10, NULL)",
            (account,),
        )
        database.run("INSERT INTO card VALUES (?, 0)", (account,))
        return reply(200, {"id": account})

    def state(self, database: Database, account: int) -> Reply:
        names = ("balance", "stock", "sold", "tried", "total", "paid")
        found = database.one(f"SELECT {', '.join(names)} FROM account WHERE id = ?", (account,))  # noqa: S608 - the names are above
        coupons = sum(
            database.one(f"SELECT COUNT(*) FROM {table} WHERE account = ?", (account,))[0]  # noqa: S608 - the names are here
            for table in ("coupon", "coupon_once")
        )
        return reply(200, {**dict(zip(names, found, strict=True)), "discount": coupons * 10})

    def rest(self) -> None:
        if self.pause:
            time.sleep(self.pause)


def faulty_coupon(shop: Shop, database: Database, account: int) -> bool:
    if database.one("SELECT COUNT(*) FROM coupon WHERE account = ?", (account,))[0]:
        return False
    shop.rest()
    return database.run("INSERT INTO coupon VALUES (?)", (account,)) == 1


def repaired_coupon(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    sql = "INSERT INTO coupon_once VALUES (?) ON CONFLICT DO NOTHING"
    return database.run(sql, (account,)) == 1


def faulty_withdraw(shop: Shop, database: Database, account: int) -> bool:
    if database.one("SELECT balance FROM account WHERE id = ?", (account,))[0] < 100:
        return False
    shop.rest()
    sql = "UPDATE account SET balance = balance - 100 WHERE id = ?"
    return database.run(sql, (account,)) == 1


def repaired_withdraw(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    sql = "UPDATE account SET balance = balance - 100 WHERE id = ? AND balance >= 100"
    return database.run(sql, (account,)) == 1


def faulty_buy(shop: Shop, database: Database, account: int) -> bool:
    if database.one("SELECT stock FROM account WHERE id = ?", (account,))[0] < 1:
        return False
    shop.rest()
    sql = "UPDATE account SET stock = stock - 1, sold = sold + 1 WHERE id = ?"
    return database.run(sql, (account,)) == 1


def repaired_buy(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    sql = "UPDATE account SET stock = stock - 1, sold = sold + 1 WHERE id = ? AND stock > 0"
    return database.run(sql, (account,)) == 1


def faulty_redeem(shop: Shop, database: Database, account: int) -> bool:
    if database.one("SELECT redeemed FROM card WHERE account = ?", (account,))[0]:
        return False
    shop.rest()
    database.run("UPDATE account SET balance = balance + 50 WHERE id = ?", (account,))
    return database.run("UPDATE card SET redeemed = 1 WHERE account = ?", (account,)) == 1


def repaired_redeem(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    if not database.run(
        "UPDATE card SET redeemed = 1 WHERE account = ? AND redeemed = 0", (account,)
    ):
        return False
    sql = "UPDATE account SET balance = balance + 50 WHERE id = ?"
    return database.run(sql, (account,)) == 1


def faulty_guess(shop: Shop, database: Database, account: int) -> bool:
    if database.one("SELECT tried FROM account WHERE id = ?", (account,))[0] >= LIMIT:
        return False
    shop.rest()
    return database.run("UPDATE account SET tried = tried + 1 WHERE id = ?", (account,)) == 1


def repaired_guess(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    sql = "UPDATE account SET tried = tried + 1 WHERE id = ? AND tried < ?"
    return database.run(sql, (account, LIMIT)) == 1


def faulty_add(shop: Shop, database: Database, account: int) -> bool:
    if database.one("SELECT paid FROM account WHERE id = ?", (account,))[0] is not None:
        return False
    shop.rest()
    return database.run("UPDATE account SET total = total + 10 WHERE id = ?", (account,)) == 1


def repaired_add(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    sql = "UPDATE account SET total = total + 10 WHERE id = ? AND paid IS NULL"
    return database.run(sql, (account,)) == 1


def faulty_pay(shop: Shop, database: Database, account: int) -> bool:
    total, paid = database.one("SELECT total, paid FROM account WHERE id = ?", (account,))
    if paid is not None:
        return False
    shop.rest()
    return database.run("UPDATE account SET paid = ? WHERE id = ?", (total, account)) == 1


def repaired_pay(shop: Shop, database: Database, account: int) -> bool:
    shop.rest()
    sql = "UPDATE account SET paid = total WHERE id = ? AND paid IS NULL"
    return database.run(sql, (account,)) == 1


ACTIONS: dict[str, tuple[Callable[[Shop, Database, int], bool], ...]] = {
    "coupon": (faulty_coupon, repaired_coupon),
    "withdraw": (faulty_withdraw, repaired_withdraw),
    "buy": (faulty_buy, repaired_buy),
    "redeem": (faulty_redeem, repaired_redeem),
    "guess": (faulty_guess, repaired_guess),
    "add": (faulty_add, repaired_add),
    "pay": (faulty_pay, repaired_pay),
}


def handler(shop: Shop) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def work(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            found = shop.answer(self.command, self.path, body)
            self.send_response(found.status)
            for name, value in found.headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(found.body)))
            self.end_headers()
            self.wfile.write(found.body)

        do_GET = work  # noqa: N815 - the name that http.server looks for
        do_POST = work  # noqa: N815 - the name that http.server looks for
        do_PUT = work  # noqa: N815 - the name that http.server looks for

        @override
        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


class Quiet(HTTPServer):
    request_queue_size = 128

    @override
    def handle_error(self, request: object, client_address: object) -> None:
        """A client that hangs up is no news."""


class Together(ThreadingMixIn, Quiet):
    daemon_threads = True


class OneAtATime(Quiet):
    pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--pause", type=float, default=0.0)
    parser.add_argument("--one-at-a-time", action="store_true")
    parser.add_argument("--tells-times", action="store_true")
    options = parser.parse_args()
    shop = Shop(lambda: Sqlite(options.database), options.pause, options.tells_times)
    shop.make()
    kind = OneAtATime if options.one_at_a_time else Together
    with kind((options.host, options.port), handler(shop)) as server:
        sys.stdout.write(f"{server.server_address[1]}\n")
        sys.stdout.flush()
        server.serve_forever()


if __name__ == "__main__":
    main()
