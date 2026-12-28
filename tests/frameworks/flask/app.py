import sqlite3
import time

from flask import Flask, jsonify, request

app = Flask(__name__)
PATH = "/tmp/shop.db"


def connect():
    database = sqlite3.connect(PATH, timeout=20, isolation_level=None)
    database.execute("PRAGMA journal_mode = WAL")
    database.execute("CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY, balance INTEGER)")
    database.execute("CREATE TABLE IF NOT EXISTS coupon (account INTEGER NOT NULL)")
    database.execute("CREATE TABLE IF NOT EXISTS coupon_once (account INTEGER NOT NULL UNIQUE)")
    return database


def count(database, table, account):
    return database.execute(
        f"SELECT COUNT(*) FROM {table} WHERE account = ?", (account,)
    ).fetchone()[0]


@app.get("/wait")
def wait():
    time.sleep(0.2)
    return jsonify({})


@app.post("/new")
def new():
    made = connect().execute("INSERT INTO account (balance) VALUES (100)")
    return jsonify(id=made.lastrowid)


@app.get("/state")
def state():
    database, account = connect(), int(request.args["id"])
    return jsonify(
        discount=(count(database, "coupon", account) + count(database, "coupon_once", account)) * 10
    )


@app.post("/faulty/coupon")
def faulty():
    database, account = connect(), int(request.form["id"])
    if count(database, "coupon", account):
        return jsonify({}), 409
    time.sleep(0.005)
    database.execute("INSERT INTO coupon VALUES (?)", (account,))
    return jsonify({})


@app.post("/repaired/coupon")
def repaired():
    database, account = connect(), int(request.form["id"])
    time.sleep(0.005)
    made = database.execute("INSERT INTO coupon_once VALUES (?) ON CONFLICT DO NOTHING", (account,))
    return jsonify({}), 200 if made.rowcount else 409
