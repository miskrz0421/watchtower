"""Reports tab: history charts with a watcher picker and a refresh button."""

from __future__ import annotations

from collections.abc import Sequence

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from watchtower._errors import StorageError
from watchtower.reports import (
    changes_figure,
    failure_figure,
    price_figure,
    watchers_with_prices,
)
from watchtower.storage import HistoryStore

_CHART_MIN_HEIGHT = 280
_NO_DATABASE_MESSAGE = "No database configured — add 'database' to your config to view reports."


def _make_canvas(figure: Figure) -> FigureCanvasQTAgg:
    """Create a resizable Qt canvas displaying `figure`.

    Args:
        figure: Matplotlib figure to render.

    Returns:
        Configured `FigureCanvasQTAgg` widget.
    """
    canvas = FigureCanvasQTAgg(figure)
    canvas.setMinimumHeight(_CHART_MIN_HEIGHT)
    canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
    return canvas


class ReportsTab(QWidget):
    """Charts of the history, with a watcher picker and a refresh button."""

    def __init__(self, history: HistoryStore | None, parent: QWidget | None = None) -> None:
        """Initialize ReportsTab.

        Args:
            history: History to draw; None when the config has no database.
            parent: Qt parent widget.
        """
        super().__init__(parent)
        self._history = history

        layout = QVBoxLayout(self)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Watcher:", self))
        self._watcher_picker = QComboBox(self)
        self._watcher_picker.setMinimumWidth(180)
        self._watcher_picker.setEnabled(False)
        self._watcher_picker.currentTextChanged.connect(self._on_watcher_changed)
        controls.addWidget(self._watcher_picker)

        self._refresh_button = QPushButton("Refresh", self)
        self._refresh_button.clicked.connect(self.refresh)
        controls.addWidget(self._refresh_button)
        controls.addStretch()
        layout.addLayout(controls)

        self._message = QLabel(self)
        self._message.setWordWrap(True)
        self._message.hide()
        layout.addWidget(self._message)

        self._charts_area = QScrollArea(self)
        self._charts_area.setWidgetResizable(True)
        charts_container = QWidget(self._charts_area)
        self._charts_layout = QVBoxLayout(charts_container)
        self._changes_canvas: FigureCanvasQTAgg | None = None
        self._failure_canvas: FigureCanvasQTAgg | None = None
        self._price_canvas: FigureCanvasQTAgg | None = None
        self._charts_area.setWidget(charts_container)
        layout.addWidget(self._charts_area)

        self.refresh()

    def refresh(self) -> None:
        """Reload watcher names and redraw every chart from history."""
        if self._history is None:
            self._watcher_picker.setEnabled(False)
            self._refresh_button.setEnabled(False)
            self._show_message(_NO_DATABASE_MESSAGE)
            return

        try:
            names = watchers_with_prices(self._history)
            previous = self._watcher_picker.currentText()
            selected = previous if previous in names else (names[0] if names else "")
            changes_fig = changes_figure(self._history)
            failure_fig = failure_figure(self._history)
            price_fig = price_figure(self._history, selected) if selected else None
        except StorageError as err:
            self._watcher_picker.setEnabled(False)
            self._show_message(f"Could not load reports: {err}")
            return

        self._update_watcher_picker(names, selected)
        self._changes_canvas = self._set_canvas(self._changes_canvas, changes_fig)
        self._failure_canvas = self._set_canvas(self._failure_canvas, failure_fig)
        self._price_canvas = self._set_canvas(self._price_canvas, price_fig)
        self._show_charts()

    def _set_canvas(
        self, current: FigureCanvasQTAgg | None, figure: Figure | None
    ) -> FigureCanvasQTAgg | None:
        """Insert, replace, or remove one chart canvas in the charts layout.

        Args:
            current: Existing canvas widget, or None if not yet added.
            figure: New matplotlib figure to display, or None to remove the canvas.

        Returns:
            The active canvas widget, or None if removed.
        """
        if figure is None:
            if current is not None:
                self._charts_layout.removeWidget(current)
                current.setParent(None)
                current.deleteLater()
            return None
        replacement = _make_canvas(figure)
        if current is None:
            self._charts_layout.addWidget(replacement)
            return replacement
        self._charts_layout.replaceWidget(current, replacement)
        current.setParent(None)
        current.deleteLater()
        return replacement

    def _update_watcher_picker(self, names: Sequence[str], selected: str) -> None:
        """Replace picker items with `names` and select `selected`.

        Args:
            names: Sorted watcher names with recorded prices.
            selected: Watcher name to select after updating the items.
        """
        self._watcher_picker.blockSignals(True)
        try:
            self._watcher_picker.clear()
            self._watcher_picker.addItems(names)
            if selected:
                self._watcher_picker.setCurrentText(selected)
            self._watcher_picker.setEnabled(bool(names))
        finally:
            self._watcher_picker.blockSignals(False)

    def _on_watcher_changed(self, watcher_name: str) -> None:
        """Redraw the price chart when the user selects a different watcher.

        Args:
            watcher_name: Selected watcher name from the picker.
        """
        if self._history is None or not watcher_name:
            return
        try:
            fig = price_figure(self._history, watcher_name)
        except StorageError as err:
            self._show_message(f"Could not load reports: {err}")
            return
        self._price_canvas = self._set_canvas(self._price_canvas, fig)
        self._show_charts()

    def _show_message(self, text: str) -> None:
        """Display a status or error message instead of the charts.

        Args:
            text: Message to show to the user.
        """
        self._message.setText(text)
        self._message.show()
        self._charts_area.hide()

    def _show_charts(self) -> None:
        """Hide any status message and reveal the chart canvases."""
        self._message.hide()
        self._charts_area.show()
