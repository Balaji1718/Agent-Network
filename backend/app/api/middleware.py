from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .errors import error_payload

MAX_REQUEST_BYTES = 64 * 1024


class RequestBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PATCH"}:
            await self.app(scope, receive, send)
            return

        lengths = [value for key, value in scope["headers"] if key == b"content-length"]
        if len(lengths) > 1 or any(not value.isdigit() for value in lengths):
            await JSONResponse(error_payload("invalid_content_length", "Invalid request length."), 400)(scope, receive, send)
            return
        if lengths and (len(lengths[0]) > 10 or int(lengths[0]) > MAX_REQUEST_BYTES):
            await self.reject(scope, receive, send)
            return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                await self.reject(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def reject(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse(
            error_payload("body_too_large", "The request body exceeds 64 KiB."), 413,
        )(scope, receive, send)


class SanitizedErrors:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def track_start(message):
            nonlocal started
            started |= message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, track_start)
        except Exception:
            if started:
                raise
            await JSONResponse(
                error_payload("internal_error", "The request could not be completed."), 500,
            )(scope, receive, send)
