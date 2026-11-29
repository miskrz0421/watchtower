"""Tests for ReportsTab."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QLabel, QPushButton, QScrollArea
from pytestqt.qtbot import QtBot

from watchtower import Change, ChangeEvent, ChangeKind, CheckCompleted, Item
from watchtower.gui.tabs import ReportsTab
from watchtower.storage import HistoryStore

pytestmark = pytest.mark.gui


def _record_change(
    history: HistoryStore,
    watcher_name: str,
    timestamp: datetime,
    key: str,
    *,
    title: str,
    price: float | None = None,
    old_price: float | None = None,
) -> None:
    """Save a single item change to history."""
    kind = ChangeKind.CHANGED if old_price is not None else ChangeKind.NEW
    item = Item(key=key, title=title, price=price)
    before = Item(key=key, title=title, price=old_price) if old_price is not None else None
    history.record_changes(
        ChangeEvent(
            watcher_name=watcher_name,
            timestamp=timestamp,
            changes=(Change(kind=kind, item=item, before=before),),
            summary="1 change",
        )
    )


def _visible_messages(tab: ReportsTab) -> list[str]:
    """Return text of all visible QLabel widgets in the tab."""
    return [label.text() for label in tab.findChildren(QLabel) if not label.isHidden()]


def _canvases(tab: ReportsTab) -> list[FigureCanvasQTAgg]:
    """Return the active matplotlib canvases in layout order."""
    scroll = tab.findChild(QScrollArea)
    assert scroll is not None
    container = scroll.widget()
    assert container is not None
    layout = container.layout()
    assert layout is not None
    canvases: list[FigureCanvasQTAgg] = []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        assert item is not None
        widget = item.widget()
        if isinstance(widget, FigureCanvasQTAgg):
            canvases.append(widget)
    return canvases


def _refresh_button(tab: ReportsTab) -> QPushButton:
    """Return the Refresh button in the tab."""
    button = tab.findChild(QPushButton)
    assert button is not None
    assert button.text() == "Refresh"
    return button


def _watcher_picker(tab: ReportsTab) -> QComboBox:
    """Return the watcher picker combo box in the tab."""
    picker = tab.findChild(QComboBox)
    assert picker is not None
    return picker


def test_tab_without_history_shows_message(qtbot: QtBot) -> None:
    """ReportsTab shows a message and disables controls when history is None."""
    tab = ReportsTab(history=None)
    qtbot.addWidget(tab)

    messages = _visible_messages(tab)
    assert any("No database configured" in text for text in messages)
    scroll = tab.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.isHidden()
    assert not _watcher_picker(tab).isEnabled()
    assert not _refresh_button(tab).isEnabled()


def test_tab_with_empty_history_renders_placeholders(qtbot: QtBot, tmp_path: Path) -> None:
    """ReportsTab renders summary placeholders and omits the price chart when empty."""
    history = HistoryStore(tmp_path / "history.db")
    tab = ReportsTab(history)
    qtbot.addWidget(tab)

    picker = _watcher_picker(tab)
    assert picker.count() == 0
    assert not picker.isEnabled()
    assert _refresh_button(tab).isEnabled()

    canvases = _canvases(tab)
    assert len(canvases) == 2
    changes_canvas, failure_canvas = canvases
    assert changes_canvas.figure.axes[0].get_title() == "Changes per week"
    assert failure_canvas.figure.axes[0].get_title() == "Check failure rate"
    for canvas in (changes_canvas, failure_canvas):
        texts = [text.get_text() for text in canvas.figure.axes[0].texts]
        assert "No data yet" in texts


def test_picker_lists_priced_watchers_and_choosing_one_changes_chart(
    qtbot: QtBot, tmp_path: Path
) -> None:
    """Picker lists only watchers with prices and switching it updates the price chart."""
    history = HistoryStore(tmp_path / "history.db")
    t1 = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    _record_change(history, "flats", t1, "f1", title="Studio", price=2500.0)
    _record_change(history, "laptops", t1, "l1", title="ThinkPad", price=4200.0)
    _record_change(history, "news", t1, "n1", title="Headline", price=None)
    history.record_check(
        CheckCompleted(watcher_name="status", timestamp=t1, duration_seconds=0.1, ok=True)
    )

    tab = ReportsTab(history)
    qtbot.addWidget(tab)
    tab.show()

    picker = _watcher_picker(tab)
    assert [picker.itemText(i) for i in range(picker.count())] == ["flats", "laptops"]
    assert picker.currentText() == "flats"

    _, _, price_canvas = _canvases(tab)
    assert not price_canvas.isHidden()
    assert price_canvas.figure.axes[0].get_title() == "Price trend: flats"

    picker.setCurrentText("laptops")
    _, _, price_canvas = _canvases(tab)
    assert price_canvas.figure.axes[0].get_title() == "Price trend: laptops"
    legend = price_canvas.figure.axes[0].get_legend()
    assert legend is not None
    assert [text.get_text() for text in legend.get_texts()] == ["ThinkPad"]

    picker.setCurrentIndex(-1)
    _, _, price_canvas = _canvases(tab)
    assert price_canvas.figure.axes[0].get_title() == "Price trend: laptops"


def test_refresh_shows_new_rows_and_preserves_selection(qtbot: QtBot, tmp_path: Path) -> None:
    """Clicking Refresh reloads watcher names and reflects newly recorded history rows."""
    history = HistoryStore(tmp_path / "history.db")
    t1 = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    _record_change(history, "flats", t1, "f1", title="Studio", price=2500.0)
    history.record_check(
        CheckCompleted(watcher_name="flats", timestamp=t1, duration_seconds=0.1, ok=True)
    )

    tab = ReportsTab(history)
    qtbot.addWidget(tab)

    picker = _watcher_picker(tab)
    assert [picker.itemText(i) for i in range(picker.count())] == ["flats"]

    _, _, price_canvas = _canvases(tab)
    assert len(price_canvas.figure.axes[0].lines[0].get_ydata()) == 1

    t2 = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    _record_change(history, "flats", t2, "f1", title="Studio", price=2300.0, old_price=2500.0)
    _record_change(history, "bikes", t2, "b1", title="Gravel", price=3100.0)
    history.record_check(
        CheckCompleted(
            watcher_name="flats", timestamp=t2, duration_seconds=0.2, ok=False, error="500"
        )
    )

    qtbot.mouseClick(_refresh_button(tab), Qt.MouseButton.LeftButton)

    assert [picker.itemText(i) for i in range(picker.count())] == ["bikes", "flats"]
    assert picker.currentText() == "flats"
    changes_canvas, failure_canvas, price_canvas = _canvases(tab)
    assert len(price_canvas.figure.axes[0].lines[0].get_ydata()) == 2
    assert "1/2" in [text.get_text() for text in failure_canvas.figure.axes[0].texts]
    legend = changes_canvas.figure.axes[0].get_legend()
    assert legend is not None
    assert [text.get_text() for text in legend.get_texts()] == ["bikes", "flats"]


def test_refresh_reveals_price_chart_when_first_price_arrives(qtbot: QtBot, tmp_path: Path) -> None:
    """Clicking Refresh adds the price canvas once a price exists and removes it if cleared."""
    db_path = tmp_path / "history.db"
    history = HistoryStore(db_path)
    t1 = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    _record_change(history, "news", t1, "n1", title="Headline", price=None)

    tab = ReportsTab(history)
    qtbot.addWidget(tab)
    assert len(_canvases(tab)) == 2

    _record_change(history, "flats", t1, "f1", title="Studio", price=2500.0)
    qtbot.mouseClick(_refresh_button(tab), Qt.MouseButton.LeftButton)

    canvases = _canvases(tab)
    assert len(canvases) == 3
    assert canvases[2].figure.axes[0].get_title() == "Price trend: flats"

    db_path.unlink()
    HistoryStore(db_path)
    qtbot.mouseClick(_refresh_button(tab), Qt.MouseButton.LeftButton)
    assert len(_canvases(tab)) == 2


def test_storage_error_on_init_shows_message_and_recovers_on_refresh(
    qtbot: QtBot, tmp_path: Path
) -> None:
    """A StorageError while loading reports shows an error message and recovers on Refresh."""
    db_path = tmp_path / "history.db"
    history = HistoryStore(db_path)
    db_path.write_bytes(b"corrupt sqlite file")

    tab = ReportsTab(history)
    qtbot.addWidget(tab)

    assert any("Could not load reports:" in text for text in _visible_messages(tab))
    scroll = tab.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.isHidden()
    assert not _watcher_picker(tab).isEnabled()
    assert _refresh_button(tab).isEnabled()

    db_path.unlink()
    recreated = HistoryStore(db_path)
    _record_change(
        recreated,
        "flats",
        datetime(2026, 11, 15, 10, 0, tzinfo=UTC),
        "f1",
        title="Studio",
        price=2500.0,
    )

    qtbot.mouseClick(_refresh_button(tab), Qt.MouseButton.LeftButton)

    assert not scroll.isHidden()
    assert not any("Could not load reports:" in text for text in _visible_messages(tab))
    assert [_watcher_picker(tab).itemText(0)] == ["flats"]


def test_storage_error_on_watcher_change_shows_message(qtbot: QtBot, tmp_path: Path) -> None:
    """A StorageError when switching watchers shows an error message instead of raising."""
    db_path = tmp_path / "history.db"
    history = HistoryStore(db_path)
    t1 = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    _record_change(history, "flats", t1, "f1", title="Studio", price=2500.0)
    _record_change(history, "laptops", t1, "l1", title="ThinkPad", price=4200.0)

    tab = ReportsTab(history)
    qtbot.addWidget(tab)

    db_path.write_bytes(b"corrupt sqlite file")
    _watcher_picker(tab).setCurrentText("laptops")

    assert any("Could not load reports:" in text for text in _visible_messages(tab))
    scroll = tab.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.isHidden()
