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
from fastapi.responses import JSONResponse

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
            response = JSONResponse({"detail": "invalid gzip body"}, status_code=400)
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


class SecurityHeadersMiddleware:
    """Hardening headers on every response (OWASP secure headers baseline).

    The API serves JSON only — CSP is not applicable — but HSTS,
    nosniff and frame denial apply to any HTTPS endpoint. Referrer
    policy + permissions policy close the remaining basics.
    """

    def __init__(self, app: object) -> None:
        self.app = app  # type: ignore[assignment]

    async def __call__(self, scope: object, receive: object, send: object) -> None:
        if not isinstance(scope, dict) or scope.get("type") != "http":
            await self.app(scope, receive, send)  # type: ignore[arg-type]
            return

        async def send_with_headers(message: object) -> None:
            if isinstance(message, dict) and message.get("type") == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append(
                    (b"strict-transport-security", b"max-age=63072000; includeSubDomains")
                )
                headers.append((b"x-content-type-options", b"nosniff"))
                headers.append((b"x-frame-options", b"DENY"))
                headers.append((b"referrer-policy", b"strict-origin-when-cross-origin"))
                headers.append((b"permissions-policy", b"camera=(), geolocation=(), microphone=()"))
                # Hide the framework's identity banner.
                headers.append((b"x-permitted-cross-domain-policies", b"none"))
            await send(message)

        await self.app(scope, receive, send_with_headers)  # type: ignore[arg-type]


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
            )
    app.add_middleware(GzipRequestBodyMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(v1_router, prefix="/api/v1")
    return app


app = create_app()
