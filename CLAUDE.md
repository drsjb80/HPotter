# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

HPotter is a honeypot. It listens on configured ports, and for each incoming
connection it spins up a throwaway Docker container running a real service
(httpd, telnet, etc.), then proxies bytes between the attacker and that
container while logging connection metadata and (optionally) the traffic to a
database. Each connection gets its own fresh container, which is stopped and
removed when the connection ends.

## Commands

The project uses a checked-in virtualenv at `venv/`. Activate it first:

```bash
source venv/bin/activate
pip install -r requirements.txt     # core deps; Docker daemon must be running
```

Run the honeypot (reads `config.yml` and `containers.yml` by default):

```bash
# SQLite (default, uses config.yml)
sudo python3 -m src

# PostgreSQL (via environment variables)
export DB_TYPE=postgresql
export DB_HOST=your-postgres-host.rds.amazonaws.com
export DB_NAME=hpotter
export DB_USER=hpotter
export DB_PASSWORD=your_password
sudo python3 -m src

# or, after `setcap cap_net_bind_service` on the python binary, without sudo:
python3 -m src
# override config sources (both flags are append-style, repeatable):
python3 -m src --config config.yml --container containers.yml --loglevel debug
```

Database configuration uses environment variables with `config.yml` as fallback:
- `DB_TYPE` — `sqlite` or `postgresql` (default: `sqlite`)
- `DB_NAME` — database name (default: `hpotter.db`)
- `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` — PostgreSQL credentials

Tests are plain `unittest.TestCase` classes under `test/`, runnable with
either `pytest` (preferred) or the stdlib runner:

```bash
python3 -m pytest                               # all tests
python3 -m pytest test/test_listen_thread.py    # one module
python3 -m pytest test/test_listen_thread.py -k test_remote_ip_check  # one test
python3 -m unittest discover -s test            # stdlib equivalent
```

The metrics tests self-skip when `prometheus_client` is not installed (it's an
optional dependency). Everything else should pass; `geoip2` (listed in
`requirements.txt`) must be installed or `test_listen_thread.py` fails to
import.

Optional extras: `prometheus_client` (metrics on port 8000, see
`prometheus.yml`) and `geoip2` + a `GeoLite2/GeoLite2-City.mmdb` file (source
IP geolocation). Both degrade gracefully to disabled when absent.

## Architecture: the connection lifecycle

The threading model is the core of the design. Follow one connection through:

1. **`src/__main__.py` → `src/app.py:main`** — parses args, builds `HP`,
   calls `startup()`, then blocks on a `threading.Event` until SIGINT/SIGTERM
   (`GracefulKiller` sets the event), then `shutdown()`.

2. **`HP.startup`** — loads `config.yml` (single YAML doc, DB settings),
   opens the `Database`, optionally starts the Prometheus HTTP server, then
   for each YAML doc in `containers.yml` (multi-doc via `safe_load_all`)
   creates and `.start()`s a `ListenThread`.

3. **`src/listen_thread.py:ListenThread`** (a `threading.Thread`) — binds one
   socket on `listen_port`, accepts in a loop with a 5s timeout so it can
   notice `shutdown_requested`. Per accepted connection it: optionally wraps
   the socket in TLS (`_gen_cert` builds a hardened self-signed cert via the
   `cryptography` lib at startup), writes a `Connections` row (with geolocation
   if available), and submits a `ContainerThread.run` to a
   `ThreadPoolExecutor`. `container_list` tracks (future, thread) pairs and is
   pruned/used for shutdown.

4. **`src/container_thread.py:ContainerThread`** — a plain class (NOT a Thread;
   its `run` is submitted to the executor). It launches a Docker container via
   `docker.from_env()`, discovers the container's bridge IP/port, retries the
   socket connection up to ~10×, then starts two `OneWayThread`s and joins
   them. Cleans up the container (stop + remove) and all sockets in `finally`.

5. **`src/one_way_thread.py:OneWayThread`** (a `threading.Thread`) — proxies
   bytes in ONE direction. Two are created per connection: `request`
   (client→container) and `response` (container→client). Each enforces
   configurable limits: `{direction}_length` (max bytes), `{direction}_commands`
   (max delimiter-separated commands), `socket_timeout`. The `response` thread
   takes a `remote_ip` and refuses to write if the destination peer doesn't
   match (anti-redirection check). Traffic is saved to the `Data` table only
   when `{direction}_save` is set.

### Supporting modules

- **`src/database.py:Database`** — SQLAlchemy 2.0 engine and session management.
  `write()` serializes ALL writes through a single `threading.Lock` (required
  for SQLite under the multi-threaded model above). Reads DB config from
  environment variables (DB_TYPE, DB_HOST, etc.) or falls back to `config.yml`.
  Supports SQLite and PostgreSQL.
- **`src/tables.py`** — SQLAlchemy ORM models: `Connections`, `Credentials`,
  `Data`. Table names are auto-derived as the lowercased class name.
- **`src/lazy_init.py:lazy_init`** — decorator on several `__init__` methods
  that auto-assigns constructor args to `self.<argname>`. If you read an
  `__init__` and don't see `self.foo = foo`, this decorator is why `self.foo`
  exists.
- **`src/metrics.py`** — Prometheus counters/gauges, with `_DummyMetric` no-op
  fallbacks when `prometheus_client` is missing.
- **`src/logger.py` / `src/logging.conf`** — shared `hpotter` logger; level is
  overridden at runtime by `--loglevel`.

## Configuration

- **`config.yml`** — global settings, primarily the `database:` block. Loaded
  as a single document.
- **`containers.yml`** — one YAML document PER listener. Keys include
  `container` (Docker image), `listen_port`, `listen_address`, `TLS`,
  `request_save`/`response_save`, `socket_timeout`, the `*_length`/`*_commands`/
  `*_delimiters` limits, `threads` (executor pool size), and `arguments` (an
  `ast.literal_eval` string of kwargs passed to Docker). A `serial:` key, if
  present, is auto-incremented and rewritten on startup. See `README.md` for
  the full key list.
- **`telnet-debian/`** — Dockerfile for a one-shot Debian telnet target image
  used as a honeypot container.

## Conventions specific to this repo

- Don't busy-wait and avoid arbitrary timeouts where a blocking/event-driven
  approach works (see Coding preferences below); the accept loop's 5s timeout
  exists specifically to poll the shutdown flag.
- Sockets, Docker clients, and DB sessions must be closed in `finally` blocks —
  FD/container leaks are a recurring concern here.
- Outstanding TODO from `NOTES.md`: TLS policy is hardcoded in
  `listen_thread._harden`; exposing it via config was suggested but not done.

## Coding preferences

The owner's general rules, copied here so they travel with the repo.

### Languages & Tools
- **Primary languages**: Python, Java, JavaScript
- **Occasional languages**: Scheme/Racket, Prolog
- **Version control**: Git
- Use `python3` as the Python interpreter

### Coding Philosophy

#### Simplicity First
Write code that is easy for students to read and understand. Prefer:
- Clear, descriptive variable and function names
- Short functions that do one thing
- Explicit over clever: avoid one-liners, tricks, or overly idiomatic
  constructs that obscure intent
- Clear, concise logging messages
- Yoda-style comparisons (`if 0 == x`, not `if x == 0`)
- Avoid premature optimization
- When there are several approaches, show the simplest first and mention the
  others briefly
- Favor standard library solutions over third-party dependencies when
  reasonable

#### Comments
- Comments explain *why*, not *what*; readable code already says what it does
- Comment only when the reasoning is non-obvious (a hidden constraint,
  workaround, or design decision), when behavior would surprise a reader, or
  when there is a subtle invariant or assumption

#### Immutability
- Prefer immutability and pure functions where practical
- Avoid mutators/setters; use constructors instead
- Prefer cloning over mutation

### Language Specifics
- **Python**: lint with `ruff`; no type hints
- **JavaScript**: always use strict equality (`===`, `!==`)
- **CSS**: size with `rem`, `em`, and percentages rather than pixels; use named
  colors rather than hex values

### Resources, Errors, and Threading
- I'm always interested in thread safety
- Close sockets, containers, database connections, and other resources in
  `finally` blocks, including on error paths; file-descriptor and container
  leaks are a recurring problem
- Use context managers (`with`) for files and temporary resources where
  practical
- Serialize database writes with a lock when several threads write
- Handle errors explicitly; don't swallow broad exceptions
- Log exceptions at the right level (`debug`, `warning`, `error`)
- Don't busy-wait or use arbitrary timeouts where a blocking or event-driven
  approach works; use `threading.Event` for cross-thread signaling. A short
  socket timeout is fine when it exists only to poll a shutdown flag.

### Test-Driven Development
- Write tests before or alongside implementation
- Tests should be small, focused, and independently runnable
- Aim for 90% unit-test coverage; flag any untested paths
- Run the unit and system tests yourself, and add tests when appropriate
- Use the standard framework for each language:
  - Python: `pytest`
  - Java: `JUnit`
  - JavaScript: `Jest`

### Static Analysis
- Always lint code before considering it done:
  - Python: `ruff`
  - Java: `Checkstyle` or `SpotBugs`
  - JavaScript: `ESLint`
- Flag lint violations in responses; don't suppress warnings without
  explaining why

### Security
- Always use secure coding practices, and review changes against the OWASP
  Top 10
- Always sanitize user input
- Check for vulnerable dependencies, including transitive ones: run
  `npm audit`, `pip-audit`, or the language's equivalent and act on the output
- When fixing a vulnerability, draw on published security advisories and
  upstream patches

### Git Practices
- Suggest meaningful, atomic commit messages
- Prefer small, focused commits over large ones
- Use conventional commit style where appropriate (`feat:`, `fix:`, `test:`,
  `refactor:`)

### Memory & Context
- Save project context, decisions, and non-obvious findings to memory at the
  end of significant conversations: architectural decisions, unusual blockers,
  workarounds, and stakeholder constraints
