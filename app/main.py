"""FastAPI application entrypoint.

Offline field clients POST gzip-compressed sync batches with
`Content-Encoding: gzip`; a pure-ASGI middleware decompresses the body before
routing so the ingest pipeline always sees plain JSON. X-Payload-SHA256 is
computed by the client over the UNCOMPRESSED JSON payload.
"""

from __future__ import annotations

import gzip

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import ORJSONResponse

from app.api.v1 import router as v1_router
from app.core.config import get_settings


class GzipRequestBodyMiddleware:
    """Decompress `Content-Encoding: gzip` request bodies (ASGI, no BaseHTTP quirks)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        if headers.get("content-encoding", "").lower() != "gzip":
            await self.app(scope, receive, send)
            return

        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.request":
                body += message.get("body", b"")
                if not message.get("more_body"):
                    break
            elif message["type"] == "http.disconnect":
                return

        try:
            raw = gzip.decompress(body)
        except OSError:
            response = ORJSONResponse({"detail": "invalid gzip body"}, status_code=400)
            await response(scope, receive, send)
            return

        new_headers = [
            (k, v) for k, v in scope["headers"] if k.decode().lower() != "content-encoding"
        ]
        new_headers.append((b"content-length", str(len(raw)).encode()))
        scope["headers"] = new_headers

        delivered = {"done": False}

        async def receive_once():
            if not delivered["done"]:
                delivered["done"] = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, receive_once, send)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="WFP SND OLRA API",
        description=(
            "Backend, sync ingest and reporting engine for the WFP Samburu offline "
            "SBCC learning platform (RCT Arm 4). Idempotent batch sync with dead-battery "
            "clock reconciliation; additive-only contract evolution."
        ),
        version="0.1.0",
        default_response_class=ORJSONResponse,
    )
    app.add_middleware(GzipRequestBodyMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(v1_router, prefix="/api/v1")
    return app


app = create_app()
