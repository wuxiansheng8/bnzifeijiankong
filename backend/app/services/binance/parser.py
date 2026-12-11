from typing import Dict, List


def parse_mark_price_stream(data: dict) -> List[Dict]:
    """
    Parse !markPrice@arr@1s stream data.
    
    CRITICAL: This is the ONLY place where Binance decimal rate (r) 
    is converted to percentage by multiplying ×100.
    
    Example: Binance r=-0.0002 → rate=-0.02%
    """
    if not isinstance(data, list):
        data = [data]
    
    result = []
    for item in data:
        # Binance returns decimal, convert to percentage
        rate_decimal = float(item.get("r", 0))
        rate_percentage = rate_decimal * 100  # ×100 ONLY HERE
        
        funding_time = item.get("T")  # nextFundingTime (milliseconds)
        
        # Validate funding_time is aligned to minute boundary
        if funding_time and funding_time % 60000 != 0:
            raise ValueError(f"Invalid funding_time: {funding_time} (not aligned to minute)")
        
        result.append({
            "symbol": item.get("s"),
            "mark": float(item.get("p", 0)),  # mark price
            "rate": rate_percentage,  # percentage
            "funding_time": funding_time
        })
    
    return result


def parse_premium_index(data: list) -> List[Dict]:
    """
    Parse /fapi/v1/premiumIndex response (REST fallback).
    
    CRITICAL: Convert Binance decimal rate to percentage ×100.
    """
    result = []
    for item in data:
        # Binance returns decimal, convert to percentage
        rate_decimal = float(item.get("lastFundingRate", 0))
        rate_percentage = rate_decimal * 100  # ×100 ONLY HERE
        
        result.append({
            "symbol": item.get("symbol"),
            "mark": float(item.get("markPrice", 0)),
            "rate": rate_percentage,  # percentage
            "funding_time": item.get("nextFundingTime")
        })
    
    return result


def parse_position_risk(data: list) -> List[Dict]:
    """
    Parse /fapi/v3/positionRisk (and legacy v2) response.
    Returns only positions with non-zero amount.

    Note: Binance /fapi/v3/positionRisk removed `marginType` and `leverage` fields,
    and provides `isolatedMargin`, `isolatedWallet`, `positionInitialMargin`, `initialMargin`.
    """
    positions = []
    
    for item in data:
        position_amt = float(item.get("positionAmt", 0))
        
        # Skip zero positions
        if position_amt == 0:
            continue

        notional = float(item.get("notional", 0))
        isolated_wallet = float(item.get("isolatedWallet", 0))
        isolated_margin = float(item.get("isolatedMargin", 0))
        pos_init_margin = float(item.get("positionInitialMargin", 0) or item.get("initialMargin", 0))

        # 1. Margin type: prefer explicit marginType (v2); in v3 infer from isolatedWallet / isolatedMargin
        raw_margin_type = item.get("marginType")
        if raw_margin_type:
            margin_type = str(raw_margin_type).lower()
        elif isolated_wallet > 0 or isolated_margin > 0:
            margin_type = "isolated"
        else:
            margin_type = "cross"

        # 2. Leverage: prefer explicit leverage (v2); in v3 derive accurately from abs(notional) / positionInitialMargin
        raw_leverage = item.get("leverage")
        if raw_leverage is not None and float(raw_leverage) > 0:
            leverage = float(raw_leverage)
        elif pos_init_margin > 0 and abs(notional) > 0:
            leverage = float(max(1, round(abs(notional) / pos_init_margin)))
        else:
            leverage = 1.0

        # 3. Isolated margin display: Binance App shows isolatedMargin (= isolatedWallet + uPnL) for isolated mode
        display_isolated = isolated_margin if isolated_margin > 0 else isolated_wallet
        
        positions.append({
            "symbol": item.get("symbol"),
            "position_side": item.get("positionSide", "BOTH"),
            "position_amt": position_amt,
            "entry_price": float(item.get("entryPrice", 0)),
            "mark_price": float(item.get("markPrice", 0)),
            "liquidation_price": float(item.get("liquidationPrice", 0)) or None,
            "unrealized_pnl": float(item.get("unRealizedProfit", 0)),
            "leverage": leverage,
            "margin_type": margin_type,
            "isolated_wallet": display_isolated,
            "notional": notional
        })
    
    return positions


def parse_account(data: dict) -> Dict:
    """Parse /fapi/v3/account response"""
    return {
        "total_wallet_balance": float(data.get("totalWalletBalance", 0)),
        "total_unrealized_profit": float(data.get("totalUnrealizedProfit", 0)),
        "available_balance": float(data.get("availableBalance", 0)),
        "total_margin_balance": float(data.get("totalMarginBalance", 0))
    }


def parse_user_trades(data: list) -> List[Dict]:
    """Parse /fapi/v1/userTrades response"""
    trades = []
    
    for item in data:
        trades.append({
            "trade_id": int(item.get("id")),
            "symbol": item.get("symbol"),
            "side": item.get("side"),
            "position_side": item.get("positionSide", "BOTH"),
            "price": float(item.get("price", 0)),
            "qty": float(item.get("qty", 0)),
            "quote_qty": float(item.get("quoteQty", 0)),
            "realized_pnl": float(item.get("realizedPnl", 0)),
            "commission": float(item.get("commission", 0)),
            "trade_time": int(item.get("time", 0))
        })
    
    return trades
