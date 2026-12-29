<img src=".github/logo.svg" width="72" height="72" alt="">

# racewindow

Tests in your own pipeline whether an action that may happen once can happen twice when requests arrive together.

Not released yet.

## Install and update

```sh
uv tool install git+https://github.com/umpty/racewindow@release
uv tool upgrade racewindow
```

[uv](https://docs.astral.sh/uv/) 0.14 or newer brings the right Python with it.

## Usage

A coupon works once, a balance does not go below zero, the last ticket is sold to one person. The code checks that and then writes it down, and between the two there is a moment in which a second request passes the same check. racewindow sends requests that arrive in that moment, and then asks your application what the state is.

Say in a file what makes a fresh state, which requests race, and what must be true afterwards:

```toml
target = "http://localhost:8000"
probe = { request = "GET /test/wait" }

[case.coupon]
before = { request = "POST /test/coupon", save = "code" }
race = { request = "POST /cart/coupon", body = "code={code}", refused = 409, times = 20 }
after = { request = "GET /cart", expect = "discount == 10" }
```

```sh
racewindow run races.toml
```

```
coupon    BROKEN      discount is 30, expected 10 (3 of 20 accepted), in 7 of 50 rounds
                      usual repair: make the check and the write one step: a unique index on what may exist once, or an UPDATE that only matches while it is unused
withdraw  held        50 rounds, 20 requests sent within 0.4 ms (median), at least 16 handled at once
```

It goes by the state and not by the answers: twenty times `200` and one discount is fine, when the application answers a repeat with the first answer on purpose.

To try it on a shop with six such faults:

```sh
git clone https://github.com/umpty/racewindow
cd racewindow
uv run python -m tests.shop "$(mktemp -d)/shop.db" --pause 0.005 &
racewindow run examples/shop.toml
```

### What the words mean

| Word | Exit code | Means |
|---|---|---|
| held | 0 | Every round that counted ended as expected, and the server was seen handling requests at the same time |
| BROKEN | 1 | What had to be true was not, in at least one round |
| | 2 | Wrong usage, or a file that is refused. Nothing was sent |
| error | 3 | The case could not be finished, or the state was wrong while a request got no answer or none was accepted. The reason is next to it |
| not tested | 4 | Nothing broke, and nothing shows that it could have |

With several cases 1 goes before 3, and 3 before 4. After a signal the exit code is 128 plus its number, and what was found until then is still printed.

A race is chance, so held never means safe. After 50 rounds a fault that shows in 6 percent of the rounds or more would have been seen, with 95 percent certainty. `--rounds` takes more, up to 1000.

### What makes it held

A server that handles one request at a time never shows the fault, neither does one that refuses everything, and neither does a lock in front of your code. So a case is only held when all of this was seen, and when one is missing the output says which:

- One after another, the requests did what is expected and at least one was accepted. When that already goes wrong it is no matter of a race, and the output says so.
- One after another, the requests changed a value that `after` compares. A misspelled field that the application answers with `200` and no action changes nothing.
- `before` makes the same start twice. A state that is not there before the action (a 404, an empty list, a field that comes later) is a start too, when it is the same twice. A state from an earlier round is an error of the case, exit 3, and never BROKEN.
- Every request that was refused was refused the way that `refused` names, and at least one was accepted. A limit in front of the application that answers another status, such as 403, is no refusal by the rule, and the round does not count. A limit that answers the same status as the rule cannot be told apart: switch it off for the test. Next to held the output names the status that was counted as the refusal.
- The state agrees with the answers. A round has to change a value that `after` compares, and it may not accept more requests than were accepted when they came one after another (with one request in `race`): a guard in front that answers `200` and an error to all but one is not the rule, and the case is not tested, with both numbers in the message. An application that refuses by the rule with a `200` looks the same in both and is not told apart. The same goes for an application that accepts first and decides later, for example with a `202` and a check in the background: the case is not tested with both numbers named, and `wait` on `after` lets the work end first. With different requests in `race` the order changes the numbers, so there the output only names them next to held.
- At least two requests were under way at the same moment, each complete and not answered yet, and at least one was accepted. Rounds without that do not count, and are named.
- The server handles more than one request at a time. That takes a `probe`: a request that waits 200 ms in your application. Twenty of them together have to be clearly faster than one after another.
- The probe went through the same locks as the racing requests. Every cookie, `Authorization` and other header that all racing requests send alike has to be sent by the probe too, or the case is not tested. The same goes for a value in the query or the body when its name says that it is a lock or a key (token, session, sid, csrf, auth, api key, idempotency); any other shared value in a body or path is not looked at, and next to held the output names what all requests sent alike and the probe did not, and never the values. A body is read as a form, as JSON or not at all by its `Content-Type`; a body that is neither is named "the body". A field called `request_id` is only named there: it is no repeat key by its name.
- The requests did not share one idempotency key, in a header, in the query or in the body. With a header such as `Idempotency-Key = "{unique}"` all twenty carry the same key and only one reaches the action: use `{unique}-{n}`.
- Nothing came from a cache: an answer with an `Age` header is an error, and every request says `Cache-Control: no-cache`.

Let the probe wait where your action waits, which is mostly the database: `SELECT pg_sleep(0.2)`. A probe can use the saved names of its case, so put it in the case. Here PHP locks the session file, and only a probe with that session shows it:

```toml
[case.coupon]
probe = { request = "GET /wait?session=1", headers = { Cookie = "PHPSESSID={sid}" } }
before = [
  { request = "POST /new", save = "id" },
  { request = "POST /login", save = { sid = "cookie:PHPSESSID" } },
]
race = { request = "POST /cart/coupon", body = "id={id}", headers = { Cookie = "PHPSESSID={sid}" }, refused = 409, times = 20 }
after = { request = "GET /cart?id={id}", expect = "discount == 10" }
```

Start the application for the test with as many workers or threads as in production: the development server of many frameworks has one.

The clock of the application can only lower a verdict. When the answers to the racing requests have the header `Racewindow-Handled`, with the begin and the end in seconds, the output tells how close together the requests really reached your code, and when it shows that the application handled them one after another the case is not held. Read the body before you take `begin`: the headers arrive first and the end of the body is held back for a moment, so a clock taken earlier makes every request with a body overlap:

```python
def times(app):
    def timed(environ, start_response):
        length = int(environ.get("CONTENT_LENGTH") or 0)
        environ["wsgi.input"] = io.BytesIO(environ["wsgi.input"].read(length))
        begin = time.time()

        def respond(status, headers, *rest):
            headers.append(("Racewindow-Handled", f"{begin:.6f} {time.time():.6f}"))
            return start_response(status, headers, *rest)

        return app(environ, respond)

    return timed
```

Without it, `sent within` is the time between the first and the last request leaving this machine.

### What it may reach

- Only this machine. Every address that the name of the target stands for has to be a loopback address. The name is looked up once, and only the address that was checked is connected to.
- Another host has to be named in the file, with who agreed and until when, at most a year ahead:

  ```toml
  target = "https://staging.example.com"

  [agreement]
  host = "staging.example.com"
  by = "Kim Jansen, operations"
  until = 2027-03-31
  ```

- Redirects are never followed.
- At most 30 requests at once, and one group a second. It does not look for places to test, and is no load test.

The requests are real. When the action pays or mails, let your test environment do that with a stand-in. A local port that is forwarded to another machine looks like this machine.

### Tried on

`make frameworks` runs a small shop with a coupon that may be used once, faulty and repaired, in a container for each (20 rounds, 20 requests, 127.0.0.1 only):

| Server | Faulty | Repaired |
|---|---|---|
| PHP 8.2 under Apache (prefork), sessions | BROKEN | held |
| The same, one session for all requests, probe with that session | not tested | |
| The same, a session for each request | BROKEN | held |
| `php -S`, which has one process | not tested | |
| Node 24 | BROKEN | held |
| Flask under gunicorn, 2 workers of 16 threads | BROKEN | held |
| Flask development server without threads | not tested | |

With one session for all requests and a probe without that session, the result is `not tested` too: the output says that the racing requests share a cookie that the probe does not use.

## Configuration

| Key | Default | |
|---|---|---|
| `target` | | `http://` or `https://`, a host, and if needed a port and a path before every request |
| `probe` | none | A request that waits in the application |
| `rounds` | 50 | 1 to 1000. `--rounds` goes before it |
| `timeout` | 10 | Seconds for a complete answer |
| `http` | `"auto"` | `"2"`, `"1.1"`, or HTTP/2 when an `https` server offers it |
| `ca` | | A file with the certificate of your own authority. Certificates are always checked |
| `headers` | | For every request of the file. Also possible in a case and in a request |
| `agreement` | | See above |
| `case.<name>` | | `before`, `race`, `after`, `headers` and a `probe` of its own |

`before`, `race` and `after` are one request or a list of them. Each request has:

| Key | In | |
|---|---|---|
| `request` | all | A method and a path, such as `"POST /cart/coupon"` |
| `headers`, `body`, `json` | all | `body` is a form unless `headers` says otherwise. `json` is a table or a list |
| `status` | all | The status that is good, or a list. Any 2xx without it. In `race` it is what counts as accepted |
| `save` | `before` | Names for later: `"code"`, `["code", "cart"]`, or `{ id = "cart.id", sid = "cookie:session", token = "header:x-csrf" }` |
| `each` | `before` | `true` runs it once for each racing request, which then has values of its own |
| `refused` | `race` | The status of a proper refusal by the rule under test, or a list. Without it a refusal is not told apart from a limit in front of the application, and the case is not held |
| `times` | `race` | How many of this request. All together 2 to 30 |
| `expect` | `after` | What must be true of the JSON answer |
| `wait` | `after` | Seconds to wait first, for work that goes on after the answer |

Between braces goes a saved name, `{env:NAME}` from the environment, `{n}` for the number of the racing request, or `{unique}` for a text that is new in every round. In a path and a form the value is escaped, and `"{id}"` alone in `json` stays a number.

`expect` compares fields with `==`, `!=`, `<`, `<=`, `>` and `>=`, joined by `and`: `"items[0].total == {total} and size(coupons) <= 1"`. `$` is the whole answer, `size()` counts, and `number()` reads a text such as `"10.00"` as a number. A field that is not there is an error and no fault.

Two different requests, each with a session of its own:

```toml
[case.pay-while-adding]
before = [
  { request = "POST /test/cart", save = "cart" },
  { request = "POST /test/login", each = true, save = { sid = "cookie:session" } },
]
race = [
  { request = "POST /cart/{cart}/items", headers = { Cookie = "session={sid}" }, json = { item = 7 }, refused = 409, times = 10 },
  { request = "POST /cart/{cart}/pay", headers = { Cookie = "session={sid}" }, refused = 409 },
]
after = { request = "GET /test/cart/{cart}", expect = "paid == total" }
```

PHP handles requests with the same session one after another, which hides a fault. So give each its own.

## In a pipeline

```yaml
- run: racewindow run races.toml --junit report.xml
```

`--dry-run` shows what would be sent and sends nothing. `--json` prints one document, `--junit` writes a report in which `not tested` is an error, because most pipelines show a skipped test as fine. `--verbose` names every request on standard error. Values of saved cookies and headers, values from the environment and what goes into a header are hidden in all output, but never the names of headers and cookies, and a plain number only when it is saved or comes from the environment, and answers are never printed, except for the values that `expect` compares.

The JSON document has `format`, `racewindow`, `target`, `address`, `http`, `started`, `exit_code` and `cases`. Each case has:

| Field | |
|---|---|
| `name`, `verdict`, `summary`, `notes` | `held`, `broken`, `not_tested` or `error`, and the text for people |
| `broken_in_turn` | Whether it already went wrong one after another |
| `rounds_planned`, `rounds_run`, `rounds_counted`, `rounds_broken` | |
| `sent_within_ms`, `arrived_within_ms` | Median, the second by the clock of the application |
| `handled_at_once`, `evidence` | At least so many, known from `probe` |
| `chance_not_excluded` | A fault that shows in a smaller part of the rounds may have been missed (95 percent) |
| `rounds` | For each round `broken`, `unclear`, `found`, `not_counted`, `sent`, `accepted`, `unanswered`, `server_errors`, `limited`, `sent_within_ms`, `arrived_within_ms`, `under_way_at_once` and `handled_at_once` |

## How the requests arrive together

Every request is sent except for its end. A tenth of a second later all ends go at once. Over HTTP/1.1 that is one byte on a connection for each request. Over HTTP/2 the ends of all requests are one write on one connection, so they do not drift apart on the way. A proxy in front of your application can undo that, because it opens connections of its own: test the application itself when you can.

## Development

```sh
make check
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
