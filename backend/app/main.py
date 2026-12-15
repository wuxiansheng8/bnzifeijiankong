from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse
from contextlib import asynccontextmanager
import asyncio
from pathlib import Path
from loguru import logger

from app.config import load_settings
from app.logging_setup import setup_logging
from app.db import initialize_database, shutdown_database
from app.services.bootstrap_check import check_foreign_keys
from app.services.broadcaster import broadcaster
from app.services.market_ws import market_ws_service
from app.services.evaluator import evaluator_service
from app.services.price_evaluator import price_evaluator_service
from app.services.limit_order_tracker import limit_order_tracker
from app.services.accounts import AccountsSyncService, set_active_accounts_sync
from app.services.user_data_ws import user_data_ws_service
from app.services.housekeeping import housekeeping_service
from app.services.notifier_worker import NotifierWorkerService

# Import API routers
from app.api import auth, overview, positions, settings, accounts, alerts, logs, funding, health, ws, price_alerts, ai


# Global task list for lifecycle management
background_tasks = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    FastAPI lifespan context for startup/shutdown.
    Manages 7 background tasks per §3.2.
    """
    # Startup
    logger.info("Starting Binance Futures Monitor...")
    
    config = load_settings()
    
    # Initialize database
    await initialize_database(config.DB_PATH, config.WEB_USER, config.WEB_PASS_HASH)
    
    # Bootstrap check: foreign keys must be enabled
    check_foreign_keys()
    
    # Start broadcaster
    await broadcaster.start()
    
    # Start 7 background tasks
    logger.info("Starting background services...")
    
    # 1. Market WebSocket (includes funding_meta + rate_snapshot)
    task1 = asyncio.create_task(market_ws_service.run())
    background_tasks.append(task1)
    logger.info("Started: market_ws (with funding_meta + rate_snapshot)")
    
    # 2. Alert evaluator
    task2 = asyncio.create_task(evaluator_service.run())
    background_tasks.append(task2)
    logger.info("Started: evaluator")
    
    # 3. Accounts sync (3s interval + on-demand trigger)
    accounts_sync = AccountsSyncService()
    set_active_accounts_sync(accounts_sync)
    task3 = asyncio.create_task(accounts_sync.run())
    background_tasks.append(task3)
    logger.info("Started: accounts_sync")
    
    # 4. Notifier worker (with 20s Ok + startup scan)
    notifier_worker = NotifierWorkerService(evaluator_service.notifier_queue)
    task4 = asyncio.create_task(notifier_worker.run())
    background_tasks.append(task4)
    logger.info("Started: notifier_worker")
    
    # 5. Housekeeping (1h cleanup + wal_checkpoint)
    task5 = asyncio.create_task(housekeeping_service.run())
    background_tasks.append(task5)
    logger.info("Started: housekeeping")

    # 6. Price anomaly evaluator (1s sliding window scan)
    task6 = asyncio.create_task(price_evaluator_service.run())
    background_tasks.append(task6)
    logger.info("Started: price_evaluator")

    # 7. Limit close order fill tracker (5s poll only when pending limit close orders exist)
    task7 = asyncio.create_task(limit_order_tracker.run())
    background_tasks.append(task7)
    logger.info("Started: limit_order_tracker")

    # 8. Binance User Data Stream (real-time order/position event trigger per enabled account)
    user_data_ws_service.set_account_update_callback(accounts_sync.sync_now)
    task8 = asyncio.create_task(user_data_ws_service.run())
    background_tasks.append(task8)
    logger.info("Started: user_data_ws")
    
    logger.info("All background services started successfully")
    
    yield
    
    # Shutdown
    logger.info("Shutting down...")
    
    # Stop all services gracefully
    await broadcaster.stop()
    await market_ws_service.stop()
    await evaluator_service.stop()
    await price_evaluator_service.stop()
    await limit_order_tracker.stop()
    await user_data_ws_service.stop()
    await accounts_sync.stop()
    set_active_accounts_sync(None)
    await notifier_worker.stop()
    await housekeeping_service.stop()
    
    # Cancel all background tasks
    for task in background_tasks:
        task.cancel()
    
    # Wait for all tasks to complete
    await asyncio.gather(*background_tasks, return_exceptions=True)
    
    # Shutdown database
    await shutdown_database()
    
    logger.info("Shutdown complete")


# Create FastAPI app
app_settings = load_settings()
setup_logging()

app = FastAPI(
    title="Binance Futures Monitor",
    version=app_settings.VERSION,
    lifespan=lifespan
)


# Custom cache control middleware for static files
@app.middleware("http")
async def add_cache_headers(request: Request, call_next):
    response = await call_next(request)
    
    # index.html: no-cache (always fetch latest after upgrade)
    if request.url.path == "/" or request.url.path == "/index.html":
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    
    # /assets/*: immutable (Vite hash-based filenames)
    elif "/assets/" in request.url.path:
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    
    return response


# API routes
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(health.router, prefix="/api", tags=["health"])
app.include_router(overview.router, prefix="/api", tags=["overview"])
app.include_router(positions.router, prefix="/api", tags=["positions"])
app.include_router(settings.router, prefix="/api", tags=["settings"])
app.include_router(accounts.router, prefix="/api", tags=["accounts"])
app.include_router(alerts.router, prefix="/api", tags=["alerts"])
app.include_router(logs.router, prefix="/api", tags=["logs"])
app.include_router(funding.router, prefix="/api", tags=["funding"])
app.include_router(price_alerts.router, prefix="/api", tags=["price-alerts"])
app.include_router(ai.router, prefix="/api", tags=["ai"])
app.include_router(ws.router, tags=["websocket"])


# Serve frontend static files (after API routes)
frontend_dist = Path("frontend/dist")
if frontend_dist.exists():
    frontend_dist_resolved = frontend_dist.resolve()
    app.mount("/assets", StaticFiles(directory=frontend_dist_resolved / "assets"), name="assets")
    
    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        """Serve SPA, fallback to index.html for client-side routing"""
        # 严格校验解析后的路径仍在 frontend/dist 内，防止路径遍历读取容器内敏感文件
        candidate = (frontend_dist_resolved / full_path).resolve()
        if candidate.is_relative_to(frontend_dist_resolved) and candidate.is_file():
            return FileResponse(candidate)
        
        # Fallback to index.html for SPA routing
        return FileResponse(frontend_dist_resolved / "index.html")
else:
    logger.warning("Frontend dist not found, serving API only")


if __name__ == "__main__":
    import uvicorn
    
    uvicorn.run(
        "app.main:app",
        host=app_settings.BIND_ADDR,
        port=8000,  # Container internal port, mapped by docker-compose
        workers=1,  # Single worker per §2.1
        log_level="info"
    )
