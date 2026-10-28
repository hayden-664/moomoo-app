"""Thin, read-only wrapper around the moomoo Python SDK.

Design notes
------------
* The SDK contexts are expensive to build and hold a TCP connection to OpenD,
  so they are created once and reused for the process lifetime.
* Every SDK call returns ``(ret_code, payload)``. ``payload`` is a DataFrame on
  success and an error string on failure. ``_unwrap`` normalises that into
  either a list-of-dicts or a raised ``MoomooError``.
* Nothing here can place, modify or cancel an order. ``assert_read_only`` is
  executed at import time and fails the process if a write-capable method ever
  gets referenced from this module.
"""

from __future__ import annotations

import datetime as dt
import logging
import socket
import threading
import time
from typing import Any, Iterable

import moomoo as mm
import pandas as pd

from config import (
    ACC_ID,
    ACC_INDEX,
    CURRENCY,
    OPEND_HOST,
    OPEND_PORT,
    SECURITY_FIRM,
    TRD_ENV,
    TRD_MARKET,
)

log = logging.getLogger(__name__)

# The SDK logs every connect/disconnect at INFO to the root logger, which
# drowns the sidecar's own output. Keep its warnings, drop the chatter.
logging.getLogger("moomoo").setLevel(logging.WARNING)


def _acc_kwargs() -> dict:
    """Account selector shared by every trade-context read.

    ``acc_id`` wins when set; the SDK ignores ``acc_index`` in that case.
    """
    return {"acc_id": ACC_ID} if ACC_ID else {"acc_index": ACC_INDEX}


class MoomooError(RuntimeError):
    """An SDK call returned a non-OK return code."""


class OpendUnreachable(MoomooError):
    """OpenD is not accepting connections on its configured port."""


def opend_reachable(timeout: float = 1.5) -> bool:
    """Fail-fast TCP probe.

    The SDK retries a refused connection every 6s forever and blocks the
    calling thread while it does, so every entry point probes the port first
    and raises instead of hanging when OpenD is not up.
    """
    try:
        with socket.create_connection((OPEND_HOST, OPEND_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def require_opend() -> None:
    if not opend_reachable():
        raise OpendUnreachable(
            f"OpenD is not listening on {OPEND_HOST}:{OPEND_PORT}. "
            "Start OpenD and log in, then retry."
        )


# Methods that can move money or create orders. This module must never call
# them; the guard below turns an accidental future edit into a startup crash
# rather than a live trade.
_FORBIDDEN = (
    "place_order",
    "modify_order",
    "cancel_all_order",
    "unlock_trade",
)


def assert_read_only() -> None:
    source = __file__
    with open(source, "r", encoding="utf-8") as fh:
        body = fh.read()
    # Only inspect executable lines so the docstring/tuple above don't trip it.
    code_lines = [
        ln
        for ln in body.splitlines()
        if not ln.strip().startswith("#") and "_FORBIDDEN" not in ln
    ]
    code = "\n".join(code_lines)
    for name in _FORBIDDEN:
        if f".{name}(" in code:
            raise RuntimeError(
                f"read-only violation: {source} references trade method {name!r}"
            )


class MoomooClient:
    """Lazily-connected, thread-safe holder for the two SDK contexts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._quote: mm.OpenQuoteContext | None = None
        self._trade: mm.OpenSecTradeContext | None = None
        # chunk start -> (fetched at, chunk end as queried, rows)
        self._history_cache: dict[dt.date, tuple[float, dt.date, list[dict]]] = {}
        self._history_lock = threading.Lock()
        self._history_backoff_until = 0.0
        self._read_cache: dict[str, tuple[float, Any]] = {}
        self._fx_cache: dict[tuple, tuple[float, dict[str, float]]] = {}

    # -- connection ---------------------------------------------------------
    @property
    def quote(self) -> mm.OpenQuoteContext:
        with self._lock:
            if self._quote is None:
                require_opend()
                log.info("opening quote context -> %s:%s", OPEND_HOST, OPEND_PORT)
                self._quote = mm.OpenQuoteContext(host=OPEND_HOST, port=OPEND_PORT)
            return self._quote

    @property
    def trade(self) -> mm.OpenSecTradeContext:
        with self._lock:
            if self._trade is None:
                require_opend()
                log.info("opening trade context -> %s:%s", OPEND_HOST, OPEND_PORT)
                self._trade = mm.OpenSecTradeContext(
                    filter_trdmarket=getattr(mm.TrdMarket, TRD_MARKET),
                    host=OPEND_HOST,
                    port=OPEND_PORT,
                    security_firm=getattr(mm.SecurityFirm, SECURITY_FIRM),
                )
            return self._trade

    def close(self) -> None:
        with self._lock:
            for ctx in (self._quote, self._trade):
                if ctx is not None:
                    try:
                        ctx.close()
                    except Exception:  # noqa: BLE001 - best effort on shutdown
                        log.warning("error closing context", exc_info=True)
            self._quote = None
            self._trade = None

    # -- helpers ------------------------------------------------------------
    @staticmethod
    def _unwrap(result: tuple[int, Any], what: str) -> list[dict]:
        ret, payload = result
        if ret != mm.RET_OK:
            raise MoomooError(f"{what} failed: {payload}")
        if isinstance(payload, pd.DataFrame):
            # NaN is not valid JSON; None round-trips cleanly to null.
            return payload.replace({float("nan"): None}).to_dict(orient="records")
        return payload

    # -- reads --------------------------------------------------------------
    def user_info(self) -> dict:
        """Quote entitlements. Option chains fail with a permission error when
        the matching *_option_qot_right is NO, which is a subscription state
        rather than anything the code can work around."""
        # Unlike most calls, get_user_info yields a plain dict rather than a
        # DataFrame, so it can come back either shape depending on SDK version.
        rows = self._unwrap(self.quote.get_user_info(), "get_user_info")
        if isinstance(rows, dict):
            return rows
        return rows[0] if rows else {}

    def account_list(self) -> list[dict]:
        """All sub-accounts visible to this OpenD session.

        Used to discover the correct MOOMOO_SECURITY_FIRM / MOOMOO_ACC_INDEX
        rather than guessing which moomoo entity the account sits under.
        """
        return self._unwrap(self.trade.get_acc_list(), "get_acc_list")

    # position_list_query and accinfo_query are rate-limited to 10 calls per 30
    # seconds, the same as deal history. The dashboard polls, and switching the
    # P&L range refetches, so a short TTL collapses bursts into one call and the
    # last good value is served if the limit is tripped anyway. Without this a
    # few quick clicks blank the whole dashboard.
    _READ_TTL = 5.0

    def _cached_read(self, key: str, fetch, ttl: float | None = None):
        now = time.monotonic()
        hit = self._read_cache.get(key)
        if hit and now - hit[0] < (self._READ_TTL if ttl is None else ttl):
            return hit[1]
        try:
            value = fetch()
        except MoomooError:
            if hit:
                log.warning("%s failed; serving cached result", key)
                return hit[1]
            raise
        self._read_cache[key] = (now, value)
        return value

    def account_info(self, currency: str | None = None) -> dict:
        """Balances, converted by the broker into *currency* (default CURRENCY).

        Cached per currency: asking for a second one is a second call against
        the same 10-per-30s budget, so it must not share a slot with the first.
        """
        ccy = (currency or CURRENCY).upper()
        return self._cached_read(f"account_info:{ccy}", lambda: self._account_info(ccy))

    def _account_info(self, currency: str) -> dict:
        rows = self._unwrap(
            self.trade.accinfo_query(
                trd_env=TRD_ENV,
                **_acc_kwargs(),
                refresh_cache=True,
                currency=currency,
            ),
            f"accinfo_query({currency})",
        )
        return rows[0] if rows else {}

    # FX rates move slowly, and accinfo_query shares the 10-per-30s budget with
    # the dashboard's own polling. A minute of staleness is invisible on a P&L
    # figure and keeps the extra per-currency call well clear of the limit.
    _FX_TTL = 60.0

    def fx_rates(self, base: str, currencies: Iterable[str]) -> dict[str, float]:
        """Value of one unit of each currency in *base*, per the broker itself.

        ``accinfo_query`` converts the whole account into whichever currency it
        is asked for, so the ratio of the same ``total_assets`` in two
        currencies *is* the rate moomoo is using -- its live conversion rate,
        read directly rather than inferred.

        This is the reason to prefer it over
        ``currency.account_breakdown``'s ``implied_fx``: that one solves one
        equation from a single payload and therefore only works when exactly
        one foreign currency holds a balance. This works for any currency the
        SDK supports, including ones the account holds nothing in.

        OpenD has no forex quote feed to ask instead -- the FX market returns
        "Unsupported quote market" and there is no entitlement for it.
        """
        wanted = tuple(sorted({c.upper() for c in currencies} - {base.upper()}))
        if not wanted:
            return {}
        key = (base.upper(), wanted)
        now = time.monotonic()
        hit = self._fx_cache.get(key)
        if hit and now - hit[0] < self._FX_TTL:
            return hit[1]
        try:
            rates = self._fx_rates(base.upper(), wanted)
        except MoomooError:
            if hit:
                log.warning("FX rate fetch failed; serving cached rates")
                return hit[1]
            raise
        self._fx_cache[key] = (now, rates)
        return rates

    def _fx_rates(self, base: str, currencies: tuple[str, ...]) -> dict[str, float]:
        def total(ccy: str) -> float:
            try:
                return float(self.account_info(ccy).get("total_assets") or 0.0)
            except (TypeError, ValueError):
                return 0.0

        base_total = total(base)
        if not base_total:
            # An empty account gives no ratio to read a rate out of. Report
            # nothing rather than a rate of zero.
            return {}
        out: dict[str, float] = {}
        for ccy in currencies:
            # The SDK rejects a currency it does not know, and a zero total
            # would divide by zero; skip both rather than raising.
            if not hasattr(mm.Currency, ccy):
                log.warning("no SDK Currency for %s; leaving it unconverted", ccy)
                continue
            foreign_total = total(ccy)
            if foreign_total:
                out[ccy] = base_total / foreign_total
        return out

    def positions(self) -> list[dict]:
        return self._cached_read("positions", self._positions)

    def _positions(self) -> list[dict]:
        return self._unwrap(
            self.trade.position_list_query(
                trd_env=TRD_ENV,
                **_acc_kwargs(),
                refresh_cache=True,
                currency=CURRENCY,
            ),
            "position_list_query",
        )

    # Deal history is rate-limited to 10 calls per 30s, and the P&L lookback
    # needs six of them (five years in 360-day chunks). Caching the whole
    # window as one entry meant every refresh -- and every sidecar restart --
    # spent all six at once; with /pnl and /dividends both asking, that trips
    # the limit, and a failure with nothing cached yet used to reach /pnl as an
    # empty history: closed P&L silently gone, realized showing only the
    # broker's figure for positions still held.
    #
    # So the window is fetched in chunks aligned to a fixed epoch rather than
    # to the requested start, and each chunk is cached on its own. A chunk
    # wholly in the past cannot gain new fills, so it is kept for a day; only
    # the chunk containing today is refreshed on the short TTL. A steady-state
    # refresh is one call instead of six.
    _HISTORY_TTL = 300.0
    _PAST_HISTORY_TTL = 86_400.0
    # After any failure, stop calling for this long. Retrying on every poll is
    # what kept the 10-per-30s budget exhausted once it had been tripped.
    _HISTORY_BACKOFF = 30.0
    # A chunk only counts as past once it ended this many days ago: create_time
    # is market-local, so a US evening fill is still dated "yesterday" here.
    _PAST_MARGIN_DAYS = 2

    # The API rejects any window wider than 360 days. Chunks span
    # [anchor, anchor + 359] inclusive.
    _MAX_WINDOW_DAYS = 359
    _CHUNK_EPOCH = dt.date(2000, 1, 1)

    def deal_history(self, start: str, end: str) -> list[dict]:
        start_d = dt.date.fromisoformat(start)
        end_d = dt.date.fromisoformat(end)
        today = dt.date.today()
        span = self._MAX_WINDOW_DAYS + 1
        anchor = self._CHUNK_EPOCH + dt.timedelta(
            days=(start_d - self._CHUNK_EPOCH).days // span * span
        )
        out: list[dict] = []
        seen: set = set()
        # One fetch at a time: /pnl and /dividends ask concurrently, and the
        # second should find the first's result in the cache, not spend a
        # second set of calls on the same chunks.
        with self._history_lock:
            while anchor <= end_d:
                chunk_end = anchor + dt.timedelta(days=self._MAX_WINDOW_DAYS)
                past = chunk_end < today - dt.timedelta(days=self._PAST_MARGIN_DAYS)
                rows = self._history_chunk(
                    anchor,
                    chunk_end if past else min(chunk_end, today),
                    self._PAST_HISTORY_TTL if past else self._HISTORY_TTL,
                )
                # Chunks are fetched whole and cut to the requested window
                # here. Boundaries are inclusive on both ends, so a deal can
                # still arrive twice; dedupe on deal_id before the P&L maths.
                for r in rows:
                    day = str(r.get("create_time") or "")[:10]
                    if day and not (start <= day <= end):
                        continue
                    key = r.get("deal_id") or (
                        r.get("code"), r.get("create_time"), r.get("qty"), r.get("price")
                    )
                    if key not in seen:
                        seen.add(key)
                        out.append(r)
                anchor = chunk_end + dt.timedelta(days=1)
        return out

    def _history_chunk(self, start: dt.date, end: dt.date, ttl: float) -> list[dict]:
        now = time.monotonic()
        hit = self._history_cache.get(start)
        # The live chunk's end moves with the date; a hit for an older end is
        # still a good fallback, just not fresh.
        fresh = hit and hit[1] == end and now - hit[0] < ttl
        if fresh:
            return hit[2]
        if now < self._history_backoff_until:
            if hit:
                return hit[2]
            raise MoomooError(
                f"history_deal_list_query({start}..{end}) skipped: backing off "
                f"{self._history_backoff_until - now:.0f}s after a failed call"
            )
        try:
            rows = self._unwrap(
                self.trade.history_deal_list_query(
                    start=start.isoformat(),
                    end=end.isoformat(),
                    trd_env=TRD_ENV,
                    **_acc_kwargs(),
                ),
                f"history_deal_list_query({start}..{end})",
            )
        except MoomooError:
            self._history_backoff_until = now + self._HISTORY_BACKOFF
            if hit:
                log.warning("deal history %s..%s failed; serving cached result", start, end)
                return hit[2]
            raise
        self._history_cache[start] = (now, end, rows)
        return rows

    def option_chain(self, code: str, start: str, end: str, **kwargs) -> list[dict]:
        return self._unwrap(
            self.quote.get_option_chain(code=code, start=start, end=end, **kwargs),
            f"get_option_chain({code})",
        )

    def snapshot(self, codes: list[str]) -> list[dict]:
        """Snapshot in batches; OpenD caps a single request at 400 codes."""
        out: list[dict] = []
        for i in range(0, len(codes), 400):
            out.extend(
                self._unwrap(
                    self.quote.get_market_snapshot(codes[i : i + 400]),
                    "get_market_snapshot",
                )
            )
        return out


    # -- research reads -----------------------------------------------------
    # These describe securities the account does not hold, so nothing here is
    # position-derived and none of it needs the trade context. Research data
    # changes far more slowly than a quote, so it is cached for longer than the
    # 5s account reads -- these calls share the same 10-per-30s budget.
    _RESEARCH_TTL = 900.0

    @staticmethod
    def _unwrap_any(result: tuple[int, Any], what: str) -> Any:
        """``_unwrap`` for the research calls, whose payload shape varies.

        Most return a DataFrame, some a plain dict, and the ranked/paged ones
        an ``(all_count, DataFrame)`` tuple. Normalising here keeps every
        caller in ``research.py`` free of shape checks.

        The result tuple itself is not a fixed width either: ``get_economic_
        calendar`` appends its paging cursor, so only the first two slots can
        be relied on. Trailing cursors are dropped -- every caller here asks
        for a window small enough to fit one page.
        """
        ret, payload = result[0], result[1]
        if ret != mm.RET_OK:
            raise MoomooError(f"{what} failed: {payload}")
        if isinstance(payload, tuple) and len(payload) == 2 and isinstance(payload[1], pd.DataFrame):
            count, frame = payload
            return {
                "total": count,
                "rows": frame.replace({float("nan"): None}).to_dict(orient="records"),
            }
        if isinstance(payload, pd.DataFrame):
            return payload.replace({float("nan"): None}).to_dict(orient="records")
        return payload

    def research(self, what: str, call, ttl: float | None = None) -> Any:
        """Run a quote-context research call, cached and fail-fast on OpenD.

        ``call`` receives the quote context. Every research entry point goes
        through here so that none of them can bypass ``require_opend`` and
        block the thread for as long as OpenD stays down.
        """
        def fetch():
            require_opend()
            return self._unwrap_any(call(self.quote), what)

        return self._cached_read(
            f"research:{what}", fetch, self._RESEARCH_TTL if ttl is None else ttl
        )

    def stock_filter(
        self, market: str, filters: list, begin: int, num: int, plate: str | None = None
    ) -> dict:
        """``get_stock_filter``, whose payload is a 3-tuple of its own.

        Results are ``FilterStockData`` objects that stash values in
        ``__dict__`` -- keyed by plain strings for simple fields but by tuples
        for the accumulate/financial ones (field, days) / (field, quarter).
        Those tuple keys are not JSON-serialisable, so they are flattened.
        """
        require_opend()
        ret, payload = self.quote.get_stock_filter(
            market=market, filter_list=filters, plate_code=plate, begin=begin, num=num
        )
        if ret != mm.RET_OK:
            raise MoomooError(f"get_stock_filter failed: {payload}")
        last_page, all_count, rows = payload
        return {
            "total": all_count,
            "last_page": last_page,
            "rows": [
                {
                    ("_".join(str(p) for p in k) if isinstance(k, tuple) else k): v
                    for k, v in row.__dict__.items()
                    if v is not None
                }
                for row in rows
            ],
        }

    # -- market data --------------------------------------------------------
    @staticmethod
    def _unwrap_paged(result: tuple, what: str) -> tuple[list[dict], Any]:
        """``request_history_kline`` returns (ret, data, page_req_key).

        Every other SDK call in this module returns a 2-tuple, so ``_unwrap``
        raises on unpack here. Keep the two shapes separate rather than making
        ``_unwrap`` guess.
        """
        ret, payload, page_key = result
        if ret != mm.RET_OK:
            raise MoomooError(f"{what} failed: {payload}")
        rows = payload.replace({float("nan"): None}).to_dict(orient="records")
        return rows, page_key

    def kline_quota(self) -> dict:
        """Remaining historical-kline pulls.

        The charge is per symbol per period, not per call: a code already in
        ``detail_list`` can be re-pulled for free. That is what makes a full
        re-fetch cheaper than incremental appends (see klines.py).
        """
        ret, payload = self.quote.get_history_kl_quota(get_detail=True)
        if ret != mm.RET_OK:
            raise MoomooError(f"get_history_kl_quota failed: {payload}")
        used, remain, detail = payload
        return {
            "used": used,
            "remain": remain,
            "symbols": [d.get("code") for d in detail],
            "detail": detail,
        }

    def subscription_quota(self) -> dict:
        ret, payload = self.quote.query_subscription()
        if ret != mm.RET_OK:
            raise MoomooError(f"query_subscription failed: {payload}")
        return {
            "used": payload.get("total_used"),
            "remain": payload.get("remain"),
            "option_used": payload.get("option_used_quota"),
            "option_remain": payload.get("option_remain_quota"),
        }

    def history_kline(
        self,
        code: str,
        start: str,
        end: str,
        ktype: str = "K_DAY",
        autype: str = "QFQ",
    ) -> list[dict]:
        """Full page-walk of historical bars.

        ``max_count`` caps a single response, so a multi-year daily pull comes
        back in pages keyed by ``page_req_key``. Loop until the key is None or
        no rows come back, otherwise long windows silently truncate.
        """
        require_opend()
        out: list[dict] = []
        page_key = None
        while True:
            rows, page_key = self._unwrap_paged(
                self.quote.request_history_kline(
                    code,
                    start=start,
                    end=end,
                    ktype=getattr(mm.KLType, ktype),
                    autype=getattr(mm.AuType, autype),
                    max_count=1000,
                    page_req_key=page_key,
                ),
                f"request_history_kline({code}, {ktype})",
            )
            out.extend(rows)
            if not page_key or not rows:
                break
        return out


assert_read_only()
client = MoomooClient()
