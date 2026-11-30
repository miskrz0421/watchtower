# Watchtower

**A plugin-based monitoring framework in Python.** Watchtower checks web pages, RSS feeds, JSON
APIs and files on a schedule, finds what changed since the last check, keeps only the changes you
care about and tells you about them: in the terminal, as a desktop notification or on Discord.

> *"Tell me when a new flat under 3000 zł appears in Krowodrza, unless it is from an agency."*
> *"Notify me about new AGH announcements mentioning scholarships."*

What you watch is described in a YAML file. Watchtower runs it as a **desktop tray app** (PySide6)
with a window for the watchers, the history of changes, charts and the log, or **headless** from
the command line. Every source, filter and notifier is a plugin, so a new service is one small
Python class.

## Features

- **Sources:** web pages (CSS selectors), RSS and Atom feeds, JSON APIs, local files.
- **Changes:** new, removed and changed items (e.g. a price change), or a line diff of a text.
- **Filters:** new items only, price below or above a limit, text contains, regular expression,
  combined with `all`, `any` and `not`.
- **Notifications:** console, desktop notifications, Discord webhooks; each with an optional rate
  limit and quiet hours.
- **Reliable checks:** HTTP retries, back-off after failures, and after five failures in a row the
  watcher is disabled and you are told. The last state is kept in SQLite, so a restart does not
  report old changes again.
- **History and reports:** every change and check is stored; charts of changes per week, failure
  rate per watcher and price history.
- **Your own plugins:** a `.py` file listed in the config adds a new source, filter or notifier.

## Installation

You need **Python 3.12 or newer**, [uv](https://docs.astral.sh/uv/getting-started/installation/)
and [just](https://just.systems) (`uv tool install rust-just`). It runs on Windows, macOS and
Linux; on Linux the desktop app needs glibc 2.34 or newer (Debian 12, Ubuntu 22.04, Fedora 35 or
later), because older systems and Alpine get no PySide6 package. Then:

```bash
git clone https://github.com/miskrz0421/watchtower.git
cd watchtower
just system-deps   # Linux only: the system libraries of Qt (asks for sudo)
just install       # the app with all extras, plus the development tools
```

`just install` runs `uv sync`. To install only the app, use `uv sync --no-dev --all-extras`, or
pick extras: `gui` (the tray app), `reports` (charts) and `desktop` (desktop notifications), e.g.
`uv sync --no-dev --extra gui`. Without extras the headless commands still work.

### System libraries on Linux

The PySide6 package contains Qt, but Qt loads a few libraries of the operating system: OpenGL,
EGL, xkbcommon, D-Bus and fontconfig, plus the X11 (xcb) or Wayland libraries to show a window.
Desktop installs usually have them; WSL, containers and minimal installs usually do not, and then
the GUI and its tests fail with errors such as `libGL.so.1: cannot open shared object file`.

`just system-deps` installs them with `apt`, `dnf` or `pacman`. On Debian and Ubuntu (also in WSL
and dev containers) that is:

```bash
sudo apt-get install -y libgl1 libegl1 libdbus-1-3 libfontconfig1 libglib2.0-0 \
    libxkbcommon0 libxkbcommon-x11-0 libx11-xcb1 libxcb-cursor0 libxcb-icccm4 \
    libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
    libxcb-xfixes0 libxcb-xkb1 libwayland-client0 libwayland-cursor0 libwayland-egl1
```

The Fedora and Arch package names are in the `system-deps` recipe of the [`justfile`](justfile).
Windows and macOS need nothing extra.

### Dev container

The repository has a [dev container](.devcontainer/devcontainer.json). Opened with *Dev
Containers: Reopen in Container* in VS Code (or in GitHub Codespaces), it installs uv, just, the
system libraries and the project by itself; `just check` then works straight away. A container
has no screen of its own, so use `watchtower run` there, or the GUI on the host.

## Usage

### A first run with the demo website

The repository comes with a fake listings website and a config with two watchers on it,
[`examples/config.yaml`](examples/config.yaml). The first one reports new flats under 3000 zł
without "agency" in the text.

```bash
just serve                                  # terminal 1: the fake listings website
just watchtower run examples/config.yaml    # terminal 2: check every 30 s, Ctrl+C stops
```

Add a cheap flat to [`examples/fake_listings/listings.json`](examples/fake_listings/listings.json)
and it is reported on the next check; an expensive one, or one from an agency, is not. The same
watchers in the tray app:

```bash
just gui        # = uv run watchtower gui examples/config.yaml
```

### Commands

```bash
uv run watchtower check config.yaml      # check every watcher once and print what changed
uv run watchtower run config.yaml        # keep checking until Ctrl+C, without a window
uv run watchtower gui config.yaml        # the same in the tray app
uv run watchtower report config.yaml     # save charts of the history as PNG files
uv run watchtower plugins [config.yaml]  # list the available plugins
```

The first check of a watcher only remembers what it sees; changes are reported from the second
check on. A wrong config, an unusable database or a missing extra ends in one `Error: ...` line
and exit code 1.

### The desktop app

The tray icon shows the worst state of all watchers: green when all are fine, orange when one is
backing off after failures, red when one is disabled, grey when all are paused. Its menu opens the
window, pauses or resumes everything, reloads the config and quits. The window has four tabs:

- **Watchers:** the state, interval and last check of each watcher, with Pause, Resume, Check now
  and Reload config.
- **Changes:** every reported change, newest first, with its details.
- **Reports:** the charts of `watchtower report`, refreshed on demand.
- **Log:** Watchtower's own log.

Closing the window keeps the app running in the tray; Quit in the tray menu ends it.

### Reports

`watchtower report config.yaml --out charts` writes `changes.png` (reported changes per week),
`failure_rate.png` (share of failed checks per watcher) and a `prices_<watcher>.png` for every
watcher that recorded item prices. It needs the `reports` extra and a `database` in the config.
Only reported changes are stored, so a watcher filtered with `new_items` records only the first
price of each item; leave that filter out to follow a price over time.

## Configuration

```yaml
database: watchtower.db          # SQLite file for state and history, relative to this file
plugins: []                      # your own plugin files or modules (see below)

watchers:
  - name: Cheap flats in Krowodrza
    source:                      # what to watch
      type: webpage
      url: "https://example.com/flats"
      selector: ".offer"
      title_selector: ".title"
      price_selector: ".price"
    interval: 15m                # 30s, 15m, 2h, 1d; 15m if left out
    diff: { type: items }        # how to compare two checks
    filters:                     # a change must pass all of them
      - new_items
      - { price_below: 3000 }
      - { not: { text_contains: agency } }
    notify:                      # who is told
      - { type: console }
      - { type: desktop, quiet_hours: [23, 7] }
      - { type: discord, webhook_url: "${DISCORD_WEBHOOK_URL}", rate_limit: 10 }
```

| Kind | Name | Arguments |
|---|---|---|
| source | `webpage` | `url`, `selector`; optional `title_selector`, `price_selector`, `key_attribute`, `timeout` |
| source | `rss` | `url`; optional `timeout` |
| source | `json_api` | `url`; optional `items_path`, `key_field`, `title_field`, `url_field`, `price_field`, `text_field`, `timeout` |
| source | `file` | `path`; optional `encoding` |
| diff | `items` | none: new, removed and changed items |
| diff | `text` | optional `context_lines`: a line diff |
| filter | `new_items` | none |
| filter | `price_below`, `price_above` | a number |
| filter | `text_contains`, `matches` | a phrase, a regular expression |
| filter | `kind_is` | `new`, `removed`, `changed` or `text` |
| filter | `all`, `any`, `not` | a list of filters (`all`, `any`) or one filter (`not`) |
| notifier | `console` | none |
| notifier | `desktop` | none; needs the `desktop` extra |
| notifier | `discord` | `webhook_url`; optional `timeout` |

- **Secrets:** `${NAME}` anywhere in the file is replaced by the environment variable `NAME`, so a
  webhook URL stays out of the file; a missing variable is an error. Inside `{ ... }` the
  placeholder must be quoted, as above.
- **Notifier options:** `rate_limit: 10` sends at most 10 events an hour, `quiet_hours: [23, 7]`
  sends nothing from 23:00 to 7:00. Dropped events are only logged; the history keeps them. Alerts
  about a disabled watcher are dropped too, unless the entry has `send_alerts: true`.
- **Reload:** Reload config (tray menu or Watchers tab) applies an edited file without a restart.
  If the new file is invalid, the old watchers keep running.

## Your own plugins

A plugin is a class registered with a `@register_*` decorator. List its file under `plugins` and
the config can use it like a built-in one:

```python
# shout.py, next to the config file
from watchtower import ChangeEvent, Notifier, register_notifier


@register_notifier("shout")
class ShoutNotifier(Notifier):
    """Print the summary of every event in capitals."""

    def send(self, event: ChangeEvent) -> None:
        """Print the event's summary in capitals."""
        print(event.summary.upper())
```

```yaml
plugins:
  - shout.py              # a file, relative to the config file
  - my_package.plugins    # or the name of an installed module
watchers:
  - name: Notes
    source: { type: file, path: notes.txt }
    diff: { type: text }
    notify:
      - { type: shout }
```

Sources, differs and filters work the same way (`register_source`, `register_differ`,
`register_filter`). A plugin file runs as Python when the config is loaded, so list only files you
trust. After editing a plugin that is already loaded, restart the app.
[`examples/plugin_demo/`](examples/plugin_demo/README.md) is a complete example: new pull requests
of a GitHub repository, sent to the desktop and to a text file by a plugin notifier.

## Troubleshooting

| Problem | Fix |
|---|---|
| `libGL.so.1` (or another `.so`): `cannot open shared object file` | Install the system libraries: `just system-deps` (see [above](#system-libraries-on-linux)). |
| `The gui command needs a display` | No X11 or Wayland session, e.g. in a container or over SSH. Use `watchtower run`, or start the GUI on a desktop (on Windows, WSL 2 shows Linux windows through WSLg). |
| `pyside6 ... doesn't have a source distribution or wheel for the current platform` | The Linux is older than glibc 2.34 (e.g. Debian 11, Ubuntu 20.04) or uses musl (Alpine). Use a newer system or the dev container; without the GUI, `uv sync --no-dev --extra reports --extra desktop` still works. |
| `The gui command requires PySide6` | Install the extra: `uv sync --extra gui` (included in `just install`). |
| No tray icon | The desktop has no system tray (e.g. GNOME without the AppIndicator extension). The window still works, and closing it quits the app. |
| No desktop notifications | Install the `desktop` extra; on Linux a notification service must be running (any desktop has one, a container does not). |

## Project structure

```
.
├── src/watchtower/       the package: core, sources, diffs, filters, notifiers, storage,
│                         config, reports, gui
├── tests/                pytest tests, one folder per package, plus an end-to-end test
├── examples/             example config, fake listings website, plugin demo
├── docs/                 architecture, design decisions, the documentation PDF and its sources
├── .devcontainer/        dev container for VS Code and Codespaces
├── .github/              CI workflow and PR template
├── pyproject.toml        metadata, dependencies, entry points, tool settings
├── justfile              developer commands
└── uv.lock               exact dependency versions
```

## Documentation

- [docs/architecture.md](docs/architecture.md): how the code is built: layers, one check step by
  step, threads, errors, design patterns.
- [docs/decisions.md](docs/decisions.md): every design decision and the reasons behind it.
- [docs/watchtower.pdf](docs/watchtower.pdf): both of them, plus an API reference generated from
  the docstrings, in one PDF; `just docs` rebuilds it.

## Development

Every developer command is a recipe in the [`justfile`](justfile); `just` alone lists them:

```bash
just test          # the tests; `just test tests/test_cli.py` runs one file
just coverage      # the tests with an HTML coverage report in .artifacts/coverage/html
just format        # fix formatting and the lint problems ruff can fix
just lint          # ruff
just typecheck     # mypy (strict)
just check         # everything CI runs; fails below 99% coverage
just docs          # rebuild docs/watchtower.pdf
just serve         # the fake listings website
just clean         # remove caches, coverage data and bytecode
```

CI runs `just check` on Ubuntu and Windows for every pull request. Tool caches and generated files
go to `.artifacts/`, so the project root holds only the project's own files.

## Authors

Bartłomiej Jucha, Artur Sojka and Michał Krzempek. MIT license.
