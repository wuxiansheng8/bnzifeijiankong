from loguru import logger
import app.db as db_module


def check_foreign_keys():
    """
    Bootstrap check: Verify foreign keys are enabled.
    Exit with non-zero code if check fails.
    """
    try:
        cursor = db_module.write_connection.execute("PRAGMA foreign_keys")
        fk_status = cursor.fetchone()[0]
        
        if fk_status != 1:
            logger.error("FATAL: Foreign keys are not enabled! Database integrity at risk.")
            logger.error("Check SQLite compilation and PRAGMA settings.")
            raise RuntimeError("Foreign keys must be enabled (PRAGMA foreign_keys returned 0)")
        
        logger.info("Bootstrap check passed: Foreign keys enabled")
        return True
    
    except Exception as e:
        logger.error(f"Bootstrap check failed: {e}")
        raise
