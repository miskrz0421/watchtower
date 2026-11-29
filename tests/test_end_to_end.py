"""End-to-end test of the demo: a config file, the fake listings website, the app's scheduler."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from textwrap import dedent
from typing import Any

import httpx
import pytest

from conftest import SAMPLE_LISTINGS, FakeListings
from watchtower import ChangeEvent, ChangeKind, Notifier, WatcherState, register_notifier
from watchtower.cli import main
from watchtower.core import CheckNow, Resume, Scheduler
from watchtower.sources import PoliteTransport, _http
from watchtower.storage import HistoryStore

pytestmark = pytest.mark.network

_WATCHER = "Cheap flats"


class _Network(httpx.BaseTransport):
    """The real connection to the fake website, which a test can cut off."""

    def __init__(self) -> None:
        """Initialize _Network with the connection up."""
        self.down = False
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send the request, or fail as a stopped server does while the connection is down.

        Args:
            request: Request to send.

        Returns:
            The server's response.

        Raises:
            httpx.ConnectError: If the connection is down.
        """
        if self.down:
            msg = "Connection refused"
            raise httpx.ConnectError(msg, request=request)
        return self._inner.handle_request(request)

    def close(self) -> None:
        """Close the real connection."""
        self._inner.close()


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Network]:
    """Send every HTTP source through a connection the test can cut off."""
    network = _Network()
    monkeypatch.setattr(_http, "_SHARED_TRANSPORT", PoliteTransport(network, min_delay=0))
    yield network
    network.close()


@pytest.fixture
def sent(forget_plugins: None) -> list[ChangeEvent]:
    """Register the `recording` notifier and return the events it is sent."""
    events: list[ChangeEvent] = []

    @register_notifier("recording")
    class _RecordingNotifier(Notifier):
        """Notifier keeping every event it is sent."""

        def send(self, event: ChangeEvent) -> None:
            """Keep the event."""
            events.append(event)

    return events


def _demo_config(folder: Path, base_url: str) -> Path:
    """Write the demo config: new flats under 3000 without agencies, sent to `recording`."""
    config = folder / "config.yaml"
    config.write_text(
        dedent(f"""
            database: watchtower.db
            watchers:
              - name: {_WATCHER}
                source:
                  type: webpage
                  url: "{base_url}/listings"
                  selector: ".offer"
                  title_selector: ".title"
                  price_selector: ".price"
                  key_attribute: "data-id"
                interval: 30s
                diff: {{ type: items }}
                filters:
                  - new_items
                  - price_below: 3000
                  - not: {{ text_contains: agency }}
                notify: [{{ type: recording }}]
            """),
        encoding="utf-8",
    )
    return config


def _start_app(
    config: Path, started_apps: list[tuple[Scheduler, HistoryStore | None]]
) -> Scheduler:
    """Start `watchtower gui` without a window and return its scheduler after the first check."""
    main(["gui", str(config)])
    scheduler, _ = started_apps[-1]
    scheduler.run_pending()
    return scheduler


def _check_now(scheduler: Scheduler) -> None:
    """Press Check now and let the engine run, as the Watchers tab does."""
    scheduler.submit(CheckNow(_WATCHER))
    scheduler.run_pending()


def _state(scheduler: Scheduler) -> WatcherState:
    """Return the state of the demo watcher."""
    [status] = scheduler.statuses()
    return status.state


def _flat(flat_id: str, title: str, price: int) -> dict[str, Any]:
    """Return a listing for the fake website."""
    return {"id": flat_id, "title": title, "price": price, "description": ""}


@pytest.fixture
def demo(
    tmp_path: Path,
    fake_listings: FakeListings,
    network: _Network,
    sent: list[ChangeEvent],
    started_apps: list[tuple[Scheduler, HistoryStore | None]],
) -> Scheduler:
    """Start the app on the demo config; its first check saves the baseline."""
    return _start_app(_demo_config(tmp_path, fake_listings.base_url), started_apps)


def test_first_check_only_saves_a_baseline(demo: Scheduler, sent: list[ChangeEvent]) -> None:
    """Test that the flats already on the website are not reported."""
    assert sent == []
    assert _state(demo) is WatcherState.ACTIVE


def test_new_cheap_flat_is_sent_and_recorded(
    demo: Scheduler, fake_listings: FakeListings, sent: list[ChangeEvent], tmp_path: Path
) -> None:
    """Test that a new cheap flat reaches the notifier and the history of the Changes tab."""
    fake_listings.write([*SAMPLE_LISTINGS, _flat("3", "Flat Krowodrza", 2000)])
    _check_now(demo)

    [event] = sent
    [change] = event.changes
    assert change.kind is ChangeKind.NEW
    assert change.item is not None
    assert change.item.key == "3"
    [record] = HistoryStore(tmp_path / "watchtower.db").changes(_WATCHER)
    assert (record.key, record.price) == ("3", 2000)


@pytest.mark.parametrize(
    ("title", "price"),
    [("Flat Bronowice", 5000), ("Flat Nowa Huta from an agency", 2000)],
    ids=["expensive", "agency"],
)
def test_flat_the_filters_reject_is_not_sent(
    demo: Scheduler, fake_listings: FakeListings, sent: list[ChangeEvent], title: str, price: int
) -> None:
    """Test that an expensive flat or one from an agency is not reported."""
    fake_listings.write([*SAMPLE_LISTINGS, _flat("3", title, price)])
    _check_now(demo)

    assert sent == []


def test_server_down_is_retried_before_the_watcher_backs_off(
    demo: Scheduler, network: _Network, retry_delays: list[float]
) -> None:
    """Test that a failing fetch is tried three times, and only then the watcher backs off."""
    network.down = True
    _check_now(demo)

    assert retry_delays == [0.25, 0.5]
    assert _state(demo) is WatcherState.BACKOFF


def test_server_down_disables_the_watcher_with_one_alert(
    demo: Scheduler, network: _Network, sent: list[ChangeEvent]
) -> None:
    """Test that the fifth failed check in a row disables the watcher and alerts the user."""
    network.down = True
    for _ in range(5):
        _check_now(demo)

    assert _state(demo) is WatcherState.DISABLED
    [alert] = sent
    assert alert.changes == ()
    assert "disabled" in alert.summary


def test_resume_after_the_server_is_back_makes_the_watcher_active(
    demo: Scheduler, network: _Network
) -> None:
    """Test that Resume brings a disabled watcher back once the website answers again."""
    network.down = True
    for _ in range(5):
        _check_now(demo)
    network.down = False

    demo.submit(Resume(_WATCHER))
    demo.run_pending()

    assert _state(demo) is WatcherState.ACTIVE


def test_restart_sends_only_what_changed_while_the_app_was_closed(
    demo: Scheduler,
    fake_listings: FakeListings,
    sent: list[ChangeEvent],
    started_apps: list[tuple[Scheduler, HistoryStore | None]],
    tmp_path: Path,
) -> None:
    """Test that a restarted app compares with the saved snapshot instead of a new baseline."""
    seen_flat = _flat("3", "Flat Krowodrza", 2000)
    fake_listings.write([*SAMPLE_LISTINGS, seen_flat])
    _check_now(demo)
    sent.clear()
    fake_listings.write([*SAMPLE_LISTINGS, seen_flat, _flat("4", "Flat Podgórze", 2500)])

    _start_app(tmp_path / "config.yaml", started_apps)

    [event] = sent
    assert [change.item.key for change in event.changes if change.item is not None] == ["4"]
