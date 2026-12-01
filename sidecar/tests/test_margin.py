"""Margin summary: broker fields passed through, derived ratios computed.

Run with ``pytest sidecar/tests`` or directly: ``python3 sidecar/tests/test_margin.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from margin import margin_summary  # noqa: E402


def test_cash_account_has_no_margin_in_use():
    m = margin_summary(
        {
            "total_assets": 10_000.0,
            "cash": 2_000.0,
            "long_mv": 8_000.0,
            "short_mv": 0.0,
            "initial_margin": 4_000.0,
            "maintenance_margin": 2_500.0,
            "interest_charged_amount": 0.0,
            "risk_level": "SAFE",
            "risk_status": "LEVEL1",
            "currency": "USD",
        }
    )
    assert m["using_margin"] is False
    assert m["borrowed"] == 0.0
    assert m["derived"]["excess_liquidity"] == 7_500.0
    assert m["derived"]["cushion_pct"] == 75.0
    assert m["derived"]["leverage"] == 0.8
    assert m["risk_level"] == "SAFE"


def test_negative_cash_counts_as_borrowed():
    m = margin_summary(
        {"total_assets": 10_000.0, "cash": -3_000.0, "long_mv": 13_000.0, "short_mv": 0.0}
    )
    assert m["borrowed"] == 3_000.0
    assert m["using_margin"] is True
    assert m["derived"]["leverage"] == 1.3


def test_debt_field_wins_over_cash():
    m = margin_summary({"total_assets": 10_000.0, "cash": -3_000.0, "interest_charged_amount": 2_900.0})
    assert m["borrowed"] == 2_900.0


def test_shorts_count_toward_gross_exposure():
    m = margin_summary({"total_assets": 10_000.0, "cash": 15_000.0, "long_mv": 0.0, "short_mv": -5_000.0})
    assert m["derived"]["gross_exposure"] == 5_000.0
    assert m["using_margin"] is True


def test_na_fields_are_null_not_zero():
    m = margin_summary(
        {"total_assets": "N/A", "maintenance_margin": "N/A", "risk_level": "N/A", "risk_status": "N/A"}
    )
    assert m["equity"] is None
    assert m["risk_level"] is None
    assert m["derived"]["excess_liquidity"] is None
    assert m["derived"]["cushion_pct"] is None
    assert m["derived"]["leverage"] is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
