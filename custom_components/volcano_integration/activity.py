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
    last_used: datetime | None = None
    last_connected: datetime | None = None
    last_connection_failure: datetime | None = None
    failure_reason: str | None = None
    adapter: str | None = None

    def connected(self, client: object) -> None:
        self.last_connected = dt_util.utcnow()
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

    def observe(self, state: VolcanoState, connected: bool) -> None:
        if not connected:
            # Losing the link says nothing about the physical outputs.
            self.session_start = None
            self.adapter = None
        elif state.heat_state or state.pump_state:
            if self.session_start is None:
                self.session_start = self.last_used = dt_util.utcnow()
        elif state.heat_state is False and state.pump_state is False and self.session_start:
            self.last_duration = self.elapsed()
            self.session_start = None

    def elapsed(self) -> int:
        """Seconds since the current session was first observed."""
        if self.session_start is None:
            return 0
        return max(0, int((dt_util.utcnow() - self.session_start).total_seconds()))
