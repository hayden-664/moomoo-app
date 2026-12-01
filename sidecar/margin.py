"""Margin position of the account, from a single ``accinfo_query`` payload.

Everything here is read off the payload ``/account`` already fetched, so it
costs no extra call against the 10-per-30s budget.

Broker-reported fields (initial/maintenance/margin-call margin, risk level,
buying power, debt) are passed through untouched. A handful of ratios are
*derived* from them -- excess liquidity, cushion, leverage -- and are carried
under ``derived`` so the UI can label them as this app's arithmetic rather
than moomoo's. All amounts are in the reporting currency the broker converted
the payload into.

This describes the account's state; it does not judge it.
"""

from __future__ import annotations

from currency import num


def _ratio(numer: float | None, denom: float | None) -> float | None:
    if numer is None or denom is None or denom <= 0:
        return None
    return numer / denom


def margin_summary(acct: dict) -> dict:
    equity = num(acct.get("total_assets"))
    cash = num(acct.get("cash"))
    long_mv = num(acct.get("long_mv"))
    short_mv = num(acct.get("short_mv"))
    if long_mv is None and short_mv is None:
        # Older payloads only carry market_val; treat it as all long.
        long_mv = num(acct.get("market_val"))
    initial = num(acct.get("initial_margin"))
    maintenance = num(acct.get("maintenance_margin"))
    margin_call = num(acct.get("margin_call_margin"))
    debt = num(acct.get("interest_charged_amount"))

    gross = None
    if long_mv is not None or short_mv is not None:
        gross = (long_mv or 0.0) + abs(short_mv or 0.0)

    excess = None if equity is None or maintenance is None else equity - maintenance
    # A negative cash balance is money borrowed from the broker, whether or not
    # the debt field is populated.
    borrowed = debt if debt else (-cash if cash is not None and cash < 0 else 0.0)

    def label(v) -> str | None:
        s = str(v).strip().upper() if v is not None else ""
        return None if s in ("", "N/A", "NONE", "NAN") else s

    return {
        "currency": label(acct.get("currency")),
        "risk_level": label(acct.get("risk_level")),
        "risk_status": label(acct.get("risk_status")),
        "equity": equity,
        "cash": cash,
        "borrowed": borrowed,
        "initial_margin": initial,
        "maintenance_margin": maintenance,
        "margin_call_margin": margin_call,
        "buying_power": num(acct.get("power")),
        "short_buying_power": num(acct.get("max_power_short")),
        "net_cash_power": num(acct.get("net_cash_power")),
        "available_funds": num(acct.get("available_funds")),
        "long_mv": long_mv,
        "short_mv": short_mv,
        "using_margin": bool(borrowed and borrowed > 0) or bool(short_mv),
        "derived": {
            "excess_liquidity": excess,
            # Share of equity that could be lost before maintenance is breached.
            "cushion_pct": None if excess is None else _ratio(excess * 100, equity),
            "initial_margin_pct": _ratio(None if initial is None else initial * 100, equity),
            "maintenance_margin_pct": _ratio(
                None if maintenance is None else maintenance * 100, equity
            ),
            "leverage": _ratio(gross, equity),
            "gross_exposure": gross,
        },
    }
