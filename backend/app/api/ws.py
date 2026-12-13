from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import asyncio
import json
from loguru import logger

from app.config import load_settings
from app.security import verify_jwt_token
from app.services.broadcaster import broadcaster
from app.logging_setup import log_buffer, log_buffer_lock


router = APIRouter()
config = load_settings()


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for real-time updates.
    
    Authentication: JWT token from cookie
    Message types: rates, alert, positions, log
    """
    # Accept connection first
    await websocket.accept()
    
    # Verify authentication from cookie
    cookies = websocket.cookies
    token = cookies.get("session")
    
    if not token:
        await websocket.close(code=1008, reason="Not authenticated")
        return
    
    payload = verify_jwt_token(token, config.JWT_SECRET)
    if not payload:
        await websocket.close(code=1008, reason="Invalid token")
        return
    
    username = payload.get("sub")
    logger.info(f"WS client connected: {username}")
    
    # Create message queue for this connection
    message_queue = asyncio.Queue()
    
    # Register with broadcaster
    await broadcaster.register(message_queue)

    # 补发最近 50 条日志（新连接进来就能看到历史，符合 §5.6 倒序要求）
    with log_buffer_lock:
        recent_logs = list(log_buffer)[-50:]
    for entry in recent_logs:
        await websocket.send_text(json.dumps({"type": "log", "data": entry, "ts": entry["ts"]}))

    try:
        # Ping/pong task
        async def ping_task():
            while True:
                try:
                    await asyncio.sleep(30)
                    await websocket.send_text(json.dumps({"type": "ping"}))
                except:
                    break
        
        # Message sending task
        async def send_task():
            while True:
                try:
                    message = await message_queue.get()
                    if message is None:
                        logger.warning("WS client dropped by broadcaster (slow consumer), closing")
                        break
                    await websocket.send_text(message)
                except:
                    break
        
        # Message receiving task (for pong)
        async def receive_task():
            last_pong = asyncio.get_event_loop().time()
            
            while True:
                try:
                    data = await asyncio.wait_for(websocket.receive_text(), timeout=60)
                    msg = json.loads(data)
                    
                    if msg.get("type") == "pong":
                        last_pong = asyncio.get_event_loop().time()
                    elif msg.get("type") == "ping":
                        last_pong = asyncio.get_event_loop().time()
                        await websocket.send_text(json.dumps({"type": "pong"}))
                    
                    # Check if pong timeout (60s)
                    if asyncio.get_event_loop().time() - last_pong > 60:
                        logger.warning("WS client pong timeout")
                        break
                
                except asyncio.TimeoutError:
                    # No message in 60s, check pong
                    if asyncio.get_event_loop().time() - last_pong > 60:
                        logger.warning("WS client inactive, disconnecting")
                        break
                except:
                    break
        
        # Run tasks concurrently
        ping = asyncio.create_task(ping_task())
        send = asyncio.create_task(send_task())
        receive = asyncio.create_task(receive_task())
        
        # Wait for any task to complete (disconnect)
        await asyncio.wait([ping, send, receive], return_when=asyncio.FIRST_COMPLETED)
        
        # Cancel remaining tasks
        ping.cancel()
        send.cancel()
        receive.cancel()
    
    except WebSocketDisconnect:
        logger.info(f"WS client disconnected: {username}")
    
    except Exception as e:
        logger.error(f"WS error: {e}")
    
    finally:
        # Unregister from broadcaster
        await broadcaster.unregister(message_queue)
        
        try:
            await websocket.close()
        except:
            pass
