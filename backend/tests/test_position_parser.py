"""
Unit tests for Binance /fapi/v3/positionRisk parsing (margin_type, leverage, isolated margin).
"""

from app.services.binance.parser import parse_position_risk


def test_parse_v3_isolated_position_infers_margin_type_and_leverage():
    """Binance /fapi/v3/positionRisk omits marginType and leverage; parser must derive them accurately."""
    v3_payload = [
        {
            "symbol": "PHAROSUSDT",
            "positionSide": "BOTH",
            "positionAmt": "-279",
            "entryPrice": "0.8921",
            "markPrice": "0.8664578",
            "unRealizedProfit": "6.50",
            "liquidationPrice": "1.0453545",
            "isolatedMargin": "50.04",
            "notional": "-242.40",
            "isolatedWallet": "43.54",
            "initialMargin": "48.48",
            "positionInitialMargin": "48.48",
        }
    ]

    parsed = parse_position_risk(v3_payload)
    assert len(parsed) == 1
    p = parsed[0]
    assert p["margin_type"] == "isolated"
    assert p["leverage"] == 5.0
    assert p["isolated_wallet"] == 50.04


def test_parse_v3_cross_position_infers_cross_and_leverage():
    v3_payload = [
        {
            "symbol": "BTCUSDT",
            "positionSide": "LONG",
            "positionAmt": "0.01",
            "entryPrice": "90000",
            "markPrice": "91000",
            "unRealizedProfit": "10",
            "liquidationPrice": "50000",
            "isolatedMargin": "0",
            "notional": "910",
            "isolatedWallet": "0",
            "positionInitialMargin": "91",
        }
    ]

    parsed = parse_position_risk(v3_payload)
    assert len(parsed) == 1
    p = parsed[0]
    assert p["margin_type"] == "cross"
    assert p["leverage"] == 10.0
    assert p["isolated_wallet"] == 0.0
