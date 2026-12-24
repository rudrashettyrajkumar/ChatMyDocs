"""Refuse oversized request bodies before they are buffered or parsed.

Counts the bytes that actually arrive, because `Content-Length` can be absent
(chunked encoding) or wrong. Pure ASGI: `BaseHTTPMiddleware` would buffer, and
break the SSE responses.
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    exceeded = True
                    raise _TooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            # FastAPI turns an exception while reading the body into its own 400;
            # hold that back so the caller gets the accurate 413.
            if exceeded and not response_started:
                return
            response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _TooLarge:
            pass
        if exceeded and not response_started:
            await JSONResponse(
                {"error": "file_too_large", "detail": "This file is too large."}, status_code=413
            )(scope, receive, send)
