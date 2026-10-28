"""Deal history must survive moomoo's 10-per-30s rate limit.

The P&L lookback needs six calls (five years in 360-day chunks). It used to be
cached as one entry, so every refresh and every restart spent all six at once,
and a failure with nothing cached reached /pnl as an empty history: closed P&L
silently vanished and realized collapsed to the broker's held-position figure.
Every failed poll then retried immediately, keeping the budget exhausted.

Run with ``pytest sidecar/tests`` or directly:
``python3 sidecar/tests/test_deal_history_cache.py``.
"""

from __future__ import annotations

import datetime as dt
import sys
import time as _real_time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import moomoo as mm  # noqa: E402
import pandas as pd  # noqa: E402

import moomoo_client  # noqa: E402
from moomoo_client import MoomooClient, MoomooError  # noqa: E402

RATE_LIMITED = (
    "Get Historical Executed Trades request failed due to high frequency. "
    "Maximum 10 times per 30 seconds."
)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str):
        # Stands in for the module-level `time`; everything else is real.
        return getattr(_real_time, name)


class FakeTrade:
    """history_deal_list_query over a fixed set of deals, with scripted failures."""

    def __init__(self, deals: list[dict]) -> None:
        self.deals = deals
        self.calls: list[tuple[str, str]] = []
        self.fail_from_call: int | None = None

    def history_deal_list_query(self, start: str, end: str, **_kw):
        self.calls.append((start, end))
        if self.fail_from_call is not None and len(self.calls) >= self.fail_from_call:
            return mm.RET_ERROR, RATE_LIMITED
        assert (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days <= 359
        rows = [d for d in self.deals if start <= d["create_time"][:10] <= end]
        return mm.RET_OK, pd.DataFrame(rows)


class Client(MoomooClient):
    def __init__(self, trade: FakeTrade) -> None:
        super().__init__()
        self._fake = trade

    @property
    def trade(self):  # type: ignore[override]
        return self._fake


def deal(deal_id: int, day: dt.date) -> dict:
    return {
        "deal_id": deal_id,
        "code": "US.MU",
        "qty": 1,
        "price": 100.0,
        "trd_side": "BUY",
        "create_time": f"{day.isoformat()} 10:00:00.000",
    }


TODAY = dt.date.today()
START = (TODAY - dt.timedelta(days=1825)).isoformat()
END = TODAY.isoformat()


def setup(deals: list[dict] | None = None) -> tuple[Client, FakeTrade, Clock]:
    clock = Clock()
    moomoo_client.time = clock  # type: ignore[assignment]
    trade = FakeTrade(deals or [])
    return Client(trade), trade, clock


def test_steady_state_refresh_is_one_call() -> None:
    client, trade, clock = setup()
    client.deal_history(START, END)
    cold = len(trade.calls)
    assert 6 <= cold <= 7, cold

    client.deal_history(START, END)
    assert len(trade.calls) == cold, "a second request inside the TTL must be free"

    clock.now += MoomooClient._HISTORY_TTL + 1
    client.deal_history(START, END)
    assert len(trade.calls) == cold + 1, "only the chunk containing today refreshes"
    assert trade.calls[-1][1] == END


def test_tomorrows_window_reuses_past_chunks() -> None:
    # The requested start moves forward a day every day; aligned chunks mean
    # that does not invalidate everything already fetched.
    client, trade, _ = setup()
    client.deal_history(START, END)
    cold = len(trade.calls)
    later_start = (dt.date.fromisoformat(START) + dt.timedelta(days=1)).isoformat()
    client.deal_history(later_start, END)
    assert len(trade.calls) == cold


def test_rate_limit_backs_off_instead_of_hammering() -> None:
    client, trade, clock = setup()
    trade.fail_from_call = 1
    try:
        client.deal_history(START, END)
    except MoomooError:
        pass
    else:
        raise AssertionError("a cold failure must raise, not return []")
    assert len(trade.calls) == 1

    # Polls during the backoff make no broker calls at all.
    for _ in range(5):
        clock.now += 5
        try:
            client.deal_history(START, END)
        except MoomooError as exc:
            assert "backing off" in str(exc)
    assert len(trade.calls) == 1

    trade.fail_from_call = None
    clock.now += MoomooClient._HISTORY_BACKOFF
    client.deal_history(START, END)
    assert len(trade.calls) > 1


def test_chunks_fetched_before_a_failure_are_kept() -> None:
    client, trade, clock = setup()
    trade.fail_from_call = 4
    try:
        client.deal_history(START, END)
    except MoomooError:
        pass
    assert len(trade.calls) == 4

    trade.fail_from_call = None
    clock.now += MoomooClient._HISTORY_BACKOFF + 1
    client.deal_history(START, END)
    # Only the failed chunk and those after it are asked for again.
    assert len(trade.calls) - 4 == len(set(trade.calls[3:]))
    assert trade.calls[4] == trade.calls[3]
    assert len(trade.calls) < 4 + 6


def test_failure_after_success_serves_cached_rows() -> None:
    recent = TODAY - dt.timedelta(days=3)
    client, trade, clock = setup([deal(1, recent)])
    assert len(client.deal_history(START, END)) == 1

    clock.now += MoomooClient._HISTORY_TTL + 1
    trade.fail_from_call = len(trade.calls) + 1
    rows = client.deal_history(START, END)
    assert [r["deal_id"] for r in rows] == [1]


def test_rows_are_cut_to_the_requested_window_and_deduped() -> None:
    inside = TODAY - dt.timedelta(days=10)
    outside = TODAY - dt.timedelta(days=100)
    d = deal(7, inside)
    client, _, _ = setup([d, d, deal(8, outside)])
    rows = client.deal_history((TODAY - dt.timedelta(days=30)).isoformat(), END)
    assert [r["deal_id"] for r in rows] == [7]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
