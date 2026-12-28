# Contributing

This project follows the [umpty handbook](https://github.com/umpty/handbook). Read `process.md` there before the first change.

```sh
make check
```

runs the lint, tests and audit of CI. `make fmt` formats. A change is ready when `make check` passes.

## Requirements

- [uv](https://docs.astral.sh/uv/) 0.14 or newer
- make and jq
- `make setup` installs the rest
- Docker with Compose, only for `make prove` and `make frameworks`

## Tests

`make test` needs no network and no Docker. It runs the shop of `tests/shop.py` with SQLite, with a wide window so that every fault shows.

```sh
make prove
```

runs the same shop without any pause on PostgreSQL, behind gunicorn, nginx and Caddy in containers, and compares every verdict with what it has to be. The workflow `prove` does that once a week and when somebody starts it. Run it before a pull request that changes how requests are sent or judged. `make bench` measures the budgets in `docs/brief.md`.

```sh
make frameworks
```

builds a small shop in PHP under Apache and under `php -S`, in Node and in Flask, runs each in a container with limits, on 127.0.0.1 only, and compares every verdict with what it has to be. Run it before a pull request that changes how a server is judged to handle requests at the same time.
