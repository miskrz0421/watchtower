"""Notifiers wrapped around other notifiers to send less (Decorator pattern, see ADR-026)."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta

from watchtower._models import ChangeEvent
from watchtower.notifiers._base import Notifier

_logger = logging.getLogger(__name__)


class RateLimited(Notifier):
    """Passes on only a limited number of events per hour."""

    def __init__(
        self,
        notifier: Notifier,
        per_hour: int,
        *,
        send_alerts: bool = False,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        """Initialize RateLimited.

        Args:
            notifier: Notifier to wrap.
            per_hour: How many events are sent within any hour.
            send_alerts: Whether internal alerts should bypass the rate limit.
            now: Function returning the current time; tests pass a fake one.

        Raises:
            ValueError: If `per_hour` is less than 1.
        """
        if per_hour < 1:
            msg = f"per_hour must be at least 1, got {per_hour}."
            raise ValueError(msg)
        self._notifier = notifier
        self._per_hour = per_hour
        self._send_alerts = send_alerts
        self._now = now
        self._sent_at: deque[datetime] = deque()

    def send(self, event: ChangeEvent) -> None:
        """Send the event, or log and drop it when the limit is reached.

        Args:
            event: Event to send.

        Raises:
            NotifyError: If the wrapped notifier fails.
        """
        if self._send_alerts and event.is_alert():
            self._notifier.send(event)
            return

        current = self._now()
        cutoff = current - timedelta(hours=1)
        while self._sent_at and self._sent_at[0] <= cutoff:
            self._sent_at.popleft()

        if len(self._sent_at) >= self._per_hour:
            _logger.info(
                "Rate limit reached: event dropped for watcher %r: %s",
                event.watcher_name,
                event.summary,
            )
            return

        self._sent_at.append(current)
        self._notifier.send(event)


class QuietHours(Notifier):
    """Passes on no events during some hours of the day."""

    def __init__(
        self,
        notifier: Notifier,
        start: int,
        end: int,
        *,
        send_alerts: bool = False,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        """Initialize QuietHours.

        Args:
            notifier: Notifier to wrap.
            start: Local hour (0-23) when the quiet time starts.
            end: Local hour (0-23) when it ends; smaller than `start` means the next day.
            send_alerts: Whether internal alerts should bypass the quiet hours.
            now: Function returning the current local time; tests pass a fake one.

        Raises:
            ValueError: If an hour is not in 0-23, or both are the same.
        """
        if start not in range(24) or end not in range(24):
            msg = f"quiet hours must be between 0 and 23, got {start=}, {end=}."
            raise ValueError(msg)
        if start == end:
            msg = f"quiet hours must have different start and end hours, got {start=}, {end=}."
            raise ValueError(msg)
        self._notifier = notifier
        self._start = start
        self._end = end
        self._send_alerts = send_alerts
        self._now = now

    def send(self, event: ChangeEvent) -> None:
        """Send the event, or log and drop it during the quiet hours.

        Args:
            event: Event to send.

        Raises:
            NotifyError: If the wrapped notifier fails.
        """
        if self._send_alerts and event.is_alert():
            self._notifier.send(event)
            return

        hour = self._now().hour
        if self._start < self._end:
            quiet = self._start <= hour < self._end
        else:
            quiet = hour >= self._start or hour < self._end

        if quiet:
            _logger.info(
                "Quiet hours: event dropped for watcher %r: %s",
                event.watcher_name,
                event.summary,
            )
            return

        self._notifier.send(event)
