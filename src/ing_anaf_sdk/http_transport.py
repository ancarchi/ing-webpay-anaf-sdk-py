"""Bounded, non-redirecting asynchronous HTTP transport for provider clients."""
from __future__ import annotations
import asyncio
import re
from dataclasses import dataclass
from typing import Mapping, Protocol, TypeVar
from collections.abc import Awaitable, Callable
import httpx


_T = TypeVar("_T")

async def _await_before(deadline: float, start: Callable[[], Awaitable[_T]]) -> _T:
    """Bound caller waiting even if an injected async adapter suppresses cancellation.

    The adapter may finish later. Its result must never resume the orchestration,
    and a timed-out provider write must remain an unknown outcome.
    """
    loop = asyncio.get_running_loop()
    if deadline <= loop.time():
        raise TimeoutError("Provider deadline exceeded")
    task = asyncio.ensure_future(start())

    def drain(future):
        if not future.cancelled():
            future.exception()

    try:
        done, _ = await asyncio.wait({task}, timeout=max(0, deadline-loop.time()))
        if task not in done or loop.time() >= deadline:
            raise TimeoutError("Provider deadline exceeded")
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        task.add_done_callback(drain)


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: bytes
    redirected: bool = False


def _checked_response(response: object, limit: int) -> HttpResponse:
    """Snapshot exact transport fields before interpreting an acknowledgement."""
    if type(response) is not HttpResponse:
        raise ValueError("Invalid provider response")
    status,body,redirected=response.status,response.body,response.redirected
    if type(status) is not int or not 100<=status<=599 or type(body) is not bytes or len(body)>limit or type(redirected) is not bool:
        raise ValueError("Invalid provider response")
    return HttpResponse(status,body,redirected)


class HttpTransport(Protocol):
    async def request(self, *, method: str, url: str, headers: Mapping[str, str],
                      body: bytes | None, timeout_ms: int, max_bytes: int) -> HttpResponse: ...


class BoundedHttpTransport:
    async def request(self, *, method: str, url: str, headers: Mapping[str, str],
                      body: bytes | None, timeout_ms: int, max_bytes: int) -> HttpResponse:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("Invalid provider response limit")
        # Request identity encoding: bound bytes before any decompression.
        request_headers = httpx.Headers(headers)
        request_headers["Accept-Encoding"] = "identity"
        # No implicit proxy credentials, cookie persistence, redirects or retries.
        async with asyncio.timeout(timeout_ms / 1000):
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                         timeout=timeout_ms / 1000) as client:
                async with client.stream(method, url, headers=request_headers, content=body) as response:
                    length = response.headers.get("content-length")
                    if length is not None and (re.fullmatch(r"(?:0|[1-9][0-9]{0,11})", length) is None or int(length) > max_bytes):
                        raise ValueError("Provider response exceeds size limit")
                    encoding = response.headers.get("content-encoding")
                    if encoding is not None and encoding.strip().lower() != "identity":
                        raise ValueError("Unsupported provider response encoding")
                    if 300 <= response.status_code < 400:
                        return HttpResponse(response.status_code, b"", True)
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(data) + len(chunk) > max_bytes:
                            raise ValueError("Provider response exceeds size limit")
                        data.extend(chunk)
                    if length is not None and len(data) != int(length):
                        raise ValueError("Provider response length mismatch")
                    return HttpResponse(response.status_code, bytes(data))
