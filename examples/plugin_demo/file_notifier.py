"""A notifier plugin that appends change events to a text file."""

from __future__ import annotations

from pathlib import Path

from watchtower import Change, ChangeEvent, ChangeKind, Notifier, NotifyError, register_notifier
from watchtower.notifiers import format_price


def _change_text(change: Change) -> str:
    """Describe one change as a line of text, without a trailing newline.

    Args:
        change: Change to describe.

    Returns:
        A text diff, an item line, or just the kind of change.
    """
    if change.kind == ChangeKind.TEXT and change.diff_text:
        return f"--- Diff ---\n{change.diff_text.removesuffix('\n')}"
    if change.item is None:
        return change.kind.value.capitalize()

    line = f"{change.kind.value.capitalize()}: {change.item.title}"
    before = change.before
    if before is not None and before.price != change.item.price:
        line += f", {format_price(before.price)} → {format_price(change.item.price)}"
    elif change.item.price is not None:
        line += f", {format_price(change.item.price)}"
    if before is not None and before.title != change.item.title:
        line += f" (was: {before.title})"
    return line


@register_notifier("file")
class FileNotifier(Notifier):
    """Append events to a file using the console notifier's text format."""

    def __init__(self, path: str, *, encoding: str = "utf-8") -> None:
        """Initialize the notifier with the file to append to.

        Args:
            path: Output file; a relative path starts in the current working directory.
            encoding: Text encoding used to write the file.
        """
        self._path = Path(path)
        self._encoding = encoding

    def send(self, event: ChangeEvent) -> None:
        """Append the event's summary and one line per change to the file.

        Args:
            event: ChangeEvent to write.

        Raises:
            NotifyError: If the file or its folder cannot be created or written to.
        """
        timestamp = event.timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        lines = [f"\n[{timestamp}] [{event.watcher_name}] {event.summary}"]
        lines.extend(_change_text(change) for change in event.changes)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding=self._encoding) as stream:
                stream.write("\n".join(lines) + "\n")
        except (OSError, UnicodeError) as err:
            msg = f"Cannot write notification to {self._path}: {err}"
            raise NotifyError(msg) from err
