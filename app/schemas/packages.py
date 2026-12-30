"""Tablet-facing content package schemas (GET /api/v1/packages/latest)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class PackageAssetOut(BaseModel):
    """One asset in a published package, joined to its registry row so the
    tablet can stream the bytes and verify the digest."""
    id: str
    asset_key: str
    asset_type: str
    language: str
    sha256: str
    size_bytes: int
    download_url: str


class PackageLatestResponse(BaseModel):
    """up_to_date=true carries ONLY package_version — the tablet already
    holds it, no manifest or asset list is re-sent. A real update carries
    the frozen manifest snapshot plus per-asset download URLs."""
    up_to_date: bool
    package_version: str
    audience_track: str
    manifest_sha256: str
    manifest: dict[str, Any] | None = None
    assets: list[PackageAssetOut] = []
    server_time_utc: str | None = None
