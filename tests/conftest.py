"""Shared pytest fixtures."""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fake_listings.server import make_server

from watchtower import EventBus, _registry, _retry
from watchtower.core import Scheduler
from watchtower.sources import PoliteTransport, _http
from watchtower.storage import HistoryStore

SAMPLE_LISTINGS: list[dict[str, object]] = [
    {"id": "1", "title": "Flat Stare Miasto", "price": 3500, "description": "Two rooms."},
    {"id": "2", "title": "Studio <Kazimierz> & co", "price": 2400, "description": ""},
]


@pytest.hookimpl(tryfirst=True)
def pytest_configure() -> None:
    """Run the Qt tests without a window, and stop with a hint when Qt cannot be loaded."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        import PySide6.QtGui  # noqa: F401
    except ImportError as err:
        msg = f"Qt cannot be loaded ({err}); run `just install`, and on Linux `just system-deps`"
        raise pytest.UsageError(msg) from err


@dataclass
class FakeListings:
    """A running fake listings server and the data file it reads."""

    base_url: str
    data_path: Path

    def write(self, listings: list[dict[str, object]]) -> None:
        """Replace the listings the server returns from the next request on."""
        self.data_path.write_text(json.dumps(listings), encoding="utf-8")


@pytest.fixture
def fake_listings(tmp_path: Path) -> Iterator[FakeListings]:
    """Run the fake listings server on a free local port, serving SAMPLE_LISTINGS."""
    listings = FakeListings(base_url="", data_path=tmp_path / "listings.json")
    listings.write(SAMPLE_LISTINGS)
    httpd = make_server("127.0.0.1", 0, listings.data_path)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    listings.base_url = f"http://127.0.0.1:{httpd.server_port}"
    yield listings
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def no_desktop_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate an install without the optional desktop-notifier package."""
    monkeypatch.setitem(sys.modules, "desktop_notifier.sync", None)


@pytest.fixture
def forget_plugins() -> Iterator[None]:
    """Unregister the plugins a test registers and forget the plugin modules it imports."""
    registries = {kind: dict(plugins) for kind, plugins in _registry._ALL_REGISTRIES.items()}
    yield
    for kind, plugins in _registry._ALL_REGISTRIES.items():
        plugins.clear()
        plugins.update(registries[kind])
    for name in [
        name for name in sys.modules if name.startswith(("watchtower_plugin_", "my_plugins"))
    ]:
        del sys.modules[name]


@pytest.fixture
def started_apps(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[Scheduler, HistoryStore | None]]:
    """Replace the app, which ends with code 3, and return what each start of it got."""
    started: list[tuple[Scheduler, HistoryStore | None]] = []

    def fake_run_gui(
        scheduler: Scheduler, event_bus: EventBus, history: HistoryStore | None
    ) -> int:
        """Remember what the app got instead of opening a window."""
        started.append((scheduler, history))
        return 3

    monkeypatch.setattr("watchtower.gui.run_gui", fake_run_gui)
    return started


@pytest.fixture(autouse=True)
def retry_delays(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Collect the retry waits of every test instead of really sleeping."""
    delays: list[float] = []
    monkeypatch.setattr(_retry, "_sleep", delays.append)
    yield delays


@pytest.fixture(autouse=True)
def polite_transport(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test a fresh shared transport that never waits."""
    inner = httpx.HTTPTransport()
    monkeypatch.setattr(_http, "_SHARED_TRANSPORT", PoliteTransport(inner, min_delay=0))
    yield
    inner.close()
