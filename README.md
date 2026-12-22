<div align="center">

<img src="app/web/icon-192.png" width="96" alt="">

# PV Portal for RCT inverters

**Your own solar portal for RCT Power inverters: on your own network, no cloud.**

[![Tests](https://github.com/Inarisee/pv-portal-rct/actions/workflows/test.yml/badge.svg)](https://github.com/Inarisee/pv-portal-rct/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
[![Built with AI agents](https://img.shields.io/badge/built%20with-AI%20agents-8A2BE2)](#built-with-ai-agents-fork-it)

[Features](#features) · [How it works](#how-it-works) · [Installation](#installation-with-docker) · [Troubleshooting](#troubleshooting) · [Documentation](#documentation) · [Fork it](#built-with-ai-agents-fork-it)

</div>

---

Your inverter normally sends its data to the manufacturer's portal. **PV Portal** takes over that role: a small Docker container on your home server or NAS accepts the inverter's connection, polls it, stores every value in a local database and shows it in a fast dashboard in your browser.

Your data stays with you, even if the manufacturer's portal is down or shut down for good.

> [!WARNING]
> Unofficial hobby project, **not affiliated with RCT Power GmbH** and neither supported nor reviewed by them. **No warranty**, including for correct or error-free communication with the inverter. See the [disclaimer](#disclaimer).

### Quick start

```bash
git clone https://github.com/Inarisee/pv-portal-rct.git && cd pv-portal-rct && mkdir data
docker compose build
docker compose run --rm --no-deps rct-logger python -m rct_access add SERIALNUMBER   # approves the inverter, asks for a PIN (step 3)
docker compose up -d
# in the RCT Power app: portal server = IP of this machine, port 8899
```

Then open `http://<host>:8087/`. Each step is explained under [Installation with Docker](#installation-with-docker).

> [!CAUTION]
> PV Portal may **only be operated in trusted networks**. It is **not designed to be reachable from the internet**: do not forward ports 8087 or 8899 on your router. For access from outside, use a VPN into your network.

### Screenshots

<p align="center">
  <img src="docs/images/flow.jpg" width="260" alt="Live energy flow with self-sufficiency and self-consumption">
  <img src="docs/images/balance.jpg" width="260" alt="Daily balance chart with battery state of charge">
  <img src="docs/images/statistics.jpg" width="260" alt="Yearly statistics with previous-year comparison">
</p>
<p align="center"><sub>Energy flow · daily balance · statistics (screenshots in German; the dashboard is in English or German, following the browser language)</sub></p>

## Features

### Dashboard

| | |
|---|---|
| ⚡ **Energy flow** | Live view of PV, house consumption, grid and battery |
| 📈 **Balance** | Daily chart from one-minute values that keeps updating during the day |
| 📊 **Statistics** | Day, week, month, year and all years, with previous-year comparison and self-sufficiency; one click takes you from any bar down to the daily balance |
| 🔋 **Battery** | Battery ageing (state of health and cycles) and weekly usage: is the battery used well, too large or too small? |
| 🛠️ **System** | Inverter fault status, warning icon on a fault |
| 📥 **Export** | Yearly, monthly and daily values as CSV for Excel |
| 📱 **Installable** | Installable as an app on phone or PC, light and dark theme |
| 🌐 **Two languages** | English or German, following the browser language (`?lang=en` or `?lang=de` to choose) |

### Behind the scenes

- **No manufacturer portal at all:** the logger subscribes to the values on the inverter itself and keeps the connection alive; no internet access needed.
- **No gaps:** if a period is missing, the logger fetches it from the inverter's own memory (5-minute history up to 4 weeks back, full energy archive).
- **Gentle:** as few requests as possible, because the inverter drops data under load.
- **Multiple systems:** one container for several inverters; each user logs in with serial number and PIN and only sees their own system.
- **Secure by default:** only approved inverters are accepted, PINs are stored only as hashes, rate limiting against guessing, security log. The container runs with a read-only filesystem, no privilege escalation and no capabilities except the one it needs to write to `data/`.
- **Low maintenance:** daily database backup, automatic restart on new code or a hang, no extra packages (Python standard library only), no external libraries in the browser.

## Supported devices

| | |
|---|---|
| ✅ **Supported** | RCT Power inverters that connect to the manufacturer's portal (portal connection in the RCT Power app); in use with firmware 2.3.5689 |
| ❌ **Not supported** | Master/slave systems (several inverters coupled to one system) |

Works with your model, or doesn't? A short [compatibility report](https://github.com/Inarisee/pv-portal-rct/issues/new?template=compatibility.yml) helps others.


## How it works

```mermaid
flowchart LR
    WR["☀️ RCT inverter"] -- "TCP 8899<br/>RCT protocol" --> L["🐳 PV Portal<br/>(Docker)"]
    L <--> DB[("SQLite<br/>data/rct.sqlite")]
    L -- "HTTP 8087" --> B["💻 📱 Dashboard<br/>in the browser"]
```

Instead of the manufacturer's portal, you enter the address of your Docker host as the inverter's portal server. The inverter then opens the connection to the container by itself.

| Port | Purpose |
|---|---|
| `8899` | Inverter connection (RCT binary protocol) |
| `8087` | Dashboard, `http://<host>:8087/` |

## Installation with Docker

**You need:** a machine with Docker and Docker Compose that the inverter can reach on the network (e.g. a home server, NAS or Raspberry Pi), your inverter's serial number and the RCT Power app.

### 1. Get the code

```bash
git clone https://github.com/Inarisee/pv-portal-rct.git
cd pv-portal-rct
mkdir data
```

### 2. Build the image

```bash
docker compose build
```

### 3. Approve your inverter

The logger only accepts inverters listed in the approval list `data/allowed_serials.txt`. You do not edit this file by hand: the following command enters your inverter in it, with its serial number and an optional comment, and creates the file if it does not exist yet:

```bash
docker compose run --rm --no-deps rct-logger python -m rct_access add SERIALNUMBER "roof south"
```

It asks twice for the PIN you want to log in with (6–64 characters, no spaces and no `#`) without showing it, writes the entry with only the PIN's hash, never the PIN itself, and confirms with `SERIALNUMBER approved`. Run it once for each further inverter. More commands under [Managing inverters and PINs](#managing-inverters-and-pins).

### 4. Start

```bash
docker compose up -d
```

`http://<host>:8087/health` shows whether everything is running.

### 5. Point the inverter at the container

In the **RCT Power app** → settings → portal connection, enter the IP address of your Docker host and port `8899`, then save. After a short while the inverter connects to the logger.

> [!TIP]
> You can switch back to the manufacturer's portal at any time: server `rctgw.buildsys.cz`, port `8899`.

> [!IMPORTANT]
> If the inverter is on a different network, do not enter a dynamic DNS name: after the public IP changes, it no longer finds the server. [Cause and solution](docs/operations.md#inverter-outside-the-home-network-fixed-address-required)

### 6. Log in

Open `http://<host>:8087/` and log in with serial number and PIN (the dashboard calls it "Password"). The inverter must have connected at least once. The first values appear right away; the logger then gradually loads history and the energy archive from the inverter.

## Updates

In the project folder:

```bash
git pull && docker compose up -d --build
```

This one command covers every kind of update. A change to the code in `app/` needs no rebuild: the code is mounted into the container, which detects it within a few seconds and restarts itself. The build only does real work when `Dockerfile` or `docker-compose.yml` have changed; otherwise it comes from the cache and the container keeps running.

**Check:** `http://<host>:8087/health` returns `ok <version>`, where the version is a hash over the Python code. It changes within a minute when an update brings new Python code. If it stays the same, the logger rejected the new code (syntax or import error) and the old version keeps running. The reason is in `data/rct.log`.

Every few months, rebuild with a fresh base image for updates of Python, OpenSSL and SQLite:

```bash
docker compose build --pull && docker compose up -d
```

## Settings

All settings are environment variables, for example the time zone (`TZ`), how long detailed data is kept (`DETAIL_DAYS`, default 500 days) or the backup time (`BACKUP_HOUR`). The full list is in [docs/operations.md](docs/operations.md#settings).

Put your changes in a file `docker-compose.override.yml` next to `docker-compose.yml`. Docker Compose reads it automatically, and git ignores it, so `git pull` never conflicts with your settings:

```yaml
services:
  rct-logger:
    environment:
      TZ: Europe/London     # time zone of the inverter, default Europe/Berlin
      DETAIL_DAYS: "730"
```

Apply with `docker compose up -d`. Set `TZ` if you do not live in the Central European time zone: it must match the time zone of the inverter, otherwise days start at the wrong hour in the balance and statistics.

## Managing inverters and PINs

The approval list `data/allowed_serials.txt` decides which inverters may send data and which PIN logs in to each. The logger rereads it on every connection and login, no restart needed. If you have several logins, you can add and switch between them in the gear menu.

Manage it with `rct_access`, in the project folder. Each command starts with `docker compose run --rm --no-deps rct-logger python -m rct_access`, shortened to `rct_access` below:

| Task | How |
|---|---|
| Approve an inverter | `rct_access add SERIALNUMBER "comment"` |
| Forgotten PIN | `rct_access add SERIALNUMBER` again: sets a new PIN, keeps the comment, and also replaces a PIN set in the dashboard |
| Remove an inverter | `rct_access remove SERIALNUMBER`; its logins become invalid immediately |
| Show the list | `rct_access list` (serial numbers and comments, no hashes) |
| Change your own PIN | "Change password" in the dashboard (gear menu) |

Only the hash goes into the list, never the PIN itself. The list is a text file (format: [`config/allowed_serials.example.txt`](config/allowed_serials.example.txt)), so you can also edit it by hand, for example to approve an inverter without a login. If the command created it, it belongs to root, because the container runs as root. Treat serial numbers as confidential, they are the dashboard user name ([known limitations](docs/security.md#known-limitations)).

## Retention and backup

Detailed data (one-minute values, 5-minute history) is kept for 500 days; daily, weekly, monthly and yearly energy values and the inverter's energy archive are kept forever. Roughly 0.3 GB per inverter in 500 days.

The logger backs up the database daily from 2 a.m. to `data/backup/` and keeps 3 copies. Best let an external backup pick up that folder. [Details](docs/operations.md#backup)

<details>
<summary><b>Restore a backup</b></summary>

1. Stop the container: `docker compose stop`
2. Rename `data/rct.sqlite` (do not delete it), delete `data/rct.sqlite-wal` and `data/rct.sqlite-shm`, then put the backup you want in place as `data/rct.sqlite`.
3. Start the container: `docker compose start`. The logger refetches missing periods from the inverter's memory.

</details>

## Troubleshooting

| Where | What |
|---|---|
| `http://<host>:8087/health` | status and code version |
| `data/rct.log` | operation: start, connections, requests, backup, errors |
| `data/security.log` | logins and rejected connections ([entries](docs/security.md#security-log)) |
| `docker compose logs -f` | errors only |

If the inverter does not connect: is its serial number in the approval list (`rct_access list`, see [Managing inverters and PINs](#managing-inverters-and-pins))? Can the inverter reach port 8899 (firewall of the Docker host)? Rejected connections are listed in `data/security.log`.

## Documentation

| Document | Contents |
|---|---|
| [docs/operations.md](docs/operations.md) | architecture, modes, settings, logs, API |
| [docs/security.md](docs/security.md) | login, protections, security log, access from the internet |
| [docs/database.md](docs/database.md) | database tables and what they are for |
| [docs/polling.md](docs/polling.md) | how and how often the inverter is polled |

## Built with AI agents: fork it!

This project was developed with AI coding agents (Claude Code): design, code, documentation and reviews. The result is meant as a solid, well-documented base: small plain-Python modules, no dependencies, end-to-end tests, the reasoning behind decisions written down in the docs and in code comments.

> [!NOTE]
> This is a hobby project, maintained in spare time: **no support and no features on request**. Issues and small pull requests may be picked up when time allows, without guarantee. If you need a change, the best way is to **fork it** and adapt it yourself, by hand or with an agent such as [Claude Code](https://claude.com/claude-code). Make it yours! More in [CONTRIBUTING.md](CONTRIBUTING.md).

## Thanks

Others reverse-engineered and documented the RCT protocol first, above all [python-rctclient](https://github.com/svalouch/python-rctclient) and [rctmon](https://github.com/svalouch/rctmon). More projects and how they poll the inverter: [docs/polling.md](docs/polling.md#other-projects).

## Disclaimer

- **No warranty.** This software is provided "as is", without warranty of any kind (see [LICENSE](LICENSE)). Use at your own risk.
- **No guarantee of correct communication with the inverter.** The part of the protocol the portal uses was reconstructed by reverse engineering: by observing the network traffic between the inverter and the official portal, and from publicly available protocol descriptions such as [python-rctclient](https://python-rctclient.readthedocs.io/). Parts of it are not understood. Firmware updates may change the behaviour at any time, and values may be missing, delayed or wrong.
- **Read only.** The logger only reads values and never changes inverter settings. Still, no liability is accepted for damage to the inverter, the battery or other devices, for lost data, or for lost warranty claims against the manufacturer.
- **Trusted networks only.** The software is not designed or hardened for exposure to the internet or untrusted networks; doing so is at your own risk.
- **Not a replacement for the official tools** when it comes to safety, faults or warranty matters: use the RCT Power app and your installer for those.
- **Trademarks.** "RCT Power" and "RCT" are names or trademarks of their owners and are used here only to identify the supported devices. This project is not affiliated with, endorsed or reviewed by RCT Power GmbH.

## License

[MIT](LICENSE): free to use, modify and share, without warranty.
