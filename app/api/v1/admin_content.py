"""Content registry admin API — modules, assets, publish (WFP-EP-1 story 5).

Contract:
- Reads (list/detail/languages) are open to both admin roles; every write
  (create/patch/asset upsert/asset delete/publish) is ROLE_ADMIN only.
- The registry is seeded by migration 0007 with the approved 24-module
  curriculum; audience/status/type/language are closed sets (honest 422
  on anything else, never a silent default).
- Clinical gate: MIL06 stays non-publishable until programme sign-off.
  Any attempt to create it publishable, patch it publishable, or publish
  it gets an honest 422 — the gate lives in code, not just in seed data.
- Assets reference uploaded files by URI + sha256 (64 hex chars); upserts
  key on (module_code, asset_key, language) so re-uploading a language
  variant updates in place instead of duplicating. Media is never
  fabricated here — the file must already exist at file_uri.
- Publish requires status='review' + publishable + at least one asset,
  then mints a content_packages row (the device-facing /packages/latest
  reads that table) with the sha256 of a canonical JSON manifest.
  bundle_url stays empty until the packaging pipeline uploads a bundle.
- Every write is audited (MODULE_CREATED / MODULE_UPDATED / MODULE_PUBLISHED /
  ASSET_UPSERTED / ASSET_DELETED) via the shared audit service.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    require_admin_role,
)
from app.models import ContentPackage, Module, ModuleAsset
from app.schemas.admin_content import (
    AssetOut,
    AssetUpsertRequest,
    AudienceTrack,
    LanguageAssetCount,
    ModuleCreateRequest,
    ModuleDetail,
    ModuleListItem,
    ModulePatchRequest,
    PublishResult,
)
from app.services.audit import (
    ASSET_DELETED,
    ASSET_UPSERTED,
    MODULE_CREATED,
    MODULE_PUBLISHED,
    MODULE_UPDATED,
    record,
)
from app.services.content_registry import MIL06_GATE_MESSAGE, MIL06_MODULE_CODE

router = APIRouter(prefix="/admin", tags=["admin-content"])

# Reads open to both admin roles; writes are ADMIN only.
_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)
_admin_write = require_admin_role(ROLE_ADMIN)


# --------------------------------------------------------------- helpers ----


def _mil06_gate() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=MIL06_GATE_MESSAGE,
    )


async def _get_module_or_404(session: AsyncSession, module_code: str) -> Module:
    module = await session.get(Module, module_code)
    if module is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"module {module_code!r} not found",
        )
    return module


async def _order_clash(
    session: AsyncSession, audience_track: str, module_order: int, exclude: str
) -> Module | None:
    return await session.scalar(
        select(Module).where(
            Module.audience_track == audience_track,
            Module.module_order == module_order,
            Module.module_code != exclude,
        )
    )


def _order_taken_detail(order: int, audience: str, by_code: str) -> str:
    return (
        f"module order {order} is already used by {by_code!r} "
        f"in audience track {audience!r}"
    )


def _asset_out(asset: ModuleAsset) -> AssetOut:
    return AssetOut(
        id=asset.id,
        module_code=asset.module_code,
        asset_key=asset.asset_key,
        asset_type=asset.asset_type,  # type: ignore[arg-type]  # DB values
        language=asset.language,  # type: ignore[arg-type]  # DB values
        file_uri=asset.file_uri,
        sha256=asset.sha256,
        duration_sec=asset.duration_sec,
        size_bytes=asset.size_bytes,
        updated_at_utc=asset.updated_at_utc,
    )


async def _module_detail(session: AsyncSession, module: Module) -> ModuleDetail:
    assets = (
        await session.scalars(
            select(ModuleAsset)
            .where(ModuleAsset.module_code == module.module_code)
            .order_by(ModuleAsset.asset_key, ModuleAsset.language)
        )
    ).all()
    return ModuleDetail(
        module_code=module.module_code,
        audience_track=module.audience_track,  # type: ignore[arg-type]  # DB values
        title=module.title,
        module_order=module.module_order,
        status=module.status,  # type: ignore[arg-type]  # DB values
        publishable=module.publishable,
        created_at_utc=module.created_at_utc,
        updated_at_utc=module.updated_at_utc,
        assets=[_asset_out(a) for a in assets],
    )


# ---------------------------------------------------------------- modules ----


@router.get(
    "/modules",
    response_model=list[ModuleListItem],
    summary="Registry list (?audience_track= filter) with asset counts + languages",
)
async def list_modules(
    audience_track: AudienceTrack | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[ModuleListItem]:
    asset_counts = dict(
        (
            await session.execute(
                select(ModuleAsset.module_code, func.count()).group_by(
                    ModuleAsset.module_code
                )
            )
        ).all()
    )
    languages: dict[str, set[str]] = {}
    for module_code, language in (
        await session.execute(
            select(ModuleAsset.module_code, ModuleAsset.language).distinct()
        )
    ).all():
        languages.setdefault(module_code, set()).add(language)

    stmt = select(Module).order_by(Module.audience_track, Module.module_order)
    if audience_track is not None:
        stmt = stmt.where(Module.audience_track == audience_track)
    modules = (await session.scalars(stmt)).all()
    return [
        ModuleListItem(
            module_code=m.module_code,
            audience_track=m.audience_track,  # type: ignore[arg-type]  # DB values
            title=m.title,
            module_order=m.module_order,
            status=m.status,  # type: ignore[arg-type]  # DB values
            publishable=m.publishable,
            updated_at_utc=m.updated_at_utc,
            asset_count=asset_counts.get(m.module_code, 0),
            languages=sorted(languages.get(m.module_code, set())),
        )
        for m in modules
    ]


@router.post(
    "/modules",
    response_model=ModuleDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Create a registry module (ADMIN only; unique code + per-audience order)",
)
async def create_module(
    body: ModuleCreateRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ModuleDetail:
    if body.module_code == MIL06_MODULE_CODE and body.publishable:
        raise _mil06_gate()
    if await session.get(Module, body.module_code) is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"module code {body.module_code!r} already exists",
        )
    clash = await _order_clash(
        session, body.audience_track, body.module_order, exclude=body.module_code
    )
    if clash is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_order_taken_detail(
                body.module_order, body.audience_track, clash.module_code
            ),
        )
    module = Module(
        module_code=body.module_code,
        audience_track=body.audience_track,
        title=body.title,
        module_order=body.module_order,
        status="draft",
        publishable=body.publishable,
    )
    session.add(module)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=MODULE_CREATED,
        target=module.module_code,
        detail={
            "audience_track": body.audience_track,
            "module_order": body.module_order,
        },
    )
    await session.commit()
    await session.refresh(module)
    return await _module_detail(session, module)


@router.get(
    "/modules/{module_code}",
    response_model=ModuleDetail,
    summary="One module incl. its assets (asset_key/language sorted)",
)
async def get_module(
    module_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> ModuleDetail:
    module = await _get_module_or_404(session, module_code)
    return await _module_detail(session, module)


@router.patch(
    "/modules/{module_code}",
    response_model=ModuleDetail,
    summary="Patch title/order/status/publishable (ADMIN only; MIL06 gate enforced)",
)
async def patch_module(
    module_code: str,
    body: ModulePatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ModuleDetail:
    module = await _get_module_or_404(session, module_code)
    if (
        body.title is None
        and body.module_order is None
        and body.status is None
        and body.publishable is None
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    if module.module_code == MIL06_MODULE_CODE and body.publishable is True:
        raise _mil06_gate()

    changed: list[str] = []
    if body.title is not None and body.title != module.title:
        module.title = body.title
        changed.append("title")
    if body.module_order is not None and body.module_order != module.module_order:
        clash = await _order_clash(
            session, module.audience_track, body.module_order, exclude=module.module_code
        )
        if clash is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_order_taken_detail(
                    body.module_order, module.audience_track, clash.module_code
                ),
            )
        module.module_order = body.module_order
        changed.append("module_order")
    if body.status is not None and body.status != module.status:
        module.status = body.status
        changed.append("status")
    if body.publishable is not None and body.publishable != module.publishable:
        module.publishable = body.publishable
        changed.append("publishable")

    if changed:
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=MODULE_UPDATED,
            target=module.module_code,
            detail={"fields": sorted(changed)},
        )
    await session.commit()
    await session.refresh(module)
    return await _module_detail(session, module)


# ---------------------------------------------------------------- assets ----


@router.post(
    "/modules/{module_code}/assets",
    response_model=AssetOut,
    status_code=status.HTTP_201_CREATED,
    summary="Upsert an asset (ADMIN only; key = module_code + asset_key + language)",
)
async def upsert_asset(
    module_code: str,
    body: AssetUpsertRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> AssetOut:
    module = await _get_module_or_404(session, module_code)
    asset = await session.scalar(
        select(ModuleAsset).where(
            ModuleAsset.module_code == module.module_code,
            ModuleAsset.asset_key == body.asset_key,
            ModuleAsset.language == body.language,
        )
    )
    created = asset is None
    if asset is None:
        asset = ModuleAsset(
            module_code=module.module_code,
            asset_key=body.asset_key,
            asset_type=body.asset_type,
            language=body.language,
            file_uri=body.file_uri,
            sha256=body.sha256,
            duration_sec=body.duration_sec,
            size_bytes=body.size_bytes,
        )
        session.add(asset)
    else:
        # Upsert key stays fixed; the media facts are replaced in place.
        asset.asset_type = body.asset_type
        asset.file_uri = body.file_uri
        asset.sha256 = body.sha256
        asset.duration_sec = body.duration_sec
        asset.size_bytes = body.size_bytes
        response.status_code = status.HTTP_200_OK

    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=ASSET_UPSERTED,
        target=module.module_code,
        detail={
            "asset_key": body.asset_key,
            "language": body.language,
            "created": created,
        },
    )
    await session.commit()
    await session.refresh(asset)
    return _asset_out(asset)


@router.delete(
    "/modules/{module_code}/assets/{asset_id}",
    summary="Remove an asset from a module (ADMIN only)",
)
async def delete_asset(
    module_code: str,
    asset_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> dict[str, str]:
    module = await _get_module_or_404(session, module_code)
    asset = await session.scalar(
        select(ModuleAsset).where(
            ModuleAsset.id == asset_id,
            ModuleAsset.module_code == module.module_code,
        )
    )
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"asset {asset_id!r} not found on module {module_code!r}",
        )
    asset_key, language = asset.asset_key, asset.language
    await session.delete(asset)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=ASSET_DELETED,
        target=module.module_code,
        detail={"asset_key": asset_key, "language": language},
    )
    await session.commit()
    return {"status": "ok"}


# --------------------------------------------------------------- publish ----


@router.post(
    "/modules/{module_code}/publish",
    response_model=PublishResult,
    summary="Publish to content_packages (ADMIN only; review + publishable + assets)",
)
async def publish_module(
    module_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> PublishResult:
    module = await _get_module_or_404(session, module_code)
    if module.module_code == MIL06_MODULE_CODE:
        raise _mil06_gate()
    if module.status != "review":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"module {module_code!r} must be in review before publishing "
                f"(current status: {module.status!r})"
            ),
        )
    if not module.publishable:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"module {module_code!r} is not publishable",
        )
    assets = (
        await session.scalars(
            select(ModuleAsset)
            .where(ModuleAsset.module_code == module.module_code)
            .order_by(ModuleAsset.asset_key, ModuleAsset.language)
        )
    ).all()
    if not assets:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"module {module_code!r} has no assets to publish",
        )

    # Canonical manifest: sorted keys, sorted assets, compact separators —
    # the same module state always hashes to the same digest.
    manifest = {
        "module_code": module.module_code,
        "audience_track": module.audience_track,
        "title": module.title,
        "module_order": module.module_order,
        "assets": [
            {
                "asset_key": a.asset_key,
                "asset_type": a.asset_type,
                "language": a.language,
                "file_uri": a.file_uri,
                "sha256": a.sha256,
                "duration_sec": a.duration_sec,
                "size_bytes": a.size_bytes,
            }
            for a in assets
        ],
    }
    canonical = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    manifest_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    now = datetime.now(UTC)
    package_version = f"{module.audience_track}-{module.module_code}-v{now:%Y%m%dT%H%M%SZ}"

    package = await session.get(ContentPackage, package_version)
    if package is None:
        package = ContentPackage(
            package_version=package_version,
            audience_track=module.audience_track,
            manifest_sha256=manifest_sha256,
            # The bundle packaging pipeline fills this; never fabricated here.
            bundle_url=None,
            approval_status="published",
            publishable=True,
        )
        session.add(package)
    else:
        # Same-second republish refreshes the row in place (idempotent).
        package.audience_track = module.audience_track
        package.manifest_sha256 = manifest_sha256
        package.approval_status = "published"
        package.publishable = True

    module.status = "published"
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=MODULE_PUBLISHED,
        target=module.module_code,
        detail={
            "package_version": package_version,
            "manifest_sha256": manifest_sha256,
            "assets": len(assets),
        },
    )
    await session.commit()
    return PublishResult(
        module_code=module.module_code,
        audience_track=module.audience_track,  # type: ignore[arg-type]  # DB values
        package_version=package_version,
        manifest_sha256=manifest_sha256,
        approval_status="published",
        asset_count=len(assets),
    )


# ------------------------------------------------------------- languages ----


@router.get(
    "/languages",
    response_model=list[LanguageAssetCount],
    summary="Distinct asset languages + per-language asset counts (both roles)",
)
async def list_languages(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[LanguageAssetCount]:
    rows = (
        await session.execute(
            select(ModuleAsset.language, func.count())
            .group_by(ModuleAsset.language)
            .order_by(ModuleAsset.language)
        )
    ).all()
    return [
        LanguageAssetCount(language=language, asset_count=int(count))
        for language, count in rows
    ]
