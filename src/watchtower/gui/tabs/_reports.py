"""Reports tab: history charts with a watcher picker and a refresh button."""

from __future__ import annotations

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
from watchtower.reports import changes_figure, failure_figure, price_figure
from watchtower.storage._history import HistoryStore

_CHART_MIN_HEIGHT = 280
_EMPTY_FIG_SIZE = (8.0, 4.5)
_NO_DATABASE_MESSAGE = "No database configured — add 'database' to your config to view reports."


def _no_watcher_price_figure() -> Figure:
    """Create a placeholder price chart when the history has no watchers yet.

    Returns:
        Standalone placeholder figure explaining that there is no data yet.
    """
    fig = Figure(figsize=_EMPTY_FIG_SIZE, layout="constrained")
    ax = fig.add_subplot(1, 1, 1)
    ax.set_title("Price trend")
    ax.text(0.5, 0.5, "No data yet", ha="center", va="center", transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])
    return fig


def _watcher_names(history: HistoryStore) -> list[str]:
    """Return sorted watcher names recorded in history changes or checks.

    Args:
        history: History to read.

    Returns:
        Sorted list of distinct watcher names.

    Raises:
        StorageError: If the history cannot be read.
    """
    names = {record.watcher_name for record in history.changes()}
    names.update(record.watcher_name for record in history.checks())
    return sorted(names)


def _new_canvas() -> FigureCanvasQTAgg:
    """Create a resizable Qt canvas holding an empty initial figure.

    Returns:
        A configured `FigureCanvasQTAgg` widget.
    """
    canvas = FigureCanvasQTAgg(Figure(figsize=_EMPTY_FIG_SIZE))
    canvas.setMinimumHeight(_CHART_MIN_HEIGHT)
    canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
    return canvas


def _set_canvas_figure(canvas: FigureCanvasQTAgg, figure: Figure) -> None:
    """Replace the figure displayed on a Qt canvas and redraw it.

    Args:
        canvas: Target Qt canvas widget.
        figure: New matplotlib figure to display.
    """
    dpi = canvas.figure.dpi
    figure.set_dpi(dpi)
    width, height = canvas.get_width_height()
    if width > 0 and height > 0:
        figure.set_size_inches(width / dpi, height / dpi, forward=False)
    figure.set_canvas(canvas)
    canvas.figure = figure
    canvas.draw()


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
        charts_layout = QVBoxLayout(charts_container)
        self._changes_canvas = _new_canvas()
        self._failure_canvas = _new_canvas()
        self._price_canvas = _new_canvas()
        charts_layout.addWidget(self._changes_canvas)
        charts_layout.addWidget(self._failure_canvas)
        charts_layout.addWidget(self._price_canvas)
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
            names = _watcher_names(self._history)
            previous = self._watcher_picker.currentText()
            selected = previous if previous in names else (names[0] if names else "")
            changes_fig = changes_figure(self._history)
            failure_fig = failure_figure(self._history)
            price_fig = (
                price_figure(self._history, selected) if selected else _no_watcher_price_figure()
            )
        except StorageError as err:
            self._watcher_picker.setEnabled(False)
            self._show_message(f"Could not load reports: {err}")
            return

        self._update_watcher_picker(names, selected)
        _set_canvas_figure(self._changes_canvas, changes_fig)
        _set_canvas_figure(self._failure_canvas, failure_fig)
        _set_canvas_figure(self._price_canvas, price_fig)
        self._show_charts()

    def _update_watcher_picker(self, names: list[str], selected: str) -> None:
        """Replace picker items with `names` and select `selected`.

        Args:
            names: Sorted watcher names from history.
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
        _set_canvas_figure(self._price_canvas, fig)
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
