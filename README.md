# HPotter
A simple to install and run Honey Pot.

[![CI / CD Pipeline](https://github.com/drsjb80/HPotter/actions/workflows/ci.yml/badge.svg)](https://github.com/drsjb80/HPotter/actions/workflows/ci.yml)

![Grafana screenshot.](https://github.com/drsjb80/HPotter/blob/main/Grafana.png)

## Running and developing

Clone the repo

    git clone https://github.com/drsjb80/HPotter
    cd HPotter
    python3 -m venv venv
    source venv/bin/activate

Make sure you're running Docker.

To install the necessary packages, do:

    pip install -r requirements.txt

Prometheus metrics are exposed on port `8000` (`prometheus_client` is in `requirements.txt`; without it, metrics are off). See `prometheus.yml` for the scrape configuration. After changing your Prometheus server's configuration, run `sudo systemctl restart prometheus` and check it with `sudo systemctl status prometheus`.

Recommended: allow python3 to run on privileged ports without sudo:

    sudo setcap 'cap_net_bind_service=+ep' $(readlink -f /usr/bin/python3)

If running a virtual environment:

    sudo setcap 'cap_net_bind_service=+ep' $(readlink -f venv/bin/python3)

To run the honeypot itself, do:

    sudo python3 -m src

or, and recommended, if you've done the setcap:

    python3 -m src

With the default `containers.yml`, this creates listeners for HTTPS (443),
HTTP (80), SSH (22), and telnet (23). Point your local browser to
http://127.0.0.1 and https://127.0.0.1. For HTTPS, you'll need to accept the
risk (minimal in this case) and find one of the Easter Eggs.

### Log growth on a Linux desktop

HPotter starts a new Docker container for every connection. For listeners
without a `type` (HTTP and HTTPS in the default `containers.yml`), each
container gets its own virtual network interface. On a Linux Mint desktop,
a message is logged every time a network interface is connected. That's
fine for the occasional Wi-Fi or Ethernet change, but with an interface per
connection, `~/.xsession-errors` grew until it filled the file system.

The messages contain `Unknown network device type`. To discard them, create
an rsyslog rule:

    sudo vi /etc/rsyslog.d/01-block-gjs.conf

containing this line (the trailing `~` means "discard"):

    :msg, contains, "Unknown network device type" ~

then restart rsyslog:

    sudo systemctl restart rsyslog

An alternative that should stop the messages at their source, though it
hasn't been tested with HPotter yet: tell NetworkManager to ignore Docker's
virtual interfaces (their names start with `veth`). Create
`/etc/NetworkManager/conf.d/99-docker-unmanaged.conf` containing:

    [keyfile]
    unmanaged-devices=interface-name:veth*

then restart NetworkManager:

    sudo systemctl restart NetworkManager

While HPotter is handling an HTTP connection, `nmcli device status` should
list its `veth` interface as `unmanaged`. This also applies to any other
software that uses `veth` interfaces, such as other container tools. If
another file in `/etc/NetworkManager/conf.d/` already sets
`unmanaged-devices`, combine the two lists with `;` in one file, since a
later setting replaces an earlier one.

Other desktops may log these interfaces too; if a log file grows quickly
while HPotter runs, look for a similar message.

### Database Configuration

By default, HPotter uses SQLite (`hpotter.db`). To use PostgreSQL or override database settings, set environment variables:

    export DB_TYPE=postgresql
    export DB_HOST=your-postgres-host.rds.amazonaws.com
    export DB_NAME=hpotter
    export DB_USER=hpotter
    export DB_PASSWORD=your_secure_password

Environment variables take precedence over `config.yml` values. This keeps credentials out of version control.

See `.env.example` for all available environment variables.

When/if you want to monitor who is probing you from the internet, you'll
need to set up port forwarding on your DSL/cable modem or router, from each
port in `containers.yml` to the machine running HPotter.

### GeoIP and VPN detection
HPotter can record where each connection comes from and whether it comes
from a known VPN or hosting provider. Both use free MaxMind GeoLite2
databases, looked up locally, so attacker IPs aren't sent to any online
service. `geoip2` is already in `requirements.txt`.

Sign up for a free MaxMind account at
https://dev.maxmind.com/geoip/geolite2-free-geolocation-data/ and download
these two databases in `.mmdb` format into the `GeoLite2/` folder:

* `GeoLite2/GeoLite2-City.mmdb`: city, country, latitude and longitude
* `GeoLite2/GeoLite2-ASN.mmdb`: the network (ASN) each IP belongs to, used
  to set `is_vpn`

Each feature is off if its file is missing; the log says so at startup.
The files aren't in git (`*.mmdb` is ignored). MaxMind updates them weekly,
so download them again now and then, or use MaxMind's `geoipupdate` tool with
`EditionIDs GeoLite2-City GeoLite2-ASN`.

### containers.yml
One YAML document per listener, separated by `---`. Each can have:

* `container`, the Docker image to run, e.g. `'httpd:latest'`. Required.
* `listen_port`, the port number. Required.
* `listen_address`, default: all interfaces.
* `type`, `ssh` or `telnet` for HPotter's own SSH or telnet front end, which
  accepts any login, records the credentials, and gives the attacker a shell
  in a network-isolated container. Leave it out to pass the connection
  straight through to the container's single exposed port (e.g. httpd).
* `shell`, for `ssh` and `telnet`: the shell to run in the container,
  default: `/bin/bash`.
* `TLS`, wrap connections in TLS, default: false. HPotter generates a
  self-signed certificate at startup unless you give `cert_file` and
  `key_file`.
* `serial`, if present, is incremented and written back to the file at each
  startup, and used as the generated certificate's serial number.
* `socket_timeout`, in seconds, default: 10. For `ssh` and `telnet`, how long
  a session may go without input; otherwise, the longest a session may last.
* `request_save`, save what the attacker sends, default: true.
* `response_save`, save what the container sends back, default: false.
* `save_destination`, also record the listening address and port, default: false.
* `threads`, how many connections this listener handles at once, default:
  Python's `ThreadPoolExecutor` default.
* `container_options`, a dict of options passed to `docker-py`'s [containers.run()](https://docker-py.readthedocs.io/en/stable/containers.html) method.
    * Example (gVisor sandboxing): `'container_options': {'runtime': 'runsc'}`
    * Example (multiple options): `'container_options': {'runtime': 'runsc', 'cap_drop': ['ALL']}`

These limits apply only to listeners without a `type`:

* `request_length`, how many bytes requests are allowed to be, default: 4096; 0 for no limit.
* `response_length`, how many bytes responses are allowed to be, default: 4096; 0 for no limit.
* `request_commands`, how many request commands (between delimiters), default: 10; 0 for no limit.
* `response_commands`, how many response commands (between delimiters), default: 10; 0 for no limit.
* `request_delimiters`, a list of delimiters between request commands, default: `['\n', '\r']`.
* `response_delimiters`, a list of delimiters between response commands, default: `['\n', '\r']`.

### config.yml
A `database:` block. The environment variables in [Database Configuration](#database-configuration) override these.

* `type`, `sqlite` or `postgresql`, default: `sqlite`
* `name`, default: `hpotter.db`
* `user`, default: `''`
* `password`, default: `''` (better set with `DB_PASSWORD`, to keep it out of git)
* `host`, default: `''`
* `port`, default: `''`
