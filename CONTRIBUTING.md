# Contributing

## Fork it, make it yours

PV Portal is a hobby project, shared as it is in the hope that it is useful. It is maintained in spare time, so please don't expect support or new features on request. Issues and small pull requests are read and may be picked up when time allows, but there is no guarantee.

The best way to get the changes you need: **fork it** and develop it further yourself, for example with an AI coding agent such as [Claude Code](https://claude.com/claude-code). That is how this project was built in the first place, and it is designed for exactly that:

- small plain-Python modules, no dependencies, no build step
- end-to-end tests that run without a real inverter
- the reasoning behind decisions written down in [docs/](docs/) and in code comments

## Before you change things

- **Read only:** the logger never writes to the inverter. Keep it that way unless you know exactly what you are doing.
- **Gentle polling:** the inverter drops data under load; read [docs/polling.md](docs/polling.md) before changing what is polled and how often.
- **Tests:** run `python tests/e2e_test.py`, and `python tests/web_test.py` for dashboard changes (needs Edge or Chrome/Chromium). GitHub Actions runs both, plus a Docker build and start, on every push and pull request.
- **Line endings LF**, UTF-8.

## Issues and pull requests

- **Compatibility:** a short note on which inverter model and firmware PV Portal works with (or doesn't) helps others; there is an issue template for it.
- **Bugs and ideas:** you may open an issue, but answers can take a while or not come at all.
- **Pull requests:** small, focused changes with a clear *why* have the best chance; please follow the points above and run the tests.

> [!IMPORTANT]
> Remove serial numbers, PINs, PIN hashes and IP addresses from anything you post. The serial number is the dashboard user name.
