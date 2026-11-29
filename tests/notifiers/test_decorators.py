"""Tests for the notifier decorators."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta, timezone

import pytest

from watchtower import Change, ChangeEvent, ChangeKind, NotifyError
from watchtower.notifiers import Notifier, QuietHours, RateLimited


class RecordingNotifier(Notifier):
    """Notifier that keeps every event it receives."""

    def __init__(self) -> None:
        """Start with an empty list of received events."""
        self.events: list[ChangeEvent] = []

    def send(self, event: ChangeEvent) -> None:
        """Record the event."""
        self.events.append(event)


class FailingNotifier(Notifier):
    """Notifier that always raises an error."""

    def send(self, event: ChangeEvent) -> None:
        """Raise a notification error."""
        raise NotifyError("webhook failed")


class FakeClock:
    """Clock whose time the tests control."""

    def __init__(self, value: datetime) -> None:
        """Set the current time."""
        self.value = value

    def __call__(self) -> datetime:
        """Return the current time."""
        return self.value

    def set(self, hour: int, minute: int = 0) -> None:
        """Move the clock to another time on the same day."""
        self.value = self.value.replace(hour=hour, minute=minute, second=0, microsecond=0)


def make_event(summary: str, alert: bool = False) -> ChangeEvent:
    """Build a change event, or an alert when requested."""
    changes = () if alert else (Change(kind=ChangeKind.NEW),)
    return ChangeEvent(
        watcher_name="flats",
        timestamp=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
        changes=changes,
        summary=summary,
    )


def summaries(notifier: RecordingNotifier) -> list[str]:
    """Return the summaries of the events a notifier received."""
    return [event.summary for event in notifier.events]


@pytest.mark.parametrize("per_hour", [0, -1])
def test_rate_limited_rejects_invalid_limit(per_hour: int) -> None:
    """A rate limit needs at least one event per hour."""
    with pytest.raises(ValueError, match="per_hour"):
        RateLimited(RecordingNotifier(), per_hour=per_hour)


def test_rate_limited_forwards_events_up_to_limit(caplog: pytest.LogCaptureFixture) -> None:
    """Events beyond the limit are dropped and logged at INFO."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 12, 0))
    notifier = RateLimited(wrapped, per_hour=2, now=clock)

    with caplog.at_level(logging.INFO):
        notifier.send(make_event("first"))
        notifier.send(make_event("second"))
        notifier.send(make_event("third"))

    assert summaries(wrapped) == ["first", "second"]
    assert "Rate limit" in caplog.text
    assert "third" in caplog.text
    assert caplog.records[0].levelno == logging.INFO


def test_rate_limited_uses_sliding_window() -> None:
    """Old events stop counting once they are a full hour old."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 12, 0))
    notifier = RateLimited(wrapped, per_hour=2, now=clock)

    for hour, minute, summary in [
        (12, 0, "12:00"),
        (12, 30, "12:30"),
        (12, 59, "12:59 dropped"),
        (13, 0, "13:00"),
        (13, 1, "13:01 dropped"),
    ]:
        clock.set(hour, minute)
        notifier.send(make_event(summary))

    assert summaries(wrapped) == ["12:00", "12:30", "13:00"]


def test_rate_limited_dropped_events_do_not_extend_window() -> None:
    """Only sent events use up the hourly allowance."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 12, 0))
    notifier = RateLimited(wrapped, per_hour=1, now=clock)

    notifier.send(make_event("first"))
    clock.set(12, 30)
    notifier.send(make_event("dropped"))
    clock.set(13, 0)
    notifier.send(make_event("next hour"))

    assert summaries(wrapped) == ["first", "next hour"]


def test_rate_limited_alerts_bypass_limit_when_enabled() -> None:
    """Alerts bypass the limit without using up a slot."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 12, 0))
    notifier = RateLimited(wrapped, per_hour=1, send_alerts=True, now=clock)

    notifier.send(make_event("first"))
    notifier.send(make_event("dropped"))
    notifier.send(make_event("alert one", alert=True))
    notifier.send(make_event("alert two", alert=True))

    assert summaries(wrapped) == ["first", "alert one", "alert two"]


def test_rate_limited_limits_alerts_by_default() -> None:
    """Alerts are ordinary events unless bypass is requested."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 12, 0))
    notifier = RateLimited(wrapped, per_hour=1, now=clock)

    notifier.send(make_event("alert one", alert=True))
    notifier.send(make_event("alert two", alert=True))

    assert summaries(wrapped) == ["alert one"]


def test_rate_limited_propagates_notifier_error() -> None:
    """A failure of the wrapped notifier is not swallowed."""
    notifier = RateLimited(FailingNotifier(), per_hour=1)

    with pytest.raises(NotifyError, match="webhook failed"):
        notifier.send(make_event("first"))


@pytest.mark.parametrize(
    ("start", "end"),
    [(-1, 7), (24, 7), (23, -1), (23, 24), (7, 7)],
)
def test_quiet_hours_rejects_invalid_hours(start: int, end: int) -> None:
    """Hours must be valid and different."""
    with pytest.raises(ValueError):
        QuietHours(RecordingNotifier(), start=start, end=end)


def test_quiet_hours_drops_events_within_same_day_range(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The start hour is included and the end hour is excluded."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 8, 0))
    notifier = QuietHours(wrapped, start=9, end=17, now=clock)

    with caplog.at_level(logging.INFO):
        for hour, summary in [(8, "08:00"), (9, "09:00"), (16, "16:00"), (17, "17:00")]:
            clock.set(hour)
            notifier.send(make_event(summary))

    assert summaries(wrapped) == ["08:00", "17:00"]
    assert "Quiet hours" in caplog.text
    assert "09:00" in caplog.text
    assert "16:00" in caplog.text
    assert caplog.records[0].levelno == logging.INFO


def test_quiet_hours_handles_overnight_range() -> None:
    """A range ending before it starts covers the night and early morning."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 22, 0))
    notifier = QuietHours(wrapped, start=23, end=7, now=clock)

    for hour, summary in [(22, "22:00"), (23, "23:00"), (0, "00:00"), (6, "06:00"), (7, "07:00")]:
        clock.set(hour)
        notifier.send(make_event(summary))

    assert summaries(wrapped) == ["22:00", "07:00"]


def test_quiet_hours_alerts_bypass_when_enabled() -> None:
    """Alerts bypass the quiet hours when requested."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 10, 0))
    notifier = QuietHours(wrapped, start=9, end=17, send_alerts=True, now=clock)

    notifier.send(make_event("dropped"))
    notifier.send(make_event("alert one", alert=True))
    notifier.send(make_event("alert two", alert=True))

    assert summaries(wrapped) == ["alert one", "alert two"]


def test_quiet_hours_limits_alerts_by_default() -> None:
    """Alerts are ordinary events unless bypass is requested."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 10, 0))
    notifier = QuietHours(wrapped, start=9, end=17, now=clock)

    notifier.send(make_event("alert", alert=True))

    assert wrapped.events == []


def test_quiet_hours_uses_local_hour() -> None:
    """The hour comes from the injected local clock, not from the event."""
    wrapped = RecordingNotifier()
    local_time = datetime(2026, 11, 26, 23, 30, tzinfo=timezone(timedelta(hours=2)))

    def clock() -> datetime:
        """Return the local time with an explicit offset."""
        return local_time

    notifier = QuietHours(wrapped, start=23, end=7, now=clock)

    notifier.send(make_event("dropped"))

    assert wrapped.events == []


def test_quiet_hours_propagates_notifier_error() -> None:
    """A failure of the wrapped notifier is not swallowed."""
    clock = FakeClock(datetime(2026, 11, 26, 12, 0))
    notifier = QuietHours(FailingNotifier(), start=23, end=7, now=clock)

    with pytest.raises(NotifyError, match="webhook failed"):
        notifier.send(make_event("first"))


def test_quiet_hours_outermost_does_not_spend_rate_limit() -> None:
    """An event dropped by the quiet hours does not use an hourly slot."""
    wrapped = RecordingNotifier()
    clock = FakeClock(datetime(2026, 11, 26, 23, 0))
    notifier = QuietHours(
        RateLimited(wrapped, per_hour=1, now=clock),
        start=23,
        end=7,
        now=clock,
    )

    notifier.send(make_event("quiet"))
    clock.set(8)
    notifier.send(make_event("first"))
    notifier.send(make_event("dropped"))

    assert summaries(wrapped) == ["first"]
