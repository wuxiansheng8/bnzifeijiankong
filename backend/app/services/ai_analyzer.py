"""
Multi-format streaming AI anomaly analyzer (OpenAI Chat / OpenAI Responses / Anthropic / Gemini).

Features:
- Built-in specialized crypto futures surge/dump analysis prompt (4 structured sections, anti-hallucination).
- Automatic format detection or explicit user selection for relay stations.
- Streaming SSE token generator + model list fetcher + quick connectivity test.
- Lightweight 3-minute in-memory result cache (max 32 entries) to prevent accidental double spend.
"""

import json
import time
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
import httpx
from loguru import logger

DEFAULT_SYSTEM_PROMPT = """你是一名资深加密货币合约盘口与异动研究员，风格客观、克制、重证据，严禁编造未经证实的消息。

用户发给你的是某个代币正在发生暴涨或暴跌时的实时数据（包含精确北京时间、币安资金费率与周期、币安主动买卖净流入，以及七大交易所近 24 小时与每 30 分钟的现货/合约成交明细与关键价位参考）。

请你结合你的联网搜索能力与我提供的实时盘面数据，按以下固定 4 段结构输出中文研判报告（简洁直奔主题，不要客套话）：

### 一、核心定性
用 1-2 句话给出明确归类：属于【消息面利好/利空驱动】、【韩国所/某所现货放量主导拉盘】、【纯合约资金轧空/砸盘】还是【无明显公开消息的纯资金异动】。

### 二、突发消息核查（优先近 1-24 小时）
请务必联网检索该代币最近 24 小时（重点看近 1-6 小时）的真实消息，重点排查：
- 币安 / Upbit / Bithumb / OKX / Bybit / Coinbase 的上币、下架、观察标签、合约上线公告；
- 交易所调查、监管动态、黑客被盗、项目方大额解锁、回购销毁或重大合作。
列出查到的事件、具体时间与信息来源；**如果未检索到可靠公开消息，必须直接写「未检索到近 24 小时重大公开消息」，严禁猜测或编造**。

### 三、各大所量价与每 30 分钟资金节奏
结合我提供的 7 大所现货/合约成交表与每 30 分钟明细，分析：
- 哪家交易所是现货主力、哪家是合约主战场；
- 从哪一个 30 分钟时段开始突然放量，是现货先点火还是合约先拉盘/砸盘；
- 合约/现货量比是否异常、币安主动买卖净流入（CVD）与价格走势是否一致或背离。

### 四、交易策略观察要点与风险提示
结合当前资金费率、结算周期（1h/4h/8h）和量价结构，给出做多、做空或观望时最需要盯防的 2-3 个关键风险点（如极端负费率逼空、利好兑现回落、现货未跟量等）；并结合提供的 30 分钟 K 线高低点、VWAP 与放量成本区，给出 **1-2 个上方压力位（阻力）** 与 **1-2 个下方支撑位** 及简要依据（严禁脱离所给价格数据编造）。"""

VALID_FORMATS = {"auto", "openai_chat", "openai_responses", "anthropic", "gemini"}

# Lightweight 3-minute analysis cache: (symbol, provider_id, window_minutes) -> (monotonic_ts, intel, report_text, sources)
_ANALYSIS_CACHE_TTL_SEC = 180.0
_ANALYSIS_CACHE_MAX = 32
_analysis_cache: Dict[Tuple[str, str, int], Tuple[float, Dict[str, Any], str, List[Dict[str, str]]]] = {}


def get_cached_analysis(
    symbol: str, provider_id: str, window_minutes: int
) -> Optional[Tuple[Dict[str, Any], str, List[Dict[str, str]]]]:
    key = (symbol.upper(), provider_id, window_minutes)
    entry = _analysis_cache.get(key)
    if not entry:
        return None
    ts, intel, report, sources = entry
    if (time.monotonic() - ts) > _ANALYSIS_CACHE_TTL_SEC:
        _analysis_cache.pop(key, None)
        return None
    return intel, report, sources


def set_cached_analysis(
    symbol: str,
    provider_id: str,
    window_minutes: int,
    intel: Dict[str, Any],
    report: str,
    sources: Optional[List[Dict[str, str]]] = None,
) -> None:
    key = (symbol.upper(), provider_id, window_minutes)
    if len(_analysis_cache) >= _ANALYSIS_CACHE_MAX:
        oldest_key = min(_analysis_cache.items(), key=lambda kv: kv[1][0])[0]
        _analysis_cache.pop(oldest_key, None)
    _analysis_cache[key] = (time.monotonic(), intel, report, list(sources or []))


def _append_source_unique(
    sources_out: Optional[List[Dict[str, str]]], url: str, title: str = ""
) -> None:
    if sources_out is None:
        return
    clean_url = (url or "").strip()
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        return
    if any(s["url"] == clean_url for s in sources_out):
        return
    clean_title = (title or "").strip() or clean_url
    sources_out.append({"title": clean_title, "url": clean_url})


def resolve_api_format(api_format: str, base_url: str, model: str) -> str:
    fmt = (api_format or "auto").strip().lower()
    if fmt in VALID_FORMATS and fmt != "auto":
        return fmt
    url_l = (base_url or "").strip().lower()
    if "anthropic.com" in url_l or url_l.endswith("/messages"):
        return "anthropic"
    if "generativelanguage.googleapis.com" in url_l:
        return "gemini"
    if url_l.endswith("/responses"):
        return "openai_responses"
    return "openai_chat"


def _build_openai_url(base_url: str, endpoint: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith(endpoint):
        return base
    if base.endswith("/v1"):
        return f"{base}{endpoint}"
    return f"{base}/v1{endpoint}"


def _build_anthropic_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/messages"):
        return base
    if base.endswith("/v1"):
        return f"{base}/messages"
    return f"{base}/v1/messages"


def _build_gemini_url(base_url: str, model: str, stream: bool = True) -> str:
    base = base_url.strip().rstrip("/")
    action = "streamGenerateContent?alt=sse" if stream else "generateContent"
    if "/v1beta" in base or "/v1/" in base:
        return f"{base}/models/{model}:{action}"
    return f"{base}/v1beta/models/{model}:{action}"


async def fetch_provider_models(base_url: str, api_key: str, api_format: str = "auto") -> List[str]:
    """Fetch available model IDs from the provider's /models endpoint."""
    fmt = resolve_api_format(api_format, base_url, "")
    async with httpx.AsyncClient(timeout=httpx.Timeout(12.0), follow_redirects=True) as client:
        if fmt == "gemini":
            base = base_url.strip().rstrip("/")
            url = f"{base}/models" if "/v1" in base else f"{base}/v1beta/models"
            r = await client.get(url, params={"key": api_key})
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            models = []
            for m in data.get("models") or []:
                name = str(m.get("name") or "")
                if name.startswith("models/"):
                    name = name[len("models/"):]
                if name:
                    models.append(name)
            return sorted(set(models))

        if fmt == "anthropic":
            url = _build_openai_url(base_url, "/models")
            r = await client.get(
                url,
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            )
        else:
            url = _build_openai_url(base_url, "/models")
            r = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})

        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        body = r.json()
        raw_list = body.get("data") if isinstance(body, dict) else (body if isinstance(body, list) else [])
        models = []
        for item in raw_list or []:
            if isinstance(item, dict) and item.get("id"):
                models.append(str(item["id"]))
            elif isinstance(item, str):
                models.append(item)
        return sorted(set(models))


async def test_provider_connection(
    base_url: str,
    api_key: str,
    api_format: str,
    model: str,
    enable_web_search: bool = False,
) -> Dict[str, Any]:
    """Send a minimal 1-sentence ping to verify API key, base URL, format, and model."""
    t0 = time.monotonic()
    chunks: List[str] = []
    async for delta in stream_ai_completion(
        base_url=base_url,
        api_key=api_key,
        api_format=api_format,
        model=model,
        system_prompt="You are a connectivity test assistant.",
        user_prompt="请只回复：连接成功",
        enable_web_search=False,
        timeout_sec=25.0,
    ):
        chunks.append(delta)
        if sum(len(c) for c in chunks) >= 40:
            break
    latency_ms = int((time.monotonic() - t0) * 1000)
    reply = "".join(chunks).strip()
    return {
        "success": True,
        "resolved_format": resolve_api_format(api_format, base_url, model),
        "latency_ms": latency_ms,
        "reply": reply or "OK",
    }


async def stream_ai_completion(
    base_url: str,
    api_key: str,
    api_format: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    enable_web_search: bool = True,
    timeout_sec: float = 120.0,
    sources_out: Optional[List[Dict[str, str]]] = None,
) -> AsyncGenerator[str, None]:
    """Stream text deltas from OpenAI Chat, OpenAI Responses, Anthropic, or Gemini."""
    fmt = resolve_api_format(api_format, base_url, model)
    timeout = httpx.Timeout(connect=15.0, read=timeout_sec, write=15.0, pool=15.0)

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        if fmt == "openai_chat":
            url = _build_openai_url(base_url, "/chat/completions")
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload: Dict[str, Any] = {
                "model": model,
                "stream": True,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                    raise RuntimeError(f"AI 接口返回 HTTP {resp.status_code}：{err_body}")
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                    except Exception:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = (choices[0].get("delta") or {}).get("content")
                    if isinstance(delta, str) and delta:
                        yield delta

        elif fmt == "openai_responses":
            url = _build_openai_url(base_url, "/responses")
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model,
                "stream": True,
                "instructions": system_prompt,
                "input": user_prompt,
            }
            if enable_web_search:
                payload["tools"] = [{"type": "web_search"}]
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                    raise RuntimeError(f"AI Responses 接口返回 HTTP {resp.status_code}：{err_body}")
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                    except Exception:
                        continue
                    ev_type = obj.get("type")
                    if ev_type == "response.output_text.delta":
                        if obj.get("SSE-Keep-Alive"):
                            continue
                        delta = obj.get("delta")
                        if isinstance(delta, str) and delta:
                            yield delta
                    elif ev_type in ("response.failed", "error"):
                        err_obj = (
                            (obj.get("response") or {}).get("error")
                            if isinstance(obj.get("response"), dict)
                            else obj.get("error")
                        )
                        if isinstance(err_obj, dict):
                            err_msg = err_obj.get("message") or err_obj.get("code") or str(err_obj)
                        else:
                            err_msg = str(err_obj or "上游返回 response.failed")
                        raise RuntimeError(f"AI 上游返回失败：{err_msg}")
                    elif ev_type == "response.output_text.annotation.added":
                        ann = obj.get("annotation")
                        if isinstance(ann, dict) and ann.get("type") == "url_citation":
                            _append_source_unique(
                                sources_out, str(ann.get("url") or ""), str(ann.get("title") or "")
                            )
                    elif ev_type == "response.completed":
                        resp_obj = obj.get("response") or {}
                        for out_item in resp_obj.get("output") or []:
                            if not isinstance(out_item, dict):
                                continue
                            for c_item in out_item.get("content") or []:
                                if not isinstance(c_item, dict):
                                    continue
                                for ann in c_item.get("annotations") or []:
                                    if isinstance(ann, dict) and ann.get("type") == "url_citation":
                                        _append_source_unique(
                                            sources_out,
                                            str(ann.get("url") or ""),
                                            str(ann.get("title") or ""),
                                        )

        elif fmt == "anthropic":
            url = _build_anthropic_url(base_url)
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model,
                "max_tokens": 2048,
                "stream": True,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                    raise RuntimeError(f"Anthropic 接口返回 HTTP {resp.status_code}：{err_body}")
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    try:
                        obj = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    if obj.get("type") == "content_block_delta":
                        delta = (obj.get("delta") or {}).get("text")
                        if isinstance(delta, str) and delta:
                            yield delta

        elif fmt == "gemini":
            url = _build_gemini_url(base_url, model, stream=True)
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            }
            if enable_web_search:
                payload["tools"] = [{"google_search": {}}]
            async with client.stream(
                "POST", url, params={"key": api_key}, json=payload
            ) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                    raise RuntimeError(f"Gemini 接口返回 HTTP {resp.status_code}：{err_body}")
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    try:
                        obj = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    candidates = obj.get("candidates") or []
                    if not candidates:
                        continue
                    cand0 = candidates[0]
                    parts = (cand0.get("content") or {}).get("parts") or []
                    for p in parts:
                        text = p.get("text")
                        if isinstance(text, str) and text:
                            yield text
                    gm = cand0.get("groundingMetadata") or {}
                    for chunk in gm.get("groundingChunks") or []:
                        web = chunk.get("web") if isinstance(chunk, dict) else None
                        if isinstance(web, dict):
                            _append_source_unique(
                                sources_out, str(web.get("uri") or ""), str(web.get("title") or "")
                            )
        else:
            raise ValueError(f"不支持的接口格式: {fmt}")
