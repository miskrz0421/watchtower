"""Tests for matplotlib report charts and PNG export."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import matplotlib.dates as mdates
import pytest
from matplotlib.figure import Figure

from watchtower import Change, ChangeEvent, ChangeKind, CheckCompleted, Item, StorageError
from watchtower.reports import changes_figure, failure_figure, price_figure, save_charts
from watchtower.storage import HistoryStore

_PNG_HEADER = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def history(tmp_path: Path) -> HistoryStore:
    """Create a HistoryStore in a temporary database file."""
    return HistoryStore(tmp_path / "history.db")


def _record_change(
    history: HistoryStore,
    watcher_name: str,
    timestamp: datetime,
    key: str,
    *,
    title: str | None = None,
    kind: ChangeKind = ChangeKind.NEW,
    price: float | None = None,
    old_price: float | None = None,
) -> None:
    """Save a single item change to history."""
    item = Item(key=key, title=title or f"Item {key}", price=price)
    before = (
        Item(key=key, title=title or f"Item {key}", price=old_price)
        if old_price is not None
        else None
    )
    change = Change(kind=kind, item=item, before=before)
    history.record_changes(
        ChangeEvent(
            watcher_name=watcher_name,
            timestamp=timestamp,
            changes=(change,),
            summary="1 change",
        )
    )


def _texts(fig: Figure) -> list[str]:
    """Return all text strings placed inside the first axes of a figure."""
    return [text.get_text() for text in fig.axes[0].texts]


def test_changes_figure_empty_history(history: HistoryStore) -> None:
    """An empty history produces a titled placeholder figure saying no data yet."""
    fig = changes_figure(history)

    assert isinstance(fig, Figure)
    ax = fig.axes[0]
    assert ax.get_title() == "Changes per week"
    assert "No data yet" in _texts(fig)


def test_changes_figure_draws_labeled_bars(history: HistoryStore) -> None:
    """A populated history draws changes per week with titles, labels, dates, and legend."""
    _record_change(history, "flats", datetime(2026, 11, 11, 12, 0, tzinfo=UTC), "a")
    _record_change(history, "flats", datetime(2026, 11, 12, 12, 0, tzinfo=UTC), "b")
    _record_change(history, "news", datetime(2026, 11, 18, 12, 0, tzinfo=UTC), "c")

    fig = changes_figure(history)
    ax = fig.axes[0]

    assert ax.get_title() == "Changes per week"
    assert ax.get_xlabel() == "Week starting"
    assert ax.get_ylabel() == "Changes"
    assert [tick.get_text() for tick in ax.get_xticklabels()] == ["2026-11-09", "2026-11-16"]
    legend = ax.get_legend()
    assert legend is not None
    assert [text.get_text() for text in legend.get_texts()] == ["flats", "news"]


def test_failure_figure_empty_history(history: HistoryStore) -> None:
    """An empty check history produces a placeholder figure saying no data yet."""
    fig = failure_figure(history)

    assert isinstance(fig, Figure)
    assert fig.axes[0].get_title() == "Check failure rate"
    assert "No data yet" in _texts(fig)


def test_failure_figure_draws_rates_and_counts(history: HistoryStore) -> None:
    """Checks for multiple watchers are plotted with failure percentages and counts."""
    base = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    history.record_check(
        CheckCompleted(watcher_name="flats", timestamp=base, duration_seconds=0.1, ok=True)
    )
    history.record_check(
        CheckCompleted(
            watcher_name="flats", timestamp=base, duration_seconds=0.2, ok=False, error="500"
        )
    )
    history.record_check(
        CheckCompleted(watcher_name="news", timestamp=base, duration_seconds=0.1, ok=True)
    )

    fig = failure_figure(history)
    ax = fig.axes[0]

    assert ax.get_title() == "Check failure rate"
    assert ax.get_xlabel() == "Watcher"
    assert ax.get_ylabel() == "Failure rate (%)"
    assert [tick.get_text() for tick in ax.get_xticklabels()] == ["flats", "news"]
    assert [patch.get_height() for patch in ax.patches] == pytest.approx([50.0, 0.0])
    assert _texts(fig) == ["1/2", "0/1"]


def test_price_figure_without_prices(history: HistoryStore) -> None:
    """A watcher with no price records gets a placeholder figure explaining why."""
    _record_change(history, "news", datetime(2026, 11, 15, 12, 0, tzinfo=UTC), "n1", price=None)
    _record_change(
        history,
        "flats",
        datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
        "f1",
        kind=ChangeKind.REMOVED,
        price=2500.0,
    )

    for watcher_name in ("news", "flats", "unknown"):
        fig = price_figure(history, watcher_name)
        assert fig.axes[0].get_title() == f"Price trend: {watcher_name}"
        assert any("no prices" in text.lower() for text in _texts(fig))


def test_price_figure_draws_lines_and_disambiguates_duplicate_titles(
    history: HistoryStore,
) -> None:
    """Every priced item of a watcher becomes a labeled line over time."""
    t1 = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 11, 12, 10, 0, tzinfo=UTC)
    _record_change(history, "flats", t1, "k1", title="Studio", price=3000.0)
    _record_change(
        history, "flats", t2, "k1", title="Studio", kind=ChangeKind.CHANGED, price=2800.0
    )
    _record_change(history, "flats", t1, "k2", title="Studio", price=2400.0)
    _record_change(history, "flats", t1, "k3", title="   ", price=1900.0)

    fig = price_figure(history, "flats")
    ax = fig.axes[0]

    assert ax.get_title() == "Price trend: flats"
    assert ax.get_xlabel() == "Time"
    assert ax.get_ylabel() == "Price"
    assert len(ax.lines) == 3
    legend = ax.get_legend()
    assert legend is not None
    assert [text.get_text() for text in legend.get_texts()] == [
        "Studio (k1)",
        "Studio (k2)",
        "k3",
    ]

    fig.savefig(io.BytesIO(), format="png")
    x_labels = [tick.get_text() for tick in ax.get_xticklabels() if tick.get_text()]
    assert len(x_labels) >= 2
    # matplotlib names the month in the current locale (Qt sets it from the system).
    assert f"{t2.strftime('%b')}-12" in x_labels
    assert any(":" in label for label in x_labels)


def test_price_figure_single_point_uses_two_day_window(history: HistoryStore) -> None:
    """A single price observation gets a bounded two-day x-axis window instead of years."""
    ts = datetime(2026, 11, 22, 22, 34, 10, tzinfo=UTC)
    _record_change(
        history,
        "flats",
        ts,
        "k1",
        title="Studio",
        kind=ChangeKind.CHANGED,
        price=2800.0,
        old_price=3000.0,
    )

    fig = price_figure(history, "flats")
    ax = fig.axes[0]
    fig.savefig(io.BytesIO(), format="png")

    x_min, x_max = ax.get_xlim()
    assert x_max - x_min == pytest.approx(2.0)
    expected_center = mdates.date2num(ts.astimezone().replace(tzinfo=None))
    assert (x_min + x_max) / 2 == pytest.approx(expected_center)
    x_labels = [tick.get_text() for tick in ax.get_xticklabels() if tick.get_text()]
    assert len(set(x_labels)) >= 2


def test_price_figure_seconds_apart_shows_distinct_ticks(history: HistoryStore) -> None:
    """Price points only seconds apart produce distinct readable tick labels."""
    base = datetime(2026, 11, 22, 22, 34, 0, tzinfo=UTC)
    _record_change(history, "flats", base, "k1", title="Studio", price=3000.0)
    _record_change(
        history,
        "flats",
        base + timedelta(seconds=15),
        "k1",
        title="Studio",
        kind=ChangeKind.CHANGED,
        price=2900.0,
        old_price=3000.0,
    )
    _record_change(
        history,
        "flats",
        base + timedelta(seconds=30),
        "k1",
        title="Studio",
        kind=ChangeKind.CHANGED,
        price=2800.0,
        old_price=2900.0,
    )

    fig = price_figure(history, "flats")
    ax = fig.axes[0]
    fig.savefig(io.BytesIO(), format="png")

    x_labels = [tick.get_text() for tick in ax.get_xticklabels() if tick.get_text()]
    assert len(set(x_labels)) >= 2
    assert ax.xaxis.get_offset_text().get_text() != ""


def test_save_charts_empty_history_creates_directory_and_pngs(
    history: HistoryStore, tmp_path: Path
) -> None:
    """Saving charts on an empty history creates the output folder and the two summary PNGs."""
    out_dir = tmp_path / "nested" / "charts"

    paths = save_charts(history, out_dir)

    assert [path.name for path in paths] == ["changes.png", "failure_rate.png"]
    for path in paths:
        assert path.parent == out_dir
        assert path.read_bytes().startswith(_PNG_HEADER)


def test_save_charts_saves_one_safe_price_png_per_priced_watcher(
    history: HistoryStore, tmp_path: Path
) -> None:
    """Price charts use filesystem-safe, collision-free names even for tricky watcher names."""
    ts = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    _record_change(history, "News (no prices)", ts, "n1", price=None)
    _record_change(history, "Flats: Krowodrza/1?", ts, "f1", price=2800.0)
    _record_change(history, "Flats: Krowodrza*1", ts, "f2", price=2900.0)
    _record_change(history, "CON", ts, "f3", price=2500.0)
    _record_change(history, "???", ts, "f4", price=2600.0)
    _record_change(history, "x" * 120, ts, "f5", price=2700.0)

    out_dir = tmp_path / "reports"
    paths = save_charts(history, out_dir)

    names = [path.name for path in paths]
    assert len(names) == 7
    assert len(set(names)) == 7
    assert names[:2] == ["changes.png", "failure_rate.png"]
    assert all(name.startswith("prices_") and name.endswith(".png") for name in names[2:])
    assert "prices_CON.png" in names
    assert "prices_watcher.png" in names
    for path in paths:
        assert path.read_bytes().startswith(_PNG_HEADER)


def test_save_charts_wraps_os_error_as_storage_error(history: HistoryStore, tmp_path: Path) -> None:
    """An unwritable output path raises StorageError instead of leaking an OSError."""
    file_path = tmp_path / "not_a_directory"
    file_path.write_text("occupied", encoding="utf-8")

    with pytest.raises(StorageError, match="Cannot write chart files"):
        save_charts(history, file_path)
