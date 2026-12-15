"""API endpoints for AI provider management and streaming 6-exchange anomaly analysis."""

import json
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from loguru import logger

from app.api.auth import require_auth
from app.config import load_settings
from app.db import execute_write, get_read_conn
from app.repository.ai_providers_repo import AIProvidersRepository
from app.security import AESCipher
from app.services.ai_analyzer import (
    DEFAULT_SYSTEM_PROMPT,
    VALID_FORMATS,
    fetch_provider_models,
    get_cached_analysis,
    resolve_api_format,
    set_cached_analysis,
    stream_ai_completion,
    test_provider_connection,
)
from app.services.market_intel import collect_market_intel, format_intel_for_prompt

router = APIRouter()
config = load_settings()


class AIProviderCreate(BaseModel):
    name: str
    base_url: str
    api_key: str
    api_format: str = "auto"
    model: str
    enable_web_search: bool = True
    is_default: bool = False
    custom_prompt: Optional[str] = None


class AIProviderUpdate(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    api_format: Optional[str] = None
    model: Optional[str] = None
    enable_web_search: Optional[bool] = None
    is_default: Optional[bool] = None
    custom_prompt: Optional[str] = None


class AIModelsRequest(BaseModel):
    provider_id: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    api_format: Optional[str] = None


class AITestRequest(BaseModel):
    provider_id: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    api_format: Optional[str] = None
    model: Optional[str] = None
    enable_web_search: Optional[bool] = None


class AIAnalyzeRequest(BaseModel):
    symbol: str
    provider_id: Optional[str] = None
    window_minutes: int = 60
    force_refresh: bool = False


def _validate_format(fmt: str) -> str:
    val = (fmt or "auto").strip().lower()
    if val not in VALID_FORMATS:
        raise HTTPException(status_code=400, detail=f"不支持的接口格式：{fmt}")
    return val


def _resolve_credentials(
    provider_id: Optional[str],
    base_url: Optional[str],
    api_key: Optional[str],
    api_format: Optional[str],
    model: Optional[str] = None,
    enable_web_search: Optional[bool] = None,
):
    saved = None
    if provider_id:
        with get_read_conn(config.DB_PATH) as conn:
            saved = AIProvidersRepository.get_by_id(conn, provider_id)
        if not saved:
            raise HTTPException(status_code=404, detail="指定的 AI 配置不存在")

    final_url = (base_url or (saved["base_url"] if saved else "")).strip()
    if not final_url:
        raise HTTPException(status_code=400, detail="请填写 Base URL")

    final_key = (api_key or "").strip()
    if not final_key and saved:
        cipher = AESCipher(config.MASTER_KEY_PATH)
        final_key = cipher.decrypt(saved["api_key_enc"], saved["api_key_nonce"])
    if not final_key:
        raise HTTPException(status_code=400, detail="请填写 API Key")

    raw_fmt = api_format if api_format is not None else (saved["api_format"] if saved else "auto")
    final_fmt = _validate_format(raw_fmt)
    final_model = (model or (saved["model"] if saved else "")).strip()
    final_web = (
        enable_web_search
        if enable_web_search is not None
        else (bool(saved["enable_web_search"]) if saved else False)
    )
    return final_url, final_key, final_fmt, final_model, final_web


@router.get("/ai/default-prompt")
async def get_default_prompt(username: str = Depends(require_auth)):
    return {"prompt": DEFAULT_SYSTEM_PROMPT}


@router.get("/ai/providers")
async def list_ai_providers(username: str = Depends(require_auth)):
    with get_read_conn(config.DB_PATH) as conn:
        items = AIProvidersRepository.list_all(conn)
    return {"items": items}


@router.post("/ai/providers")
async def create_ai_provider(req: AIProviderCreate, username: str = Depends(require_auth)):
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请填写中转站备注名称")
    if not req.base_url.strip():
        raise HTTPException(status_code=400, detail="请填写 Base URL")
    if not req.api_key.strip():
        raise HTTPException(status_code=400, detail="请填写 API Key")
    if not req.model.strip():
        raise HTTPException(status_code=400, detail="请选择或填写模型名称")
    fmt = _validate_format(req.api_format)

    cipher = AESCipher(config.MASTER_KEY_PATH)
    key_enc, key_nonce = cipher.encrypt(req.api_key.strip())

    provider_id = await execute_write(
        AIProvidersRepository.create,
        req.name,
        req.base_url,
        key_enc,
        key_nonce,
        fmt,
        req.model,
        req.enable_web_search,
        req.is_default,
        req.custom_prompt,
    )
    logger.info(f"AI provider created by {username}: {req.name} ({req.model})")
    return {"id": provider_id, "success": True}


@router.put("/ai/providers/{provider_id}")
async def update_ai_provider(
    provider_id: str, req: AIProviderUpdate, username: str = Depends(require_auth)
):
    key_enc = None
    key_nonce = None
    if req.api_key is not None and req.api_key.strip():
        cipher = AESCipher(config.MASTER_KEY_PATH)
        key_enc, key_nonce = cipher.encrypt(req.api_key.strip())

    fmt = _validate_format(req.api_format) if req.api_format is not None else None
    update_prompt = "custom_prompt" in req.model_fields_set

    ok = await execute_write(
        AIProvidersRepository.update,
        provider_id,
        req.name,
        req.base_url,
        key_enc,
        key_nonce,
        fmt,
        req.model,
        req.enable_web_search,
        req.is_default,
        req.custom_prompt,
        update_prompt,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="AI 配置不存在")
    logger.info(f"AI provider updated by {username}: {provider_id}")
    return {"success": True}


@router.post("/ai/providers/{provider_id}/default")
async def set_default_ai_provider(provider_id: str, username: str = Depends(require_auth)):
    ok = await execute_write(AIProvidersRepository.set_default, provider_id)
    if not ok:
        raise HTTPException(status_code=404, detail="AI 配置不存在")
    return {"success": True}


@router.delete("/ai/providers/{provider_id}")
async def delete_ai_provider(provider_id: str, username: str = Depends(require_auth)):
    ok = await execute_write(AIProvidersRepository.delete, provider_id)
    if not ok:
        raise HTTPException(status_code=404, detail="AI 配置不存在")
    logger.info(f"AI provider deleted by {username}: {provider_id}")
    return {"success": True}


@router.post("/ai/providers/models")
async def list_provider_models(req: AIModelsRequest, username: str = Depends(require_auth)):
    url, key, fmt, _, _ = _resolve_credentials(
        req.provider_id, req.base_url, req.api_key, req.api_format
    )
    try:
        models = await fetch_provider_models(url, key, fmt)
        return {"models": models}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"拉取模型列表失败：{e}")


@router.post("/ai/providers/test")
async def test_ai_provider(req: AITestRequest, username: str = Depends(require_auth)):
    url, key, fmt, model, web_search = _resolve_credentials(
        req.provider_id, req.base_url, req.api_key, req.api_format, req.model, req.enable_web_search
    )
    if not model:
        raise HTTPException(status_code=400, detail="请先选择或填写模型名称")
    try:
        return await test_provider_connection(url, key, fmt, model, web_search)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"连接测试失败：{e}")


def _sse_frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/ai/analyze")
async def analyze_symbol(req: AIAnalyzeRequest, username: str = Depends(require_auth)):
    sym = (req.symbol or "").strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="交易对不能为空")
    window_minutes = max(5, min(1440, int(req.window_minutes or 60)))

    with get_read_conn(config.DB_PATH) as conn:
        provider = (
            AIProvidersRepository.get_by_id(conn, req.provider_id)
            if req.provider_id
            else AIProvidersRepository.get_default(conn)
        )
    if not provider:
        raise HTTPException(
            status_code=400,
            detail="尚未配置 AI 中转站，请先到「全局设置 → AI 异动分析配置」添加并启用一个中转站",
        )

    cipher = AESCipher(config.MASTER_KEY_PATH)
    api_key = cipher.decrypt(provider["api_key_enc"], provider["api_key_nonce"])
    provider_meta = {
        "id": provider["id"],
        "name": provider["name"],
        "model": provider["model"],
        "api_format": resolve_api_format(
            provider["api_format"], provider["base_url"], provider["model"]
        ),
        "enable_web_search": bool(provider["enable_web_search"]),
    }

    async def event_stream():
        try:
            # 1. Check 3-minute cache unless user requested force_refresh
            if not req.force_refresh:
                cached = get_cached_analysis(sym, provider["id"], window_minutes)
                if cached is not None:
                    cached_intel, cached_report, cached_sources = cached
                    # Strip bulky raw 30m candles before sending intel summary to UI
                    ui_intel = {k: v for k, v in cached_intel.items() if k != "timeline_30m"}
                    yield _sse_frame("meta", {"provider": provider_meta, "cached": True})
                    yield _sse_frame("intel", ui_intel)
                    yield _sse_frame("delta", {"text": cached_report})
                    if cached_sources:
                        yield _sse_frame("sources", {"items": cached_sources})
                    yield _sse_frame("done", {"cached": True})
                    return

            yield _sse_frame("meta", {"provider": provider_meta, "cached": False})

            # 2. Collect 6-exchange 30m market intel concurrently (~1.5s)
            intel = await collect_market_intel(sym, window_minutes=window_minutes)
            ui_intel = {k: v for k, v in intel.items() if k != "timeline_30m"}
            yield _sse_frame("intel", ui_intel)

            # 3. Stream LLM analysis & collect structured web citations (Responses / Gemini)
            system_prompt = (provider.get("custom_prompt") or "").strip() or DEFAULT_SYSTEM_PROMPT
            user_prompt = format_intel_for_prompt(intel)
            chunks = []
            sources = []
            async for delta in stream_ai_completion(
                base_url=provider["base_url"],
                api_key=api_key,
                api_format=provider["api_format"],
                model=provider["model"],
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                enable_web_search=bool(provider["enable_web_search"]),
                sources_out=sources,
            ):
                chunks.append(delta)
                yield _sse_frame("delta", {"text": delta})

            full_report = "".join(chunks).strip()
            if not full_report:
                yield _sse_frame("error", {"message": "AI 未返回有效分析内容，请点击「重新分析」重试"})
                return
            if sources:
                yield _sse_frame("sources", {"items": sources})
            set_cached_analysis(sym, provider["id"], window_minutes, intel, full_report, sources)
            yield _sse_frame("done", {"cached": False})

        except Exception as e:
            logger.warning(f"AI analysis failed for {sym}: {e}")
            yield _sse_frame("error", {"message": str(e)})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
