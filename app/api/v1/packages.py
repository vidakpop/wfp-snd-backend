"""Content package delivery — the tablet-facing read side of the content
pipeline (spec A09, package hot-swap).

A published package is an immutable snapshot: `manifest_json` froze the
canonical manifest at publish time (migration 0012), and this module serves
THAT, never a recomputation from live module state. A tablet asks for the
latest package for its device profile, compares `package_version` with what
it already holds, and downloads only when the server says something newer
exists. Asset bytes stream from the same `asset_storage_dir` the admin
upload wrote them to — nothing is copied or re-derived.

Auth: per-device JWT (require_device validates token, device existence and
revocation on every call). The tablet also runs /auth/device-check on
launch, so a revoked device learns its fate immediately.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.security import Principal, require_device
from app.models import ContentPackage, ModuleAsset, TabletDevice
from app.schemas.packages import (
    PackageAssetOut,
    PackageLatestResponse,
)

router = APIRouter(prefix="/packages", tags=["packages"])

# Device profile -> audience tracks it may pull. Facilitator tablets run
# the MIL and HUSBAND group pathways; household tablets run PBW.
PROFILE_TRACKS: dict[str, tuple[str, ...]] = {
    "FACILITATOR": ("MIL", "HUSBAND"),
    "HOUSEHOLD": ("PBW",),
}


def _local_asset_path(file_uri: str) -> Path | None:
    """Resolve a stored file_uri to a local path inside asset storage —
    the same containment rule the admin file endpoint enforces."""
    if not file_uri:
        return None
    candidate = Path(file_uri)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    resolved = candidate.resolve()
    if resolved.is_relative_to(Path(get_settings().asset_storage_dir).resolve()):
        return resolved
    return None


async def _resolve_assets(
    session: AsyncSession, manifest: dict[str, Any]
) -> list[PackageAssetOut]:
    """Join the manifest's asset entries to their registry rows so each
    carries an id + download URL. Manifest order is preserved."""
    module_code = str(manifest.get("module_code", ""))
    rows: dict[tuple[str, str], ModuleAsset] = {}
    for a in manifest.get("assets", []):
        key = (str(a.get("asset_key")), str(a.get("language")))
        rows.setdefault(key, None)  # placeholder, filled below
    found = (
        await session.scalars(
            select(ModuleAsset).where(ModuleAsset.module_code == module_code)
        )
    ).all()
    by_key = {(a.asset_key, a.language): a for a in found}
    out: list[PackageAssetOut] = []
    for a in manifest.get("assets", []):
        key = (str(a.get("asset_key")), str(a.get("language")))
        row = by_key.get(key)
        if row is None:
            # An asset deleted after publish — the package row still names
            # it, but there is nothing to serve. Surface it honestly.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"published asset {key[0]!r} ({key[1]}) is missing from "
                    f"the registry for module {module_code!r} — republish "
                    f"the module to fix the package"
                ),
            )
        out.append(
            PackageAssetOut(
                id=row.id,
                asset_key=row.asset_key,
                asset_type=row.asset_type,
                language=row.language,
                sha256=row.sha256,
                size_bytes=row.size_bytes,
                download_url=f"/api/v1/packages/assets/{row.id}/file",
            )
        )
    return out


@router.get(
    "/latest",
    response_model=PackageLatestResponse,
    summary="Latest published package for this tablet (device auth)",
)
async def packages_latest(
    profile: str = "FACILITATOR",
    current: str | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_device),
) -> PackageLatestResponse:
    tracks = PROFILE_TRACKS.get(profile.upper())
    if tracks is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"unknown device profile {profile!r} — must be FACILITATOR or HOUSEHOLD",
        )
    device = await session.get(TabletDevice, principal.subject)
    assert device is not None  # require_device verified existence
    if device.device_profile.upper() != profile.upper():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"device {device.tablet_device_id!r} is profiled "
                f"{device.device_profile!r}, not {profile!r}"
            ),
        )

    package = (
        await session.scalars(
            select(ContentPackage)
            .where(
                ContentPackage.audience_track.in_(tracks),
                ContentPackage.approval_status == "published",
            )
            .order_by(ContentPackage.created_at_utc.desc())
            .limit(1)
        )
    ).first()

    if package is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="no published content package for this device profile yet",
        )

    if current is not None and current == package.package_version:
        return PackageLatestResponse(
            up_to_date=True,
            package_version=package.package_version,
            audience_track=package.audience_track,
            manifest_sha256=package.manifest_sha256,
            assets=[],
        )

    try:
        manifest = json.loads(package.manifest_json or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"package {package.package_version!r} has a corrupt manifest snapshot",
        ) from exc
    if not manifest:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"package {package.package_version!r} predates manifest "
                f"snapshots — republish the module to serve it to tablets"
            ),
        )

    assets = await _resolve_assets(session, manifest)
    # Serving implies the device should move to this version; the tablet
    # records its own local content version when the download completes.
    return PackageLatestResponse(
        up_to_date=False,
        package_version=package.package_version,
        audience_track=package.audience_track,
        manifest_sha256=package.manifest_sha256,
        manifest=manifest,
        assets=assets,
        server_time_utc=datetime.now(UTC).isoformat(),
    )


_MEDIA_TYPES_BY_EXT = {
    "pdf": "application/pdf",
    "vtt": "text/vtt",
    "txt": "text/plain",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "mkv": "video/x-matroska",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}
_MEDIA_TYPE_BY_FAMILY = {
    "audio": "audio/mpeg",
    "video": "video/mp4",
    "image": "image/png",
    "document": "application/pdf",
}


@router.get(
    "/assets/{asset_id}/file",
    summary="Stream one published asset's bytes (device auth)",
)
async def package_asset_file(
    asset_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_device),
) -> FileResponse:
    asset = await session.get(ModuleAsset, asset_id)
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"asset {asset_id!r} not found",
        )
    path = _local_asset_path(asset.file_uri)
    if path is None or not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"asset file for {asset_id!r} is missing on local storage "
                f"(file_uri {asset.file_uri!r})"
            ),
        )
    ext = path.suffix.lstrip(".").lower()
    media_type = _MEDIA_TYPES_BY_EXT.get(
        ext, _MEDIA_TYPE_BY_FAMILY.get(asset.asset_type, "application/octet-stream")
    )
    return FileResponse(path, media_type=media_type, filename=path.name)
