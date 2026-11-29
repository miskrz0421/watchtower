"""Tests for pandas report tables."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from watchtower import (
    Change,
    ChangeEvent,
    ChangeKind,
    CheckCompleted,
    EventBus,
    Item,
    Snapshot,
    Watcher,
)
from watchtower.diffs import ItemDiff
from watchtower.filters import NewItems
from watchtower.reports import _tables, changes_per_week, failure_rate, price_trend
from watchtower.sources import FakeSource
from watchtower.storage import HistoryRecorder, HistoryStore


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
    kind: ChangeKind = ChangeKind.NEW,
    price: float | None = None,
    old_price: float | None = None,
) -> None:
    """Save a single item change to history."""
    item = Item(key=key, title=f"Item {key}", price=price)
    before = Item(key=key, title=f"Item {key}", price=old_price) if old_price is not None else None
    change = Change(kind=kind, item=item, before=before)
    history.record_changes(
        ChangeEvent(
            watcher_name=watcher_name,
            timestamp=timestamp,
            changes=(change,),
            summary="1 change",
        )
    )


def test_changes_per_week_empty_history(history: HistoryStore) -> None:
    """Test that an empty history yields an empty DataFrame with a week index."""
    df = changes_per_week(history)

    assert df.empty
    assert df.index.name == "week"
    assert list(df.columns) == []


def test_changes_per_week_counts_and_zero_fills(history: HistoryStore) -> None:
    """Test that changes are counted per local Monday week and zero-filled per watcher."""
    # Wednesday 2026-11-11 and Friday 2026-11-13 -> week starting 2026-11-09
    _record_change(history, "flats", datetime(2026, 11, 11, 12, 0, tzinfo=UTC), "a")
    _record_change(history, "flats", datetime(2026, 11, 13, 12, 0, tzinfo=UTC), "b")
    # Wednesday 2026-11-18 -> week starting 2026-11-16
    _record_change(history, "news", datetime(2026, 11, 18, 12, 0, tzinfo=UTC), "c")

    df = changes_per_week(history)

    expected_index = pd.DatetimeIndex(
        [pd.Timestamp("2026-11-09"), pd.Timestamp("2026-11-16")],
        dtype="datetime64[ns]",
        name="week",
    )
    pd.testing.assert_index_equal(df.index, expected_index)
    assert list(df.columns) == ["flats", "news"]
    assert df.loc[pd.Timestamp("2026-11-09"), "flats"] == 2
    assert df.loc[pd.Timestamp("2026-11-09"), "news"] == 0
    assert df.loc[pd.Timestamp("2026-11-16"), "flats"] == 0
    assert df.loc[pd.Timestamp("2026-11-16"), "news"] == 1


def test_changes_per_week_uses_local_timezone(
    history: HistoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that UTC timestamps crossing midnight locally fall into the local week."""
    # Sunday 2026-11-22 23:30 UTC is Monday 2026-11-23 01:30 at UTC+2.
    utc_sunday = datetime(2026, 11, 22, 23, 30, tzinfo=UTC)
    naive_sunday = datetime(2026, 11, 22, 23, 45)
    _record_change(history, "flats", utc_sunday, "a")
    _record_change(history, "flats", naive_sunday, "b")

    plus_two = timezone(timedelta(hours=2))
    monkeypatch.setattr(
        _tables,
        "_to_local",
        lambda ts: (ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)).astimezone(plus_two),
    )

    df = changes_per_week(history)

    assert list(df.index) == [pd.Timestamp("2026-11-23")]
    assert df.loc[pd.Timestamp("2026-11-23"), "flats"] == 2


def test_to_local_converts_utc_and_naive_timestamps() -> None:
    """Test that UTC and naive timestamps convert to the machine's local timezone."""
    utc_time = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    naive_time = datetime(2026, 11, 15, 12, 0)

    assert _tables._to_local(utc_time) == utc_time.astimezone()
    assert _tables._to_local(naive_time) == utc_time.astimezone()


def test_failure_rate_empty_history(history: HistoryStore) -> None:
    """Test that an empty check history returns an empty DataFrame with the right columns."""
    df = failure_rate(history)

    assert df.empty
    assert df.index.name == "watcher_name"
    assert list(df.columns) == ["checks", "failed", "failure_rate"]
    assert df["checks"].dtype == "int64"
    assert df["failed"].dtype == "int64"
    assert df["failure_rate"].dtype == "float64"


def test_failure_rate_computes_totals_and_shares(history: HistoryStore) -> None:
    """Test that checks, failures, and failure share are computed per watcher."""
    base = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    checks = [
        CheckCompleted(watcher_name="flats", timestamp=base, duration_seconds=0.1, ok=True),
        CheckCompleted(
            watcher_name="flats", timestamp=base, duration_seconds=0.2, ok=False, error="500"
        ),
        CheckCompleted(watcher_name="flats", timestamp=base, duration_seconds=0.1, ok=True),
        CheckCompleted(watcher_name="flats", timestamp=base, duration_seconds=0.1, ok=True),
        CheckCompleted(watcher_name="news", timestamp=base, duration_seconds=0.1, ok=True),
        CheckCompleted(
            watcher_name="down", timestamp=base, duration_seconds=0.3, ok=False, error="timeout"
        ),
    ]
    for check in checks:
        history.record_check(check)

    df = failure_rate(history)

    assert list(df.index) == ["down", "flats", "news"]
    assert list(df.columns) == ["checks", "failed", "failure_rate"]
    assert df.loc["down", "checks"] == 1
    assert df.loc["down", "failed"] == 1
    assert df.loc["down", "failure_rate"] == pytest.approx(1.0)
    assert df.loc["flats", "checks"] == 4
    assert df.loc["flats", "failed"] == 1
    assert df.loc["flats", "failure_rate"] == pytest.approx(0.25)
    assert df.loc["news", "checks"] == 1
    assert df.loc["news", "failed"] == 0
    assert df.loc["news", "failure_rate"] == pytest.approx(0.0)


def test_price_trend_empty_and_missing_item(history: HistoryStore) -> None:
    """Test that price_trend returns an empty typed table when no prices match."""
    _record_change(history, "flats", datetime(2026, 11, 15, 12, 0, tzinfo=UTC), "k1", price=None)

    empty_all = price_trend(history, "flats", "missing")
    no_price = price_trend(history, "flats", "k1")

    for df in (empty_all, no_price):
        assert df.empty
        assert list(df.columns) == ["timestamp", "price"]
        assert df["timestamp"].dtype == "datetime64[ns]"
        assert df["price"].dtype == "float64"


def test_price_trend_follows_new_and_changed_oldest_first(history: HistoryStore) -> None:
    """Test that price_trend keeps NEW and CHANGED prices oldest-first and skips REMOVED."""
    t1 = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 11, 12, 10, 0, tzinfo=UTC)
    t3 = datetime(2026, 11, 14, 10, 0, tzinfo=UTC)
    t4 = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
    t5 = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)

    # Record t2 before t1 to verify sorting, plus REMOVED, zero price, and another item/watcher.
    _record_change(
        history, "flats", t2, "k1", kind=ChangeKind.CHANGED, price=2800.0, old_price=3000.0
    )
    _record_change(history, "flats", t1, "k1", kind=ChangeKind.NEW, price=3000.0)
    _record_change(history, "flats", t3, "k1", kind=ChangeKind.REMOVED, price=2800.0)
    _record_change(
        history, "flats", t4, "k1", kind=ChangeKind.CHANGED, price=2600.0, old_price=2800.0
    )
    _record_change(history, "flats", t5, "k1", kind=ChangeKind.CHANGED, price=0.0, old_price=2600.0)
    _record_change(history, "flats", t1, "other-key", kind=ChangeKind.NEW, price=9999.0)
    _record_change(history, "other-watcher", t1, "k1", kind=ChangeKind.NEW, price=1111.0)

    df = price_trend(history, "flats", "k1")

    expected_times = [pd.Timestamp(t.astimezone().replace(tzinfo=None)) for t in (t1, t2, t4, t5)]
    assert list(df.columns) == ["timestamp", "price"]
    assert list(df["timestamp"]) == expected_times
    assert list(df["price"]) == [3000.0, 2800.0, 2600.0, 0.0]


def test_price_trend_reflects_filtered_changes_only(tmp_path: Path) -> None:
    """Test that a watcher using NewItems records only the initial price, not later changes."""
    snapshots_db = tmp_path / "watchtower.db"
    history = HistoryStore(snapshots_db)
    bus = EventBus()
    HistoryRecorder(history).attach(bus)

    s1 = Snapshot(items=(), raw_text="", taken_at=datetime(2026, 11, 10, 10, 0, tzinfo=UTC))
    s2 = Snapshot(
        items=(Item(key="flat-1", title="Flat", price=3000.0),),
        raw_text="",
        taken_at=datetime(2026, 11, 11, 10, 0, tzinfo=UTC),
    )
    s3 = Snapshot(
        items=(Item(key="flat-1", title="Flat", price=2700.0),),
        raw_text="",
        taken_at=datetime(2026, 11, 12, 10, 0, tzinfo=UTC),
    )

    new_only = Watcher(
        name="new-only",
        source=FakeSource([s1, s2, s3]),
        differ=ItemDiff(),
        filters=[NewItems()],
        event_bus=bus,
    )
    all_changes = Watcher(
        name="all-changes",
        source=FakeSource([s1, s2, s3]),
        differ=ItemDiff(),
        event_bus=bus,
    )
    for _ in range(3):
        new_only.check_once()
        all_changes.check_once()

    assert list(price_trend(history, "new-only", "flat-1")["price"]) == [3000.0]
    assert list(price_trend(history, "all-changes", "flat-1")["price"]) == [3000.0, 2700.0]
