import math
import random
import time
from contextlib import contextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime
from threading import RLock

from .store import Store

EASTMONEY_SOURCES = frozenset(
    {"eastmoney", "eastmoney_index", "eastmoney_treasury", "eastmoney_macro"}
)
EASTMONEY_SOURCE_MIN_INTERVAL = {"eastmoney_index": 10.0}
MINUTE_WINDOW = 60.0
FIVE_MINUTE_WINDOW = 300.0
_EASTMONEY_LOCK = RLock()


def retry_after_seconds(value: str, now: float | None = None) -> int | None:
    value = value.strip()
    if not value:
        return None
    current = time.time() if now is None else now
    try:
        return max(0, math.ceil(float(value)))
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    return max(0, math.ceil(target.timestamp() - current))


class EastmoneyRateLimiter:
    def __init__(
        self,
        store: Store,
        *,
        minimum_interval: float = 1.5,
        jitter: float = 0.5,
        minute_limit: int = 40,
        five_minute_limit: int = 100,
    ):
        self.store = store
        self.minimum_interval = minimum_interval
        self.jitter = jitter
        self.minute_limit = minute_limit
        self.five_minute_limit = five_minute_limit

    @contextmanager
    def slot(self, source_interval: float):
        with _EASTMONEY_LOCK:
            state = self.store.get("rate_limit", "eastmoney") or {}
            now = time.time()
            history = [
                timestamp
                for timestamp in state.get("history", [])
                if isinstance(timestamp, (int, float))
                and timestamp > now - FIVE_MINUTE_WINDOW
            ]
            waits = []
            last_call = state.get("last_call")
            interval = max(self.minimum_interval, source_interval)
            if isinstance(last_call, (int, float)):
                interval_wait = interval - (now - last_call)
                if interval_wait > 0:
                    waits.append(interval_wait + random.uniform(0, self.jitter))
            waits.extend(
                self._window_waits(history, now, MINUTE_WINDOW, self.minute_limit)
            )
            waits.extend(
                self._window_waits(
                    history, now, FIVE_MINUTE_WINDOW, self.five_minute_limit
                )
            )
            wait = max(waits, default=0)
            if wait > 0:
                time.sleep(wait)
                now += wait
            history = [
                timestamp
                for timestamp in history
                if timestamp > now - FIVE_MINUTE_WINDOW
            ]
            history.append(now)
            self.store.put(
                "rate_limit",
                "eastmoney",
                {"last_call": now, "history": history},
            )
            yield

    @staticmethod
    def _window_waits(
        history: list[float], now: float, window: float, limit: int
    ) -> list[float]:
        recent = [timestamp for timestamp in history if timestamp > now - window]
        if len(recent) < limit:
            return []
        expire_index = len(recent) - limit
        return [recent[expire_index] + window - now + random.uniform(0, 1)]
