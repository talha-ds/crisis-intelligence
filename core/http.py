"""
HTTP client wrapper.
Provides httpx.AsyncClient if available, falls back to urllib for simple GETs.
This allows the server to START even before pip install completes,
showing a clear error message rather than crashing on import.
"""
from __future__ import annotations
import json, logging, urllib.request, urllib.error
from typing import Any

log = logging.getLogger(__name__)

try:
    import httpx as _httpx
    HAS_HTTPX = True
except ImportError:
    _httpx = None
    HAS_HTTPX = False
    log.warning("httpx not installed — run: pip install httpx")

def check_httpx():
    """Call at start of any fetch function. Returns True if httpx available."""
    if not HAS_HTTPX:
        log.error("httpx required. Run: pip install -r requirements.txt")
        return False
    return True

# Re-export AsyncClient so all callers can do: from core.http import AsyncClient
class AsyncClient:
    """Proxy that raises a clear error if httpx missing."""
    def __init__(self, *a, **kw):
        if not HAS_HTTPX:
            raise ImportError("httpx not installed. Run: pip install -r requirements.txt")
        self._client = _httpx.AsyncClient(*a, **kw)
    async def __aenter__(self):
        await self._client.__aenter__()
        return self._client
    async def __aexit__(self, *a):
        await self._client.__aexit__(*a)
