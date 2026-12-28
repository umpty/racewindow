# Brief

| Field | Value |
|---|---|
| Size | tool |
| Blueprint | [security-tool.md](https://github.com/umpty/handbook/blob/main/blueprints/security-tool.md) and [cli.md](https://github.com/umpty/handbook/blob/main/blueprints/cli.md) |
| Stack | python |
| Owner | ssl |

## Problem

A coupon that may be used once, a balance that may not go below zero: the code checks and then writes, and two requests that arrive together both pass the check. Ordinary tests send one request after another and never see it. Testers have good tools for the attack. Developers who want to know it on every change have to judge the answers themselves, or get a green result from a run in which nothing arrived together.

## Users

Developers of a web application, on their own machine and in their pipeline, with a test environment that they can bring into a known state. They know HTTP and their own code. They need not know how a race is provoked.

## Prior art

Run on 2026-12-28 in a container with Linux, against the shop in `tests/shop.py`: threads, SQLite and 5 ms between the check and the write. `one at a time` is the same shop with a server that handles one request at a time.

| Tool | Used or read | Gets right | Gets wrong | We take |
|---|---|---|---|---|
| PhotoFinish 0.1.0 | Used | The closest: scenarios in a file, a rule about the state afterwards, HTTP/2 in one write, JUnit and SARIF. Found the coupon and the withdrawal in 10 of 10 rounds | Says HELD with exit 0 about the faulty shop when the server handles one request at a time. Says HELD with exit 0 when all twenty requests are answered with 404 and the rule is about a limit. Any host is allowed once it is in the file, up to 1000 copies | The rule about the state, the masked secrets |
| race-the-web 2.0.1 | Used | Simple file, groups equal answers | Panics at the start when built with Go 1.27, runs when built with 1.13. Showed five accepted coupons and exited 0: a person has to judge. Hung on the server that handles one at a time. Last commit in 2022. Run again on 2026-12-28 against PHP under Apache (`make frameworks`, Go 1.13, 20 requests): without a cookie 15 coupons were used and it exited 0, with one shared session cookie 1 coupon was used, because PHP locks the session, and it exited 0 too: it cannot tell a race from a lock | |
| h2spacex 1.2.2 | Used | HTTP/2 with the last frames held back, from Python | A library: every step, the state and the verdict are yours to write. GPL | Holding back the last frames |
| Turbo Intruder, Burp Repeater | Read, the manual | The reference for the technique | Needs Burp and a person who judges | The limits of the technique |
| Raceocat | Read, the manual | Easy to use, spreads over several machines | PHP services and a browser extension, for testers | |

The technique is described in "Smashing the state machine" (PortSwigger, 2023).

## What makes this one worth using

"Held" has to be earned. The same requests first go one after another, so a wrong expectation is not called a race. A round only counts when requests were under way together and at least one was accepted. And nothing is called held before the server was seen handling more than one request at a time, by a request that waits or by its own clock. Everything else is "not tested", with an exit code of its own.

## Stack

Python: the users are developers, the work is glue, and `h2` leaves it to the caller when each frame is sent ([stack.md](https://github.com/umpty/handbook/blob/main/stack.md), step 2 and 4). Go was ruled out because its HTTP/2 client decides that itself. Two dependencies, `h11` and `h2`, both MIT: they know the rules of HTTP and leave the connection to us.

## Scope

- `racewindow run` with cases in a TOML file: `before`, `race`, `after`, over HTTP/1.1 and HTTP/2, one request many times or different ones against each other.
- The verdicts held, broken, not tested and error, with exit codes 0, 1, 4 and 3.
- Text, JSON and JUnit. A dry run.
- The usual repair next to a broken case.

## Non goals

- Finding places to test, other weaknesses, breaking rate limits, load tests.
- Raw packets, which need root and would allow more than 30 requests at once.
- Reading the state from anything but a JSON answer.
- Undoing what the requests did.

## Updates

`uv tool install` and `uv tool upgrade` from the `release` branch. Nothing is stored. The keys of the file and the fields of the JSON document are public interface.

## Budgets

| Budget | Target | Measured by |
|---|---|---|
| Start, median of `--version` | under 200 ms | `make bench` |
| 20 requests over HTTP/1.1 on this machine, first to last | median under 2 ms | `make bench` |
| 30 requests over HTTP/2 on this machine, first to last | median under 0.5 ms | `make bench` |
| 10 rounds of a quick application, with everything around them | under 15 s | `make bench` |

## Entry points

| Input | Defended against |
|---|---|
| Arguments | Parsed into types before the file is read. There is no option that widens what may be reached |
| The file | Up to 1 MiB. Every key, name, method, path, header and expectation is checked before the first request, and an unknown key is refused. A path starts with `/`, `Host` cannot be set, and a password in the target is refused |
| The target | Looked up once. Every address has to be loopback, or the file names the host, who agreed and an end date within a year, which is looked at again before every request. Connections go to the address that was checked. Proxies of the environment are not used |
| The environment | Only the variables that the file names. Hidden in all output |
| Answers | Up to 1 MiB of body and 64 KiB of head, with one deadline for the whole answer. Parsed by `h11` and `h2`, as JSON with every digit. Redirects are not followed. A saved value is escaped in a path and a form, and refused in a header when it has a line break |
| Text from answers in the output | Only the values that an expectation compares, at most 80 characters, without secrets and with control characters written out. Never the body, and never the words of a parser that repeats it |
| Signals | The first one closes all connections and prints what was found. Requests that were held back are never completed |

Out of scope: a port on this machine that is forwarded to another one, an application that lies about its times, a cache that joins equal probes into one without an `Age` header, and what the application does with a request after it answered, unless `wait` is long enough.

## Choices

- **Proof from a request that waits, not from the time of the race.** Seen from outside, the time on the way and the work at the same time look alike for quick requests. Only work that is much longer than the way shows the difference: the time of the fastest other request is taken off, and what is left has to be 100 ms or more.
- **Half as fast again is the least.** One after another a group of probes takes at least the sum of their work. The proof asks for one and a half times faster than that, which a server with two workers reaches.
- **The clock of the application can only lower a verdict.** It starts when the headers arrive and the last byte is held back, so every request with a body overlaps by construction. Held needs the probe, and the probe has to go through the same locks as the racing requests.
- **Held asks for all proofs at once, in one place (`shown` in `judge.py`),** and says which one is missing: overlap, a probe through the same cookies and headers, an action that changed a compared value, `before` that gives the same start twice, no cache, and no shared idempotency key.
- **An answer with 429, 502, 503 or 504 did not reach the application** and does not count as under way.
- **All rounds are run, also after the first fault.** How often it shows tells how wide the window is, and whether a repair helped.
- **A new connection for every group,** closed as soon as its answer is complete. Gunicorn with one worker waits two seconds for that before it takes the next request.
- **An unknown key in the file is refused** and not only warned about. A misspelled `times` or `expect` would change what is tested.

## Deviations

- **No shell completions and no manual page.** `uv tool install` has no place for them.
- **No CVSS or SARIF.** A finding is about an address and not about a line in a file.
- **No contact address in the requests.** They go to the application of the user. The name and version are in `User-Agent`.
- **A run cannot be resumed.** A case takes about a minute, and a single one can be named.

## Done

- The six faults of the shop are found and the six repairs hold, over HTTP/1.1 and HTTP/2, on SQLite and on PostgreSQL behind gunicorn, nginx and Caddy.
- A server that handles one request at a time is never held, whichever way it is reached.
- Counted at the server: never more than 30 at once, one group a second, and nothing after a signal.
- A host that is not this machine is refused without a valid agreement, and no redirect is followed.
- Marked secrets show up in no output, also when they are shorter than four characters.
- Every option, exit code, key and JSON field is documented and tested.
