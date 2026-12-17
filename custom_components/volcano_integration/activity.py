"""Per-connection observations for sessions and diagnostic sensors."""

from dataclasses import dataclass
from datetime import datetime

from homeassistant.util import dt as dt_util

from .models import VolcanoState


@dataclass
class Activity:
    """Only count time that Home Assistant can actually observe."""

    session_start: datetime | None = None
    last_duration: int | None = None
    last_complete_duration: int | None = None
    start_known: bool = False
    last_used: datetime | None = None
    last_connected: datetime | None = None
    last_connection_failure: datetime | None = None
    failure_reason: str | None = None
    retry_count: int = 0
    next_retry_at: datetime | None = None
    adapter: str | None = None

    def connected(self, client: object) -> None:
        self.last_connected = dt_util.utcnow()
        self.retry_count = 0
        # The scanner with the strongest advertisement is not necessarily the
        # one HA chose for GATT. Older HA versions may expose no active scanner.
        scanner = getattr(client, "_connected_scanner", None)
        self.adapter = next(
            (
                label
                for key in ("name", "adapter", "source")
                if isinstance(label := getattr(scanner, key, None), str) and label
            ),
            None,
        )

    def observe(self, state: VolcanoState, connected: bool, *, started_here: bool) -> None:
        if not state.connection_requested:
            self.retry_count = 0
            self.next_retry_at = None
        if not connected:
            # Losing the link says nothing about the physical outputs.
            self.session_start = None
            self.start_known = False
            self.adapter = None
        elif state.heat_state or state.pump_state:
            if self.session_start is None:
                # Change-only firmware can confirm our ON before reporting idle.
                self.start_known = self.start_known or started_here
                self.session_start = self.last_used = dt_util.utcnow()
        elif state.heat_state is False and state.pump_state is False:
            if self.session_start is not None:
                # session_ended includes time observed since connecting mid-run.
                # Only save a complete session when we also saw the start.
                self.last_duration = self.elapsed()
                if self.start_known:
                    self.last_complete_duration = self.last_duration
                self.session_start = None
            self.start_known = True

    def elapsed(self) -> int:
        """Seconds since the current session was first observed."""
        if self.session_start is None:
            return 0
        # ON and OFF reports can arrive a fraction of a second apart from
        # their writes. Truncation can turn a one-second run into zero.
        return max(0, round((dt_util.utcnow() - self.session_start).total_seconds()))
