# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

HPotter is a honeypot. It listens on configured ports, and for each incoming
connection it spins up a throwaway Docker container running a real service
(httpd, telnet, etc.), then proxies bytes between the attacker and that
container while logging connection metadata and (optionally) the traffic to a
database. Each connection gets its own fresh container, which is removed when
the connection ends. SSH and telnet are handled by HPotter itself: it accepts
any login, records the credentials, and then gives the attacker a shell in a
network-isolated container.

## Commands

Create and activate a virtualenv at `venv/` (it's in `.gitignore`), then
install the dependencies. The Docker daemon must be running.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Run the honeypot (reads `config.yml` and `containers.yml` by default):

```bash
# SQLite (default, uses config.yml)
sudo python3 -m src

# PostgreSQL (via environment variables; see .env.example)
export DB_TYPE=postgresql
export DB_HOST=your-postgres-host.rds.amazonaws.com
export DB_NAME=hpotter
export DB_USER=hpotter
export DB_PASSWORD=your_password
sudo python3 -m src

# or, after `setcap cap_net_bind_service` on the python binary, without sudo:
python3 -m src
# add config sources (both flags are append-style, repeatable):
python3 -m src --config config.yml --container containers.yml --loglevel debug
```

Database configuration uses environment variables with `config.yml` as fallback:
- `DB_TYPE` — `sqlite` or `postgresql` (default: `sqlite`)
- `DB_NAME` — database name (default: `hpotter.db`)
- `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` — PostgreSQL credentials

Tests are plain `unittest.TestCase` classes under `test/`, runnable with
either `pytest` (preferred) or the stdlib runner. CI (`.github/workflows/ci.yml`)
runs `ruff check src/ test/` and then `pytest`; do the same before calling a
change done.

```bash
ruff check src/ test/                           # lint (config in ruff.toml)
python3 -m pytest                               # all tests
python3 -m pytest test/test_listen_thread.py    # one module
python3 -m pytest test/test_listen_thread.py -k test_context_hardened  # one test
python3 -m unittest discover -s test            # stdlib equivalent
```

`prometheus_client` (metrics on port 8000, see `prometheus.yml`) and `geoip2`
are in `requirements.txt`, but the code degrades gracefully when either is
missing; the metrics tests self-skip without `prometheus_client`. `geoip2`
reads two free MaxMind databases, which aren't in git (`*.mmdb` is ignored):
`GeoLite2/GeoLite2-City.mmdb` (geolocation) and `GeoLite2/GeoLite2-ASN.mmdb`
(the VPN check). Each feature is off without its file, and the real-database
VPN test self-skips without the ASN file.

## Architecture: the connection lifecycle

The threading model is the core of the design. Follow one connection through:

1. **`src/__main__.py` → `src/app.py:main`** — parses args, builds `HP`,
   calls `startup()`, then blocks on a `threading.Event` until SIGINT/SIGTERM
   (`GracefulKiller` sets the event), then `shutdown()`.

2. **`HP.startup`** — starts the Tor and VPN checkers, loads `config.yml`
   (single YAML doc, DB settings), opens the `Database`, optionally starts the
   Prometheus HTTP server, then for each YAML doc in `containers.yml`
   (multi-doc via `safe_load_all`) creates and `.start()`s a `ListenThread`.

3. **`src/listen_thread.py:ListenThread`** (a `threading.Thread`) — binds one
   socket on `listen_port`, accepts in a loop with a 5s timeout so it can
   notice `shutdown_requested`. Per accepted connection it picks a handler by
   the listener's `type` key and submits `_handle_connection` to a
   `ThreadPoolExecutor`. On the pool thread, `_handle_connection` does the
   slow work: the TLS handshake if `TLS` is set (`_gen_cert` builds a
   hardened self-signed cert via the `cryptography` lib at startup, or loads
   `cert_file`/`key_file`), geolocation, Tor/VPN lookups, and writing the
   `Connections` row. It gives the handler its own row and calls its `run`. Keep slow
   work off the accept thread: it delays every connection on that port.
   `container_list` tracks (future, handler) pairs and is pruned and used
   for shutdown.

4. **Handlers** — plain classes, NOT Threads; their `run` is submitted to the
   executor. Each creates its own Docker client and closes it in `finally`,
   and removes its container with `remove(force=True)`.
   - **`src/container.py:Container`** (no `type`, e.g. httpd) — runs the
     image with `container_options`, finds the container's bridge IP and its
     single exposed port, tries to connect up to 9 times (2s apart), then
     starts two `OneWayThread`s and joins them.
   - **`src/ssh_container.py:SSHContainer`** (`type: ssh`) — a paramiko SSH
     server on the attacker's socket that accepts every password, saving each
     attempt as a `Credentials` row. It bridges the session channel to a shell
     in a container started with `sleep infinity` and `network_mode='none'`.
     Needs `paramiko`; without it, `type: ssh` connections are refused.
   - **`src/telnet_container.py:TelnetContainer`** (`type: telnet`) — sends
     its own `login:`/`Password:` prompts (stripping telnet IAC bytes), saves
     the `Credentials`, then bridges the socket to `docker exec` of the
     `shell` key (default `/bin/bash`) in a `sleep infinity`,
     `network_mode='none'` container. It saves `Data` rows itself.

5. **`src/one_way_thread.py:OneWayThread`** (a `threading.Thread`, used by
   `Container` only) — proxies bytes in ONE direction. Two are created per
   connection: `request` (client→container) and `response`
   (container→client). Each stops at `{direction}_length` bytes (default
   4096), `{direction}_commands` delimiter-separated commands (default 10), or
   when `socket_timeout` seconds have passed since it started; it polls its
   sockets with a 1s timeout so it can notice `shutdown()`. Traffic is saved
   to the `Data` table when `{direction}_save` is true; `ListenThread`
   defaults `request_save` to true and `response_save` to false.

### Supporting modules

- **`src/database.py:Database`** — SQLAlchemy 2.0 engine and session management.
  For SQLite, `write()` serializes all writes through one `threading.Lock`
  (SQLite allows one writer at a time); `open()` drops the lock for
  PostgreSQL, which handles concurrent writers itself. Reads DB config from
  environment variables (DB_TYPE, DB_HOST, etc.) or falls back to `config.yml`.
  Supports SQLite and PostgreSQL.
- **`src/tables.py`** — SQLAlchemy ORM models: `Connections` (including
  `is_tor`/`is_vpn`), `Credentials`, `Data`. Table names are auto-derived as
  the lowercased class name.
- **`src/tor_check.py`** — fetches the Tor Project's exit-node list at
  startup and refreshes it hourly; `is_tor_exit(ip)` checks against it.
- **`src/vpn_check.py`** — `is_vpn(ip)` looks up the IP's ASN in the local
  `GeoLite2/GeoLite2-ASN.mmdb` and checks it against a hard-coded set of
  hosting/VPN provider ASNs. No network call; without the file the check is
  off. Don't send attacker IPs to online lookup services. Both checkers
  return false when they can't tell.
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
  `container` (Docker image), `listen_port`, `listen_address`, `type`
  (`ssh`, `telnet`, or absent), `TLS` (plus optional `cert_file`/`key_file`),
  `request_save`/`response_save`, `save_destination`, `socket_timeout`, the
  `*_length`/`*_commands`/`*_delimiters` limits, `threads` (executor pool
  size), `shell` (telnet only), and `container_options` (a dict of kwargs
  passed to Docker's `containers.run`). A `serial:` key, if present, is
  auto-incremented and rewritten on startup and used as the TLS
  certificate's serial number.
- **`monitor_containers.sh`** — watches container counts while the honeypot
  runs; `TESTING_GUIDE.md` describes the long-running cleanup test.
- **`HPotter_Grafana_Dashboard.json`**, **`prometheus.yml`** — the Grafana
  dashboard and Prometheus scrape config for the metrics.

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
