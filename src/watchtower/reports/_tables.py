"""pandas tables computed from the history."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import pandas as pd

from watchtower._models import ChangeKind
from watchtower.storage._history import HistoryStore


class PricedRecord(NamedTuple):
    """A reported change guaranteed to carry a non-null item key and price."""

    watcher_name: str
    timestamp: datetime
    key: str
    title: str | None
    price: float


def priced_records(
    history: HistoryStore, watcher_name: str | None = None
) -> Iterator[PricedRecord]:
    """Yield reported changes that carry a usable item key and price.

    Args:
        history: History to read.
        watcher_name: Only this watcher's changes; None means all watchers.

    Yields:
        `PricedRecord` entries for `NEW` and `CHANGED` changes with a key and price.

    Raises:
        StorageError: If the history cannot be read.
    """
    for record in history.changes(watcher_name):
        if record.key is None or record.price is None or record.kind == ChangeKind.REMOVED:
            continue
        yield PricedRecord(
            watcher_name=record.watcher_name,
            timestamp=record.timestamp,
            key=record.key,
            title=record.title,
            price=float(record.price),
        )


def local_timestamp(timestamp: datetime) -> pd.Timestamp:
    """Convert a stored timestamp to a timezone-naive local pandas Timestamp.

    Args:
        timestamp: Timestamp read from history; naive values are treated as UTC.

    Returns:
        Naive pandas Timestamp in the local timezone.
    """
    return pd.Timestamp(_to_local(timestamp).replace(tzinfo=None))


def _to_local(timestamp: datetime) -> datetime:
    """Convert a stored timestamp to the local timezone.

    Args:
        timestamp: Timestamp read from history; naive values are treated as UTC.

    Returns:
        Timezone-aware datetime in the local timezone.
    """
    aware = timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC)
    return aware.astimezone()


def _week_start(timestamp: datetime) -> pd.Timestamp:
    """Return the Monday starting the local week of a timestamp.

    Args:
        timestamp: Timestamp read from history.

    Returns:
        Midnight timestamp of the local Monday for that week.
    """
    local_date = _to_local(timestamp).date()
    monday = local_date - timedelta(days=local_date.weekday())
    return pd.Timestamp(monday)


def changes_per_week(history: HistoryStore) -> pd.DataFrame:
    """Count the reported changes of every watcher per week.

    Args:
        history: History to read.

    Returns:
        One row per local week (Monday date index) and one column per watcher.

    Raises:
        StorageError: If the history cannot be read.
    """
    counts: dict[pd.Timestamp, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    watchers: set[str] = set()
    for record in history.changes():
        week = _week_start(record.timestamp)
        counts[week][record.watcher_name] += 1
        watchers.add(record.watcher_name)

    weeks = sorted(counts)
    columns = sorted(watchers)
    data = {watcher: [counts[week].get(watcher, 0) for week in weeks] for watcher in columns}
    index = pd.DatetimeIndex(weeks, dtype="datetime64[ns]", name="week")
    return pd.DataFrame(data, index=index, dtype="int64")


def failure_rate(history: HistoryStore) -> pd.DataFrame:
    """Compute how many checks of every watcher failed.

    Args:
        history: History to read.

    Returns:
        One row per watcher (indexed by `watcher_name`) with columns `checks`,
        `failed`, and `failure_rate` (the fraction in `[0.0, 1.0]`).

    Raises:
        StorageError: If the history cannot be read.
    """
    totals: dict[str, int] = defaultdict(int)
    failures: dict[str, int] = defaultdict(int)
    for record in history.checks():
        totals[record.watcher_name] += 1
        if not record.ok:
            failures[record.watcher_name] += 1

    watchers = sorted(totals)
    index = pd.Index(watchers, dtype="object", name="watcher_name")
    return pd.DataFrame(
        {
            "checks": pd.Series([totals[name] for name in watchers], index=index, dtype="int64"),
            "failed": pd.Series([failures[name] for name in watchers], index=index, dtype="int64"),
            "failure_rate": pd.Series(
                [failures[name] / totals[name] for name in watchers],
                index=index,
                dtype="float64",
            ),
        },
        index=index,
    )


def price_trend(history: HistoryStore, watcher_name: str, key: str) -> pd.DataFrame:
    """Follow the price of one item over time.

    Reads only reported changes (`NEW` and `CHANGED`) that carry a price; a
    watcher filtered to `new_items` will only ever record the first price.

    Args:
        history: History to read.
        watcher_name: Watcher that reported the item.
        key: Key of the item.

    Returns:
        One row per reported price with columns `timestamp` (local time) and
        `price`, oldest first.

    Raises:
        StorageError: If the history cannot be read.
    """
    points: list[tuple[pd.Timestamp, int, float]] = []
    for idx, record in enumerate(priced_records(history, watcher_name)):
        if record.key != key:
            continue
        points.append((local_timestamp(record.timestamp), idx, record.price))

    points.sort(key=lambda point: (point[0], point[1]))
    timestamps = [point[0] for point in points]
    prices = [point[2] for point in points]
    return pd.DataFrame(
        {
            "timestamp": pd.Series(timestamps, dtype="datetime64[ns]"),
            "price": pd.Series(prices, dtype="float64"),
        }
    )
