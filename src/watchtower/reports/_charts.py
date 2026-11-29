"""matplotlib charts of the report tables."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import matplotlib.dates as mdates
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from watchtower._errors import StorageError
from watchtower.reports._tables import (
    changes_per_week,
    failure_rate,
    local_timestamp,
    priced_records,
)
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


class _PriceSeries(NamedTuple):
    """Disambiguated item legend label paired with its oldest-first price points."""

    label: str
    timestamps: list[pd.Timestamp]
    prices: list[float]


def _collect_price_series(history: HistoryStore, watcher_name: str) -> list[_PriceSeries]:
    """Collect disambiguated items and oldest-first price points in one pass.

    Args:
        history: History to read.
        watcher_name: Watcher whose changes are inspected.

    Returns:
        List of `_PriceSeries` entries in first-seen key order.

    Raises:
        StorageError: If the history cannot be read.
    """
    titles: dict[str, str] = {}
    raw_points: dict[str, list[tuple[pd.Timestamp, int, float]]] = {}
    for idx, record in enumerate(priced_records(history, watcher_name)):
        title = record.title.strip() if record.title is not None else ""
        titles[record.key] = title or record.key
        raw_points.setdefault(record.key, []).append(
            (local_timestamp(record.timestamp), idx, record.price)
        )

    title_counts = Counter(titles.values())
    series: list[_PriceSeries] = []
    for key, title in titles.items():
        label = f"{title} ({key})" if title_counts[title] > 1 else title
        points = sorted(raw_points[key], key=lambda point: (point[0], point[1]))
        series.append(
            _PriceSeries(
                label=label,
                timestamps=[point[0] for point in points],
                prices=[point[2] for point in points],
            )
        )
    return series


def watchers_with_prices(history: HistoryStore) -> list[str]:
    """Find sorted names of watchers that have at least one recorded price.

    Args:
        history: History to read.

    Returns:
        Sorted watcher names with price observations.

    Raises:
        StorageError: If the history cannot be read.
    """
    return sorted({record.watcher_name for record in priced_records(history)})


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
    series = _collect_price_series(history, watcher_name)
    if not series:
        return _empty_figure(f"Price trend: {watcher_name}", "No data yet (no prices)")

    fig, ax = _new_figure()
    all_times: list[pd.Timestamp] = []
    for entry in series:
        ax.plot(pd.Series(entry.timestamps), entry.prices, marker="o", label=entry.label)
        all_times.extend(entry.timestamps)

    if min(all_times) == max(all_times):
        only_time = all_times[0]
        ax.set_xlim(
            float(mdates.date2num(only_time - pd.Timedelta(days=1))),
            float(mdates.date2num(only_time + pd.Timedelta(days=1))),
        )

    locator = mdates.AutoDateLocator()
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
    ax.set_title(f"Price trend: {watcher_name}")
    ax.set_xlabel("Time")
    ax.set_ylabel("Price")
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
    for watcher_name in watchers_with_prices(history):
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
