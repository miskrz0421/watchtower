# Developer commands for Watchtower. Run `just` to see them all.
# Install just with `uv tool install rust-just` (or from https://just.systems).

# List the available commands
default:
    @just --list --unsorted

# ---------------------------------------------------------------- setup

# Install the project and its development tools
[group('setup')]
install:
    @uv sync

# Install the system libraries Qt needs on Linux (apt, dnf or pacman); asks for sudo
[group('setup')]
[linux]
system-deps:
    #!/usr/bin/env sh
    set -eu
    # `sudo` only when not root: containers often run as root without it.
    sudo=$([ "$(id -u)" -eq 0 ] || echo sudo)
    if command -v apt-get >/dev/null; then
        $sudo apt-get update
        $sudo apt-get install -y libgl1 libegl1 libdbus-1-3 libfontconfig1 libglib2.0-0 \
            libxkbcommon0 libxkbcommon-x11-0 libx11-xcb1 libxcb-cursor0 libxcb-icccm4 \
            libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
            libxcb-xfixes0 libxcb-xkb1 libwayland-client0 libwayland-cursor0 libwayland-egl1
    elif command -v dnf >/dev/null; then
        $sudo dnf install -y mesa-libGL mesa-libEGL dbus-libs fontconfig glib2 \
            libxkbcommon libxkbcommon-x11 libX11-xcb xcb-util-cursor xcb-util-wm \
            xcb-util-image xcb-util-keysyms xcb-util-renderutil libwayland-client \
            libwayland-cursor libwayland-egl
    elif command -v pacman >/dev/null; then
        $sudo pacman -S --needed --noconfirm libglvnd dbus fontconfig glib2 libxkbcommon \
            libxkbcommon-x11 libx11 xcb-util-cursor xcb-util-wm xcb-util-image \
            xcb-util-keysyms xcb-util-renderutil wayland
    else
        echo "Unknown package manager: install the libraries listed in the README" >&2
        exit 1
    fi

# Remove generated files: tool caches, coverage data and Python bytecode
[group('setup')]
clean:
    @rm -rf .artifacts
    @find . -path ./.venv -prune -o -name __pycache__ -type d -exec rm -rf {} +

# ---------------------------------------------------------------- test

# Run the tests; extra arguments go to pytest, e.g. `just test tests/test_cli.py` or `just test -k cli`
[group('test')]
test *args:
    @uv run pytest {{ args }}

# Run the tests with coverage and write the HTML report to .artifacts/coverage/html
[group('test')]
coverage:
    @uv run pytest --cov=watchtower --cov-report=html

# ---------------------------------------------------------------- code quality

# Fix formatting and the lint problems ruff can fix by itself
[group('code quality')]
format:
    @uv run ruff format .
    @uv run ruff check --fix .

# Report lint problems
[group('code quality')]
lint:
    @uv run ruff check .

# Check types
[group('code quality')]
typecheck:
    @uv run mypy

# Run everything CI runs; do this before pushing
[group('code quality')]
check:
    @uv run ruff check .
    @uv run ruff format --check .
    @uv run mypy
    @uv run pytest --cov=watchtower

# ---------------------------------------------------------------- docs

# Build the code documentation PDF (architecture, decisions, API) and copy it to docs/watchtower.pdf
[group('docs')]
docs:
    @uv run --group docs sphinx-build --quiet --fail-on-warning --builder rinoh docs .artifacts/docs
    @cp .artifacts/docs/watchtower.pdf docs/watchtower.pdf

# ---------------------------------------------------------------- run

# Run the app, e.g. `just watchtower run examples/config.yaml`
[group('run')]
watchtower *args:
    @uv run watchtower {{ args }}

# Open the tray app, e.g. `just gui` or `just gui my-config.yaml`
[group('run')]
gui config="examples/config.yaml":
    @uv run watchtower gui {{ config }}

# Save history charts as PNG files, e.g. `just report` or `just report my-config.yaml --out charts`
[group('run')]
report config="examples/config.yaml" *args:
    @uv run watchtower report {{ config }} {{ args }}

# Serve the fake listings website for demos, e.g. `just serve --port 8001`
[group('run')]
serve *args:
    @uv run watchtower-fake-listings {{ args }}
