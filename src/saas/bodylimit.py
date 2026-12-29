"""Refuse request bodies that are larger than an endpoint could ever need.

A pure ASGI middleware, so it also counts bodies sent without a Content-Length header.
Every Moniguard request is small JSON, so nothing is exempt.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict

from fastapi import HTTPException

Scope = Dict[str, Any]
Message = Dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]



class _TooLarge(HTTPException):
    """An HTTPException, so FastAPI's body parsing passes it on as a 413 instead of a 400."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="Request body is too large.")


class BodySizeLimit:
    def __init__(self, app: Callable[..., Awaitable[None]], max_bytes: int = 1_000_000,
                 large_paths: tuple = (), large_max_bytes: int = 10_000_000) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.large_paths = large_paths  # file uploads, such as past orders, get a larger cap
        self.large_max_bytes = large_max_bytes

    def _exempt(self, scope: Scope) -> bool:
        return False

    async def _refuse(self, send: Send) -> None:
        body = json.dumps({"detail": "Request body is too large."}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._exempt(scope):
            await self.app(scope, receive, send)
            return
        limit = self.large_max_bytes if scope.get("path") in self.large_paths else self.max_bytes
        for key, value in scope.get("headers", []):
            if key == b"content-length":
                if not value.isdigit() or int(value) > limit:
                    await self._refuse(send)
                    return
        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _TooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:
                await self._refuse(send)
