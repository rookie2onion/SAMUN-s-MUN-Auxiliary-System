"""Shared httpx.AsyncClient and asyncio.Semaphore singletons.

All LLM API calls (DashScope Qwen) go through this single connection pool.
"""

import asyncio
import httpx

from config_loader import get_config

_client: httpx.AsyncClient | None = None
_semaphore: asyncio.Semaphore | None = None


async def init_http_client() -> None:
    """Initialize the shared httpx client and API semaphore.

    Called once during FastAPI lifespan startup.
    """
    global _client, _semaphore

    cfg = get_config()
    api_key = cfg.api_key
    if not api_key:
        raise RuntimeError(f"未检测到 API Key，请在 config/.env 中配置 {cfg.api_key_env}")

    _client = httpx.AsyncClient(
        base_url=cfg.api_base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=httpx.Timeout(cfg.api_request_timeout, connect=10.0),
        limits=httpx.Limits(
            max_connections=20,
            max_keepalive_connections=10,
        ),
    )
    _semaphore = asyncio.Semaphore(cfg.api_concurrency_limit)


async def close_http_client() -> None:
    """Close the shared httpx client. Called during FastAPI lifespan shutdown."""
    global _client, _semaphore
    if _client is not None:
        await _client.aclose()
        _client = None
    _semaphore = None


def get_client() -> httpx.AsyncClient:
    if _client is None:
        raise RuntimeError("HTTP client 未初始化，请先调用 init_http_client()")
    return _client


def get_semaphore() -> asyncio.Semaphore:
    if _semaphore is None:
        raise RuntimeError("API semaphore 未初始化，请先调用 init_http_client()")
    return _semaphore
