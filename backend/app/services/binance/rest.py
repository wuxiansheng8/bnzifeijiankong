import httpx
import hashlib
import hmac
import time
from typing import Dict, Any, Optional
from loguru import logger


class BinanceAPIError(Exception):
    """Structured error raised when Binance REST API returns a 4xx/5xx JSON error."""

    def __init__(self, status_code: int, code: Optional[int], msg: str, url: str = ""):
        self.status_code = status_code
        self.code = code
        self.msg = msg
        self.url = url
        detail = f"Binance API error ({code}): {msg}" if code is not None else f"HTTP {status_code}: {msg}"
        super().__init__(detail)

    @property
    def is_unknown_outcome(self) -> bool:
        """
        Per official Binance Futures docs, these responses mean execution status is UNKNOWN
        (order may have succeeded) and MUST NOT be treated as a definite rejection:
        - HTTP 503 with 'Unknown error' (distinct from 'Service Unavailable')
        - Error code -1006 (UNEXPECTED_RESP) or -1007 (TIMEOUT)
        """
        if self.code in (-1006, -1007):
            return True
        if self.status_code == 503 and "unknown error" in (self.msg or "").lower():
            return True
        return False


class BinanceRESTClient:
    """
    Async HTTP client for Binance Futures API with signature support.
    Monitors X-MBX-USED-WEIGHT-1M and handles clock alignment.
    """
    
    BASE_URL = "https://fapi.binance.com"
    SAPI_URL = "https://api.binance.com"
    
    def __init__(self, api_key: str = None, api_secret: str = None):
        self.api_key = api_key
        self.api_secret = api_secret
        self.client = httpx.AsyncClient(timeout=10.0)
        self.server_time_offset = 0  # milliseconds
    
    async def align_clock(self):
        """
        Align local clock with Binance server time.
        Warn if offset > 1000ms and auto-compensate in signatures.
        """
        try:
            response = await self.client.get(f"{self.BASE_URL}/fapi/v1/time")
            response.raise_for_status()
            data = response.json()
            
            server_time = data["serverTime"]
            local_time = int(time.time() * 1000)
            self.server_time_offset = server_time - local_time
            
            if abs(self.server_time_offset) > 1000:
                logger.warning(f"Clock offset: {self.server_time_offset}ms (>1s), auto-compensating")
            else:
                logger.info(f"Clock aligned, offset: {self.server_time_offset}ms")
        
        except Exception as e:
            logger.error(f"Failed to align clock: {e}")
    
    def _sign(self, params: dict) -> dict:
        """Generate signed parameters with timestamp (returns a fresh dict)."""
        signed_params = dict(params)
        # Add timestamp with offset compensation
        signed_params["timestamp"] = int(time.time() * 1000) + self.server_time_offset
        
        # Build query string
        query_string = "&".join(f"{k}={v}" for k, v in signed_params.items())
        
        # Generate signature
        signature = hmac.new(
            self.api_secret.encode(),
            query_string.encode(),
            hashlib.sha256
        ).hexdigest()
        
        signed_params["signature"] = signature
        return signed_params
    
    async def _request(self, method: str, url: str, params: dict = None,
                      signed: bool = False, sapi: bool = False) -> Any:
        """
        Make HTTP request with optional signature.
        Monitor X-MBX-USED-WEIGHT-1M header and parse Binance JSON error codes.
        """
        params = dict(params) if params else {}
        
        headers = {}
        if self.api_key:
            headers["X-MBX-APIKEY"] = self.api_key
        
        if signed:
            params = self._sign(params)
        
        base_url = self.SAPI_URL if sapi else self.BASE_URL
        full_url = f"{base_url}{url}"
        
        response = await self.client.request(method, full_url, params=params, headers=headers)
        
        # Monitor weight usage (warn only, no auto-throttling per lead directive)
        weight_used = response.headers.get("X-MBX-USED-WEIGHT-1M")
        if weight_used and int(weight_used) > 1800:
            logger.warning(f"High API weight usage: {weight_used}/2400 (warning only, no auto-throttling)")
        
        if response.status_code >= 400:
            err_code = None
            err_msg = response.text
            try:
                body = response.json()
                if isinstance(body, dict) and ("code" in body or "msg" in body):
                    err_code = body.get("code")
                    err_msg = str(body.get("msg") or response.text)
            except Exception:
                pass
            raise BinanceAPIError(response.status_code, err_code, err_msg, url=url)
        return response.json()
    
    async def get(self, url: str, params: dict = None, signed: bool = False,
                  sapi: bool = False) -> Any:
        """GET request"""
        return await self._request("GET", url, params, signed, sapi)

    async def post(self, url: str, params: dict = None, signed: bool = False,
                   sapi: bool = False) -> Any:
        """POST request"""
        return await self._request("POST", url, params, signed, sapi)

    async def put(self, url: str, params: dict = None, signed: bool = False,
                  sapi: bool = False) -> Any:
        """PUT request"""
        return await self._request("PUT", url, params, signed, sapi)

    async def delete(self, url: str, params: dict = None, signed: bool = False,
                     sapi: bool = False) -> Any:
        """DELETE request"""
        return await self._request("DELETE", url, params, signed, sapi)
    
    # Specific endpoints
    
    async def get_exchange_info(self) -> dict:
        """Get exchange info (USDT perpetual contracts)"""
        return await self.get("/fapi/v1/exchangeInfo")
    
    async def get_funding_info(self) -> dict:
        """Get funding info (adjusted contracts only)"""
        return await self.get("/fapi/v1/fundingInfo")
    
    async def get_premium_index(self) -> list:
        """Get all premium index (funding rates)"""
        return await self.get("/fapi/v1/premiumIndex")

    async def get_futures_klines(self, symbol: str, interval: str = "1h", limit: int = 48) -> list:
        """
        Get USD-M Futures klines (public).
        Weight by limit: [1,100) -> 1; [100,500) -> 2; [500,1000] -> 5; >1000 -> 10.
        """
        return await self.get(
            "/fapi/v1/klines",
            {"symbol": symbol.upper(), "interval": interval, "limit": limit},
        )

    async def get_spot_klines(self, symbol: str, interval: str = "1h", limit: int = 48) -> list:
        """Get Spot klines via api.binance.com host (public, flat Weight: 2)."""
        return await self.get(
            "/api/v3/klines",
            {"symbol": symbol.upper(), "interval": interval, "limit": limit},
            sapi=True,  # Routes to https://api.binance.com (shared host for /api/v3 and /sapi/v1)
        )

    async def create_listen_key(self) -> dict:
        """Create a USD-M Futures User Data Stream listenKey (USER_STREAM, Weight: 1, no signature)."""
        return await self.post("/fapi/v1/listenKey", signed=False)

    async def keepalive_listen_key(self) -> dict:
        """Extend USD-M Futures User Data Stream listenKey validity by 60 minutes (Weight: 1)."""
        return await self.put("/fapi/v1/listenKey", signed=False)

    async def delete_listen_key(self) -> dict:
        """Close USD-M Futures User Data Stream listenKey (Weight: 1)."""
        return await self.delete("/fapi/v1/listenKey", signed=False)
    
    async def get_position_risk(self, symbol: Optional[str] = None) -> list:
        """Get position risk (requires signature)"""
        params = {"symbol": symbol} if symbol else None
        return await self.get("/fapi/v3/positionRisk", params, signed=True)
    
    async def get_account(self) -> dict:
        """Get account information (requires signature)"""
        return await self.get("/fapi/v3/account", signed=True)
    
    async def place_order(self, params: dict) -> dict:
        """Place a USD-M Futures order (POST /fapi/v1/order)."""
        return await self.post("/fapi/v1/order", params, signed=True)

    async def cancel_all_open_orders(self, symbol: str) -> dict:
        """Cancel all standard open orders for a symbol (DELETE /fapi/v1/allOpenOrders)."""
        return await self.delete("/fapi/v1/allOpenOrders", {"symbol": symbol}, signed=True)

    async def cancel_all_algo_open_orders(self, symbol: str) -> dict:
        """Cancel all conditional/algo open orders (STOP_MARKET, TAKE_PROFIT_MARKET, etc.) via DELETE /fapi/v1/algoOpenOrders."""
        return await self.delete("/fapi/v1/algoOpenOrders", {"symbol": symbol}, signed=True)

    async def get_open_orders(self, symbol: Optional[str] = None) -> list:
        """Query current open standard orders (Weight: 1 with symbol, 40 without symbol)."""
        params = {"symbol": symbol} if symbol else None
        return await self.get("/fapi/v1/openOrders", params, signed=True)

    async def get_open_algo_orders(self, symbol: Optional[str] = None) -> list:
        """Query current open conditional/algo orders (Weight: 1 with symbol, 40 without symbol)."""
        params = {"symbol": symbol} if symbol else None
        return await self.get("/fapi/v1/openAlgoOrders", params, signed=True)

    async def get_order(
        self,
        symbol: str,
        order_id: Optional[int] = None,
        orig_client_order_id: Optional[str] = None,
    ) -> dict:
        """Query a single standard order status by orderId or origClientOrderId (Weight: 1)."""
        params: Dict[str, Any] = {"symbol": symbol}
        if order_id is not None:
            params["orderId"] = order_id
        if orig_client_order_id is not None:
            params["origClientOrderId"] = orig_client_order_id
        return await self.get("/fapi/v1/order", params, signed=True)

    async def cancel_order(self, symbol: str, order_id: int) -> dict:
        """Cancel a single standard order (DELETE /fapi/v1/order, Weight: 1)."""
        return await self.delete("/fapi/v1/order", {"symbol": symbol, "orderId": order_id}, signed=True)

    async def cancel_algo_order(self, algo_id: int, symbol: Optional[str] = None) -> dict:
        """Cancel a single conditional/algo order (DELETE /fapi/v1/algoOrder, Weight: 1)."""
        params: Dict[str, Any] = {"algoId": algo_id}
        if symbol:
            params["symbol"] = symbol
        return await self.delete("/fapi/v1/algoOrder", params, signed=True)
    
    async def get_user_trades(
        self,
        symbol: str,
        start_time: Optional[int] = None,
        limit: int = 200,
        from_id: Optional[int] = None,
    ) -> list:
        """
        Get account trade history (Weight: 5, requires signature).
        When start_time and from_id are omitted, Binance returns the most recent `limit` trades.
        """
        params: Dict[str, Any] = {"symbol": symbol, "limit": limit}
        if start_time is not None:
            params["startTime"] = start_time
        if from_id is not None:
            params["fromId"] = from_id
        
        return await self.get("/fapi/v1/userTrades", params, signed=True)
    
    async def get_api_restrictions(self) -> dict:
        """Get API key restrictions (SAPI endpoint)"""
        return await self.get("/sapi/v1/account/apiRestrictions", signed=True, sapi=True)
    
    async def close(self):
        """Close HTTP client"""
        await self.client.aclose()
