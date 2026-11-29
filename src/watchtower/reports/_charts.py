"""matplotlib charts of the report tables."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator

from watchtower._errors import StorageError
from watchtower._models import ChangeKind
from watchtower.reports._tables import changes_per_week, failure_rate, price_trend
from watchtower.storage._history import HistoryStore

_FIG_SIZE = (8.0, 4.5)
_DPI = 150
_MAX_STEM_LENGTH = 80
_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _new_figure() -> tuple[Figure, Axes]:
    """Create a standalone matplotlib figure and single axes without pyplot.

    Returns:
        A `(figure, axes)` pair configured with constrained layout.
    """
    fig = Figure(figsize=_FIG_SIZE, layout="constrained")
    ax = fig.add_subplot(1, 1, 1)
    return fig, ax


def _empty_figure(title: str, message: str = "No data yet") -> Figure:
    """Create a titled placeholder figure explaining that there is no data.

    Args:
        title: Chart title to display above the message.
        message: Text centered inside the empty plot area.

    Returns:
        The placeholder figure.
    """
    fig, ax = _new_figure()
    ax.set_title(title)
    ax.text(0.5, 0.5, message, ha="center", va="center", transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])
    return fig


class _PricedItem(NamedTuple):
    """Priced item key paired with a disambiguated chart legend label."""

    key: str
    label: str


def _priced_items(history: HistoryStore, watcher_name: str) -> list[_PricedItem]:
    """Collect item keys that have recorded prices for one watcher, with display labels.

    Args:
        history: History to read.
        watcher_name: Watcher whose changes are inspected.

    Returns:
        List of `_PricedItem` entries in first-seen order.
    """
    titles: dict[str, str] = {}
    for record in history.changes(watcher_name):
        if record.key is None or record.price is None or record.kind == ChangeKind.REMOVED:
            continue
        title = record.title.strip() if record.title is not None else ""
        titles[record.key] = title or record.key

    title_counts = Counter(titles.values())
    return [
        _PricedItem(
            key=key,
            label=f"{title} ({key})" if title_counts[title] > 1 else title,
        )
        for key, title in titles.items()
    ]


def _watchers_with_prices(history: HistoryStore) -> list[str]:
    """Find sorted names of watchers that have at least one recorded price.

    Args:
        history: History to read.

    Returns:
        Sorted watcher names with price observations.
    """
    watchers = {
        record.watcher_name
        for record in history.changes()
        if record.key is not None and record.price is not None and record.kind != ChangeKind.REMOVED
    }
    return sorted(watchers)


def _safe_filename_stem(name: str) -> str:
    """Turn a watcher name into a filesystem-safe stem on Linux and Windows.

    Args:
        name: Raw watcher name.

    Returns:
        Non-empty ASCII stem free of path separators and Windows device names.
    """
    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", name).strip("._-")[:_MAX_STEM_LENGTH].strip("._-")
    if not cleaned:
        return "watcher"
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        return f"watcher_{cleaned}"
    return cleaned


def _unique_price_filename(watcher_name: str, used_stems: set[str]) -> str:
    """Build a unique PNG filename for one watcher's price chart.

    Args:
        watcher_name: Watcher name to sanitize.
        used_stems: Stems already allocated in the current export; updated in place.

    Returns:
        Safe PNG filename ending in `.png`.
    """
    base = _safe_filename_stem(watcher_name)
    stem = base
    suffix = 2
    while stem in used_stems:
        stem = f"{base}_{suffix}"
        suffix += 1
    used_stems.add(stem)
    return f"prices_{stem}.png"


def changes_figure(history: HistoryStore) -> Figure:
    """Draw how many changes every watcher reported per week.

    Args:
        history: History to read.

    Returns:
        The chart; with an empty history it says that there is no data yet.

    Raises:
        StorageError: If the history cannot be read.
    """
    df = changes_per_week(history)
    if df.empty:
        return _empty_figure("Changes per week")

    fig, ax = _new_figure()
    watchers = [str(col) for col in df.columns]
    week_labels = [pd.Timestamp(ts).strftime("%Y-%m-%d") for ts in df.index]
    positions = list(range(len(week_labels)))
    bar_width = 0.8 / len(watchers)
    offset_start = -0.4 + bar_width / 2

    for idx, watcher in enumerate(watchers):
        x = [pos + offset_start + idx * bar_width for pos in positions]
        counts = [int(val) for val in df[watcher]]
        ax.bar(x, counts, width=bar_width, label=watcher)

    ax.set_title("Changes per week")
    ax.set_xlabel("Week starting")
    ax.set_ylabel("Changes")
    ax.set_xticks(positions)
    rotate = len(week_labels) > 3
    ax.set_xticklabels(
        week_labels,
        rotation=25 if rotate else 0,
        ha="right" if rotate else "center",
    )
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.legend()
    return fig


def failure_figure(history: HistoryStore) -> Figure:
    """Draw the share of failed checks of every watcher.

    Args:
        history: History to read.

    Returns:
        The chart; with an empty history it says that there is no data yet.

    Raises:
        StorageError: If the history cannot be read.
    """
    df = failure_rate(history)
    if df.empty:
        return _empty_figure("Check failure rate")

    fig, ax = _new_figure()
    watchers = [str(name) for name in df.index]
    rates_pct = [float(val) * 100.0 for val in df["failure_rate"]]
    positions = list(range(len(watchers)))
    bars = ax.bar(positions, rates_pct)

    for bar, checks, failed in zip(bars, df["checks"], df["failed"], strict=True):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 2.0,
            f"{int(failed)}/{int(checks)}",
            ha="center",
            va="bottom",
        )

    ax.set_title("Check failure rate")
    ax.set_xlabel("Watcher")
    ax.set_ylabel("Failure rate (%)")
    ax.set_ylim(0.0, 112.0)
    ax.set_xticks(positions)
    rotate = len(watchers) > 3
    ax.set_xticklabels(
        watchers,
        rotation=20 if rotate else 0,
        ha="right" if rotate else "center",
    )
    return fig


def _format_timestamp(epoch_seconds: float, _pos: int | None) -> str:
    """Format a local epoch timestamp for chart x-axis tick labels.

    Args:
        epoch_seconds: Seconds since the Unix epoch in local time.
        _pos: Tick position supplied by matplotlib; unused.

    Returns:
        Two-line date and time label.
    """
    utc_dt = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=epoch_seconds)
    return utc_dt.astimezone().strftime("%Y-%m-%d\n%H:%M")


def price_figure(history: HistoryStore, watcher_name: str) -> Figure:
    """Draw the price of every item of one watcher over time.

    Args:
        history: History to read.
        watcher_name: Watcher whose items are drawn.

    Returns:
        The chart; a watcher without prices gets one that says so.

    Raises:
        StorageError: If the history cannot be read.
    """
    items = _priced_items(history, watcher_name)
    if not items:
        return _empty_figure(f"Price trend: {watcher_name}", "No data yet (no prices)")

    fig, ax = _new_figure()
    for item in items:
        df = price_trend(history, watcher_name, item.key)
        times = [pd.Timestamp(ts).to_pydatetime().timestamp() for ts in df["timestamp"]]
        prices = [float(price) for price in df["price"]]
        ax.plot(times, prices, marker="o", label=item.label)

    ax.set_title(f"Price trend: {watcher_name}")
    ax.set_xlabel("Time")
    ax.set_ylabel("Price")
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.xaxis.set_major_formatter(FuncFormatter(_format_timestamp))
    ax.legend()
    return fig


def save_charts(history: HistoryStore, out_dir: Path) -> list[Path]:
    """Save every chart as a PNG file.

    Args:
        history: History to read.
        out_dir: Folder for the files; created if missing.

    Returns:
        The paths of the saved files.

    Raises:
        StorageError: If the history cannot be read or the PNG files cannot be written.
    """
    figures: list[tuple[str, Figure]] = [
        ("changes.png", changes_figure(history)),
        ("failure_rate.png", failure_figure(history)),
    ]
    used_stems: set[str] = set()
    for watcher_name in _watchers_with_prices(history):
        filename = _unique_price_filename(watcher_name, used_stems)
        figures.append((filename, price_figure(history, watcher_name)))

    saved: list[Path] = []
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for filename, fig in figures:
            path = out_dir / filename
            fig.savefig(path, dpi=_DPI)
            saved.append(path)
    except OSError as err:
        msg = f"Cannot write chart files to {out_dir}: {err}"
        raise StorageError(msg) from err
    return saved
