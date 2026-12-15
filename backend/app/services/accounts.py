import asyncio
import time
from typing import Dict, Optional, Set
from loguru import logger

from app.db import get_read_conn, execute_write
from app.config import load_settings
from app.repository.accounts_repo import AccountsRepository
from app.repository.positions_repo import PositionsRepository
from app.repository.account_balance_repo import AccountBalanceRepository
from app.repository.settings_repo import SettingsRepository
from app.repository.trades_repo import TradesRepository
from app.services.binance.rest import BinanceRESTClient
from app.services.binance.parser import parse_position_risk, parse_account, parse_user_trades
from app.services.broadcaster import broadcaster
from app.services.position_closer import account_can_trade
from app.security import AESCipher


config = load_settings()


class AccountsSyncService:
    """
    Multi-account sync service:
    - Every 3s: query positionRisk + account for all enabled accounts
    - Update position_latest + account_latest
    - Detect position changes, pull userTrades on change or every 60s
    - Monitor X-MBX-USED-WEIGHT-1M, adjust if >1800
    - Isolate failures per account
    """
    
    def __init__(self):
        self.running = False
        self.cipher = AESCipher(config.MASTER_KEY_PATH)
        self.last_trade_sync: Dict[str, int] = {}  # account_id -> last_sync_ts
        self.prev_positions: Dict[str, Dict[str, float]] = {}  # account_id -> {symbol: position_amt}
        self.changed_symbols: Dict[str, Set[str]] = {}  # account_id -> set of changed symbols
        self.pending_trade_retry: Dict[str, Set[str]] = {}  # account_id -> symbols whose trade sync failed
        self._account_locks: Dict[str, asyncio.Lock] = {}

    def _get_account_lock(self, account_id: str) -> asyncio.Lock:
        lock = self._account_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[account_id] = lock
        return lock
    
    async def sync_account(self, account: dict):
        """Sync single account positions and balance"""
        account_id = account["id"]
        
        client = None
        try:
            # Decrypt credentials
            api_key = self.cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
            api_secret = self.cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])
            
            client = BinanceRESTClient(api_key, api_secret)
            
            # Fetch position risk + account
            position_data = await client.get_position_risk()
            account_data = await client.get_account()
            
            # Parse data
            positions = parse_position_risk(position_data)
            balance = parse_account(account_data)
            
            # Update database via serial write queue
            now = int(time.time() * 1000)
            await execute_write(PositionsRepository.upsert_positions, account_id, positions)
            await execute_write(AccountBalanceRepository.upsert_balance, account_id, balance)
            await execute_write(AccountsRepository.update_sync_status, account_id, now, None)
            
            # Check if positions changed (detect per-(symbol, position_side) changes for Hedge Mode)
            current_positions = {
                (p['symbol'], p.get('position_side', 'BOTH')): p['position_amt'] for p in positions
            }
            prev_positions = self.prev_positions.get(account_id, {})
            
            # Detect changed symbols
            changed_symbols = set()
            for key, amt in current_positions.items():
                if key not in prev_positions or prev_positions[key] != amt:
                    changed_symbols.add(key[0])
            
            # Also track symbols that disappeared
            for key in prev_positions:
                if key not in current_positions:
                    changed_symbols.add(key[0])
            
            self.prev_positions[account_id] = current_positions
            
            # Event-driven trades sync: pull changed symbols + any previously failed retries
            retry_symbols = self.pending_trade_retry.get(account_id, set())
            if changed_symbols:
                self.changed_symbols[account_id] = changed_symbols
                to_sync = list(changed_symbols | retry_symbols)
                failed = await self.sync_trades(client, account_id, to_sync)
                if failed:
                    self.pending_trade_retry[account_id] = failed
                else:
                    self.pending_trade_retry.pop(account_id, None)
                    self.last_trade_sync[account_id] = now
            elif retry_symbols:
                # Retry failed trade syncs even if the last position has already been closed (positions == [])
                failed = await self.sync_trades(client, account_id, list(retry_symbols))
                if failed:
                    self.pending_trade_retry[account_id] = failed
                else:
                    self.pending_trade_retry.pop(account_id, None)
                    self.last_trade_sync[account_id] = now
            # Periodic补刷: every 60s, pull up to 3 most recent changed symbols
            elif now - self.last_trade_sync.get(account_id, 0) > 60000:
                recent_symbols = list(self.changed_symbols.get(account_id, set()))[:3]
                if recent_symbols and positions:
                    failed = await self.sync_trades(client, account_id, recent_symbols)
                    if failed:
                        self.pending_trade_retry[account_id] = failed
                    else:
                        self.last_trade_sync[account_id] = now
            
            logger.debug(f"Account synced: {account['label']} ({len(positions)} positions)")
            
            return True
        
        except Exception as e:
            logger.error(f"Account sync failed: {account['label']} - {e}")
            await execute_write(AccountsRepository.update_sync_status, account_id, None, str(e))
            return False
        finally:
            if client is not None:
                await client.close()
    
    async def sync_trades(self, client: BinanceRESTClient, account_id: str, symbols: list) -> Set[str]:
        """
        Sync user trades for specific symbols only (event-driven).
        Args:
            symbols: list of symbol strings to sync
        Returns:
            Set of symbols that failed to sync and should be retried on a subsequent cycle.
        """
        failed_symbols: Set[str] = set()
        try:
            if not symbols:
                return failed_symbols
            
            all_trades = []
            # Serial processing with small delay to avoid burst.
            # Omit startTime so Binance returns the latest 200 trades (never truncated by old fills).
            for i, symbol in enumerate(symbols):
                try:
                    if i > 0:
                        await asyncio.sleep(0.1)  # 100ms delay between requests
                    
                    trades_data = await client.get_user_trades(symbol, limit=200)
                    trades = parse_user_trades(trades_data)
                    all_trades.extend(trades)
                except Exception as e:
                    failed_symbols.add(symbol)
                    logger.warning(f"Failed to fetch trades for {symbol}: {e}")
            
            if all_trades:
                await execute_write(TradesRepository.bulk_upsert_trades, account_id, all_trades)
                logger.debug(f"Synced {len(all_trades)} trades for {len(symbols)} symbols")
        
        except Exception as e:
            failed_symbols.update(symbols)
            logger.error(f"Trade sync error: {e}")
        return failed_symbols
    
    def _get_sync_interval(self) -> int:
        """Read latest sync_interval_sec from settings (hot-reloadable)"""
        try:
            with get_read_conn(config.DB_PATH) as conn:
                settings = SettingsRepository.get(conn)
                val = int(settings.get("sync_interval_sec", 3)) if settings else 3
                return max(1, val)
        except Exception:
            return 3

    async def broadcast_positions_snapshot(self) -> None:
        """Read latest positions/balances from DB and broadcast over WS with unified updated_at."""
        with get_read_conn(config.DB_PATH) as conn:
            fresh_accounts = AccountsRepository.get_enabled(conn)
            positions = PositionsRepository.get_all_positions(conn)
            balances = AccountBalanceRepository.get_all_balances(conn)

        positions_by_account = {}
        for pos in positions:
            acc_id = pos["account_id"]
            if acc_id not in positions_by_account:
                positions_by_account[acc_id] = []
            positions_by_account[acc_id].append(pos)

        accounts_data = []
        latest_sync = 0
        for acc in fresh_accounts:
            acc_id = acc["id"]
            last_sync = int(acc.get("last_sync_at") or 0)
            if last_sync > latest_sync:
                latest_sync = last_sync
            balance = next((b for b in balances if b["account_id"] == acc_id), {})

            accounts_data.append({
                "id": acc_id,
                "label": acc["label"],
                "last_sync_at": acc.get("last_sync_at"),
                "last_error": acc.get("last_error"),
                "can_trade": account_can_trade(acc.get("permissions")),
                "total_margin_balance": balance.get("total_margin_balance", 0),
                "available_balance": balance.get("available_balance", 0),
                "total_unrealized_profit": balance.get("total_unrealized_profit", 0),
                "positions": positions_by_account.get(acc_id, [])
            })

        await broadcaster.broadcast("positions", {
            "updated_at": latest_sync or int(time.time() * 1000),
            "accounts": accounts_data
        })

    async def sync_now(self, account_id: Optional[str] = None) -> None:
        """On-demand immediate Binance sync (triggered by User Data Stream or manual UI refresh)."""
        with get_read_conn(config.DB_PATH) as conn:
            if account_id:
                acc = AccountsRepository.get_by_id(conn, account_id)
                targets = [acc] if (acc and acc.get("enabled")) else []
            else:
                targets = AccountsRepository.get_enabled(conn)
        if not targets:
            return

        async def _sync_guarded(acc: dict):
            async with self._get_account_lock(acc["id"]):
                return await self.sync_account(acc)

        await asyncio.gather(*[_sync_guarded(acc) for acc in targets], return_exceptions=True)
        await self.broadcast_positions_snapshot()

    async def run(self):
        """Main sync loop: interval hot-reloaded from settings"""
        self.running = True
        sync_interval = self._get_sync_interval()
        logger.info(f"Account sync service started (interval: {sync_interval}s)")
        
        while self.running:
            sync_interval = self._get_sync_interval()
            try:
                # Get enabled accounts
                with get_read_conn(config.DB_PATH) as conn:
                    accounts = AccountsRepository.get_enabled(conn)
                
                if not accounts:
                    await asyncio.sleep(sync_interval)
                    continue
                
                # Sync all accounts concurrently (per-account locked to avoid duplicate burst with WS trigger)
                async def _sync_guarded(acc: dict):
                    async with self._get_account_lock(acc["id"]):
                        return await self.sync_account(acc)

                tasks = [_sync_guarded(acc) for acc in accounts]
                await asyncio.gather(*tasks, return_exceptions=True)
                await self.broadcast_positions_snapshot()
                
                await asyncio.sleep(sync_interval)
            
            except Exception as e:
                logger.error(f"Account sync loop error: {e}")
                await asyncio.sleep(sync_interval)
    
    async def stop(self):
        """Stop sync service"""
        self.running = False
        logger.info("Account sync service stopped")


_active_accounts_sync: Optional[AccountsSyncService] = None


def set_active_accounts_sync(service: Optional[AccountsSyncService]) -> None:
    global _active_accounts_sync
    _active_accounts_sync = service


def get_active_accounts_sync() -> Optional[AccountsSyncService]:
    return _active_accounts_sync
