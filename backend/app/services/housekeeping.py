import asyncio
from loguru import logger

import app.db as db_module
from app.repository.funding_repo import FundingRepository
from app.repository.alerts_repo import AlertsRepository
from app.repository.price_alerts_repo import PriceAlertsRepository
from app.repository.trades_repo import TradesRepository


class HousekeepingService:
    """
    Housekeeping service:
    - Every 1 hour: cleanup old records
      * funding_history: 7 days
      * alerts: 90 days
      * trade_history: 90 days
      * alert_state: 7 days (by updated_at)
    - Execute PRAGMA wal_checkpoint(TRUNCATE) after cleanup
    """
    
    def __init__(self):
        self.running = False
    
    async def run(self):
        """Main housekeeping loop: every hour"""
        self.running = True
        logger.info("Housekeeping service started")
        
        # Run immediately on startup
        await self.cleanup()
        
        while self.running:
            try:
                await asyncio.sleep(3600)  # 1 hour
                await self.cleanup()
            
            except Exception as e:
                logger.error(f"Housekeeping loop error: {e}")
    
    async def cleanup(self):
        """Execute cleanup operations via serial write queue"""
        try:
            logger.info("Running housekeeping cleanup...")
            
            def _do_cleanup():
                # Expire orphaned breached rows from ended funding cycles
                AlertsRepository.expire_stale_breached()
                # Cleanup old data (order: oldest first)
                FundingRepository.cleanup_old(days=7)
                AlertsRepository.cleanup_old(days=90)
                TradesRepository.cleanup_old(days=90)
                AlertsRepository.cleanup_old_states(days=7)
                PriceAlertsRepository.cleanup_old(days=7)
                
                # WAL checkpoint to truncate WAL file
                db_module.write_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                db_module.write_connection.commit()

            await db_module.execute_write(_do_cleanup)
            logger.info("Housekeeping cleanup completed")
        
        except Exception as e:
            logger.error(f"Housekeeping cleanup error: {e}")
    
    async def stop(self):
        """Stop housekeeping service"""
        self.running = False
        logger.info("Housekeeping service stopped")


# Global singleton
housekeeping_service = HousekeepingService()
