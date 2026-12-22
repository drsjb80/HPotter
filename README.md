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

Optional Prometheus metrics are supported if you also install `prometheus_client`. When available, metrics are exposed on port `8000`. See prometheus.yml for configuration. You'll need to so `sudo systemctl restart prometheus` and check via `sudo systemctl status  prometheus`.

Recommended: allow python3 to run on priviledged ports without sudo:

    sudo setcap 'cap_net_bind_service=+ep' $(readlink /usr/bin/python3)

To run the honeypot itself, do:

    sudo python3 -m src

or, and recommended, if you've done the setcap:

    python3 -m src

This should create listeners for HTTP, HTTPS, and telnet. Point your local
broser to http://127.0.0.1 and https://127.0.0.1 For HTTPS, you'll need to
accept the risk (minimal in this case) and find one of the Easter Eggs.

    .xsession-errors

    sudo vi /etc/rsyslog.d/01-block-gjs.conf
    :msg, contains, "Unknown network device type" ~
    sudo systemctl restart rsyslog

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
need to create port forwarding on your DSL/Cable modem etc. Here's a screen
shot of how the might look for you.

![Port Fowarding](/IMG_2928.PNG)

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
A list of one or more of the following.
* container, the name of the Docker container to run
* listen\_address, default: 0.0.0.0
* listen\_port, the port number.
* request\_length, how many bytes requests are allowed to be, default: 4096.
* response\_length, how many bytes responses are allowed to be, default: 4096.
* request\_commands, how many request commands (between delimiters), default: 10.
* response\_commands, how many response commands (between delimiters), default: 10.
* request\_delimiters, a list of delimiters between request commands, default: - \n\r.
* response\_delimiters, a list of delimiters between response commands, default: - \n\r.
* socket\_timeout, how many seconds of inactivity before closing socket. 
* threads, how many concurrent threads for this type of container, default: Python's default.
* container\_options, a dict of options passed to `docker-py`'s [containers.run()](https://docker-py.readthedocs.io/en/stable/containers.html) method.
    * Example (gVisor sandboxing): `'container_options': {'runtime': 'runsc'}`
    * Example (multiple options): `'container_options': {'runtime': 'runsc', 'cap_drop': ['ALL']}`
* arguments, takes a valid [ast.literal_eval](https://docs.python.org/3/library/ast.html#ast.literal_eval) input.
    * Example: 'arguments': '{"publish_all_ports":True, "detach":True, "volumes":["tmp:/tmp"]}'
### config.yml
* database, default: 'sqlite'
* database\_name, default: 'hpotter.db'
* database\_user, default: ''
* database\_password, default: ''
* database\_host, default: ''
* database\_port', default: ''

