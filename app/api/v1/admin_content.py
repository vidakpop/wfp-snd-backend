"""Content registry admin API, modules, assets, publish (WFP-EP-1 story 5).

Contract:
- Reads (list/detail/languages) are open to both admin roles; every write
  (create/patch/asset upsert/asset delete/publish) is ROLE_ADMIN only.
- The registry is seeded by migration 0007 with the approved 24-module
  curriculum; audience/status/type/language are closed sets (honest 422
  on anything else, never a silent default).
- Clinical gate: MIL06 stays non-publishable until programme sign-off.
  Any attempt to create it publishable, patch it publishable, or publish
  it gets an honest 422, the gate lives in code, not just in seed data.
- Assets reference uploaded files by URI + sha256 (64 hex chars); upserts
  key on (module_code, asset_key, language) so re-uploading a language
  variant updates in place instead of duplicating. Media is never
  fabricated here, the file must already exist at file_uri. Two paths
  keep that true: POST .../assets/upload streams a multipart file to the
  VPS disk (asset_storage_dir) chunk-by-chunk, never slurped into
  memory, hashing sha256 + counting size on the fly, with a hard cap
  (asset_upload_max_bytes, 413 + partial-file cleanup when exceeded);
  POST .../assets (JSON) remains the bookkeeping endpoint for files that
  already live somewhere reachable. The stored filename is deterministic
  (<asset_key>__<language><ext>, ext whitelisted alnum ≤5 chars), so the
  client filename never touches the path and traversal is impossible.
  Duration extraction is out of scope (no ffprobe dependency): uploaded
  rows carry duration_sec=None until a later story fills it.
- Publish requires status='review' + publishable + at least one asset,
  then mints a content_packages row (the device-facing /packages/latest
  reads that table) with the sha256 of a canonical JSON manifest.
  bundle_url stays empty until the packaging pipeline uploads a bundle.
- Every write is audited (MODULE_CREATED / MODULE_UPDATED / MODULE_PUBLISHED /
  ASSET_UPSERTED / ASSET_DELETED) via the shared audit service.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from anyio import open_file, to_thread
from fastapi import APIRouter, Depends, Form, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    require_admin_role,
)
from app.models import (
    ContentPackage,
    Language,
    Module,
    ModuleAsset,
    ModuleGame,
    ModuleScreen,
)
from app.schemas.admin_content import (
    GAME_LABELS,
    AssetListItem,
    AssetOut,
    AssetUpsertRequest,
    AudienceTrack,
    DeckCard,
    DeckChoice,
    GameAddRequest,
    GameDeck,
    GameOut,
    GamePatchRequest,
    LanguageAddRequest,
    LanguageAssetCount,
    LanguagePatchRequest,
    ModuleCreateRequest,
    ModuleDetail,
    ModuleListItem,
    ModulePatchRequest,
    PublishResult,
    ScreenCreate,
    ScreenOut,
    ScreenRemoved,
    ScreenSlotOut,
    ScreenTemplateOut,
    ScreenUpdate,
    SlotCoverage,
    TextAssetOut,
    TextAssetUpsert,
)
from app.schemas.admin_programme import DeleteResult
from app.services.audit import (
    ASSET_DELETED,
    ASSET_UPSERTED,
    GAME_ADDED,
    GAME_REMOVED,
    GAME_UPDATED,
    LANGUAGE_ADDED,
    LANGUAGE_REMOVED,
    LANGUAGE_UPDATED,
    MODULE_CREATED,
    MODULE_PUBLISHED,
    MODULE_UPDATED,
    SCREEN_CREATED,
    SCREEN_REMOVED,
    SCREEN_UPDATED,
    record,
)
from app.services.content_registry import (
    MIL06_GATE_MESSAGE,
    MIL06_MODULE_CODE,
    block_templates,
)

router = APIRouter(prefix="/admin", tags=["admin-content"])

# Reads open to both admin roles; writes are ADMIN only.
_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)
_admin_write = require_admin_role(ROLE_ADMIN)

# Uploads stream to disk in 1 MiB chunks, the file is never held in memory.
_UPLOAD_CHUNK_BYTES = 1024 * 1024

# Same closed sets the JSON upsert enforces via pydantic Literals; the
# multipart path validates them by hand so form input gets the same
# honest 422s, never a silent default.
_ASSET_KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_LANGUAGES = ("samburu", "sw", "en")
_ASSET_TYPES = ("audio", "video", "image", "document")

# Content types the file endpoint serves, best-effort from the stored
# extension; unknown extensions fall back to the asset_type family default.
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
}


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


def _stored_extension(filename: str | None) -> str:
    """Whitelisted alnum extension (≤5 chars, lowercased) from the original
    upload filename. Only this sanitized fragment ever reaches the stored
    path, the filename itself is never trusted for storage."""
    if not filename or "." not in filename:
        return ""
    ext = filename.rsplit(".", 1)[-1].lower()
    return re.sub(r"[^a-z0-9]", "", ext)[:5]


def _stored_file_uri(module_code: str, file_name: str) -> str:
    """The registry-facing relative storage path, e.g. var/assets/MIL01/x__sw.mp3."""
    return str(PurePosixPath(get_settings().asset_storage_dir, module_code, file_name))


def _local_asset_path(file_uri: str) -> Path | None:
    """Resolve a file_uri to a disk path, but only when it lands inside the
    configured asset storage directory. External URIs (https CDN links
    registered through the JSON endpoint) and traversal attempts both
    return None, this endpoint serves local storage and nothing else."""
    try:
        candidate = Path(file_uri).resolve()
        if candidate.is_relative_to(Path(get_settings().asset_storage_dir).resolve()):
            return candidate
    except OSError:
        return None
    return None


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
    # The clinical gate must hold on EVERY path to 'published', not just
    # the publish endpoint: a direct status patch is the same breach
    # (found while verifying the gate with a live PATCH on prod).
    if module.module_code == MIL06_MODULE_CODE and body.status == "published":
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


@router.post(
    "/modules/{module_code}/assets/upload",
    response_model=AssetOut,
    status_code=status.HTTP_201_CREATED,
    summary=(
        "Upload an asset file to VPS disk and register it (ADMIN only; "
        "streamed to asset_storage_dir, sha256 + size computed on the fly)"
    ),
)
async def upload_asset(
    module_code: str,
    file: UploadFile,
    response: Response,
    asset_key: str = Form(...),
    language: str = Form(...),
    asset_type: str | None = Form(default=None),
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> AssetOut:
    # Closed-set validation the JSON endpoint gets from pydantic; form input
    # gets the same honest 422s here, never a silent default.
    if not _ASSET_KEY_RE.fullmatch(asset_key):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "asset_key must be 1-64 characters of lowercase letters, "
                f"digits or underscores (got {asset_key!r})"
            ),
        )
    if language not in _LANGUAGES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"unsupported language {language!r}, "
                f"must be one of: {', '.join(_LANGUAGES)}"
            ),
        )
    if asset_type is None:
        # Derived from the content-type prefix; anything else is an honest 422.
        content_type = file.content_type or ""
        asset_type = (
            content_type.split("/", 1)[0] if "/" in content_type else ""
        )
        if asset_type not in _ASSET_TYPES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"cannot derive asset_type from content-type {file.content_type!r} "
                    "- upload an audio/*, video/* or image/* file, or supply "
                    "asset_type (audio|video|image|document)"
                ),
            )
    elif asset_type not in _ASSET_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                    f"unsupported asset_type {asset_type!r}, must be "
                    "audio, video, image or document"
                ),
        )

    module = await _get_module_or_404(session, module_code)
    settings = get_settings()
    extension = _stored_extension(file.filename)
    # Deterministic stored path, only validated asset_key/language and the
    # whitelisted extension reach it, so the client filename can never
    # traverse. Uploaded to a .part sibling first so a failed upload never
    # destroys the file an existing row still points at.
    stored_name = f"{asset_key}__{language}" + (f".{extension}" if extension else "")
    module_dir = Path(settings.asset_storage_dir) / module.module_code
    partial_path = module_dir / f".{stored_name}.{secrets.token_hex(8)}.part"
    final_path = module_dir / stored_name
    file_uri = _stored_file_uri(module.module_code, stored_name)

    await to_thread.run_sync(
        lambda: module_dir.mkdir(parents=True, exist_ok=True)
    )
    max_bytes = settings.asset_upload_max_bytes
    digest = hashlib.sha256()
    size_bytes = 0
    oversize = False
    completed = False
    try:
        async with await open_file(partial_path, "wb") as out:
            while chunk := await file.read(_UPLOAD_CHUNK_BYTES):
                size_bytes += len(chunk)
                digest.update(chunk)
                if size_bytes > max_bytes:
                    oversize = True
                    break
                await out.write(chunk)
        if not oversize:
            completed = True
    finally:
        await file.close()
        if not completed:
            # Never leave a partial file behind: oversize, client disconnect
            # or an I/O error all discard what was streamed so far.
            await to_thread.run_sync(lambda: partial_path.unlink(missing_ok=True))
    if oversize:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"uploaded file exceeds the {max_bytes}-byte "
                f"({max_bytes // (1024 * 1024)} MiB) limit, at least "
                f"{size_bytes} bytes received; the partial file was discarded"
            ),
        )
    # All bytes on disk: promote the partial file to its final name.
    await to_thread.run_sync(partial_path.replace, final_path)

    asset = await session.scalar(
        select(ModuleAsset).where(
            ModuleAsset.module_code == module.module_code,
            ModuleAsset.asset_key == asset_key,
            ModuleAsset.language == language,
        )
    )
    created = asset is None
    old_uri = None if asset is None else asset.file_uri
    if asset is None:
        asset = ModuleAsset(
            module_code=module.module_code,
            asset_key=asset_key,
            asset_type=asset_type,
            language=language,
            file_uri=file_uri,
            sha256=digest.hexdigest(),
            duration_sec=None,  # Duration extraction is out of scope (no ffprobe)
            size_bytes=size_bytes,
        )
        session.add(asset)
    else:
        # Upsert key stays fixed; the media facts are replaced in place -
        # including duration_sec (a stale duration for a replaced file
        # would be a lie; it goes back to unknown until measured again).
        asset.asset_type = asset_type
        asset.file_uri = file_uri
        asset.sha256 = digest.hexdigest()
        asset.duration_sec = None
        asset.size_bytes = size_bytes
        response.status_code = status.HTTP_200_OK

    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=ASSET_UPSERTED,
        target=module.module_code,
        detail={
            "asset_key": asset_key,
            "language": language,
            "created": created,
        },
    )
    await session.commit()
    await session.refresh(asset)

    # Post-commit cleanup: when the upsert moved the file to a new path, the
    # old stored file is stale. Only files inside asset storage are touched
    # (an old external URI is left alone), and only after the new row is
    # durable, a failure here leaves an orphan, never a broken reference.
    if old_uri is not None and old_uri != file_uri:
        old_path = _local_asset_path(old_uri)
        if old_path is not None:
            await to_thread.run_sync(lambda: old_path.unlink(missing_ok=True))

    return _asset_out(asset)


@router.post(
    "/modules/{module_code}/assets/text",
    response_model=AssetOut,
    status_code=status.HTTP_201_CREATED,
    summary=(
        "Save typed text as a module document asset (ADMIN only; the "
        "document slots - prompts, transcripts - are authored as text, "
        "not round-tripped through .txt files)"
    ),
)
async def upsert_text_asset(
    module_code: str,
    body: TextAssetUpsert,
    response: Response,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> AssetOut:
    if not _ASSET_KEY_RE.fullmatch(body.asset_key):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "asset_key must be 1-64 characters of lowercase letters, "
                f"digits or underscores (got {body.asset_key!r})"
            ),
        )
    if body.language not in _LANGUAGES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"unsupported language {body.language!r}, "
                f"must be one of: {', '.join(_LANGUAGES)}"
            ),
        )
    module = await _get_module_or_404(session, module_code)
    settings = get_settings()
    # The document slot's canonical extension: text assets are .txt on disk
    # exactly like an uploaded prompts document, so the tablet's resolver
    # treats both paths identically.
    stored_name = f"{body.asset_key}__{body.language}.txt"
    module_dir = Path(settings.asset_storage_dir) / module.module_code
    final_path = module_dir / stored_name
    file_uri = _stored_file_uri(module.module_code, stored_name)

    encoded = body.content.encode("utf-8")
    max_bytes = settings.asset_upload_max_bytes
    if len(encoded) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"text exceeds the {max_bytes}-byte limit "
                f"({len(encoded)} bytes)"
            ),
        )

    await to_thread.run_sync(lambda: module_dir.mkdir(parents=True, exist_ok=True))
    partial_path = module_dir / f".{stored_name}.{secrets.token_hex(8)}.part"
    await to_thread.run_sync(lambda: partial_path.write_bytes(encoded))
    await to_thread.run_sync(partial_path.replace, final_path)

    asset = await session.scalar(
        select(ModuleAsset).where(
            ModuleAsset.module_code == module.module_code,
            ModuleAsset.asset_key == body.asset_key,
            ModuleAsset.language == body.language,
        )
    )
    created = asset is None
    old_uri = None if asset is None else asset.file_uri
    if asset is None:
        asset = ModuleAsset(
            module_code=module.module_code,
            asset_key=body.asset_key,
            asset_type="document",
            language=body.language,
            file_uri=file_uri,
            sha256=hashlib.sha256(encoded).hexdigest(),
            duration_sec=None,
            size_bytes=len(encoded),
        )
        session.add(asset)
    else:
        asset.asset_type = "document"
        asset.file_uri = file_uri
        asset.sha256 = hashlib.sha256(encoded).hexdigest()
        asset.duration_sec = None
        asset.size_bytes = len(encoded)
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
            "via": "text",
        },
    )
    await session.commit()
    await session.refresh(asset)

    if old_uri is not None and old_uri != file_uri:
        old_path = _local_asset_path(old_uri)
        if old_path is not None:
            await to_thread.run_sync(lambda: old_path.unlink(missing_ok=True))

    return _asset_out(asset)


@router.get(
    "/modules/{module_code}/assets/{asset_key}/text",
    response_model=TextAssetOut,
    summary=(
        "Read a document asset's text back (ADMIN only; loads the authoring "
        "textarea with what was saved)"
    ),
)
async def read_text_asset(
    module_code: str,
    asset_key: str,
    language: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> TextAssetOut:
    if language not in _LANGUAGES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"unsupported language {language!r}, "
                f"must be one of: {', '.join(_LANGUAGES)}"
            ),
        )
    await _get_module_or_404(session, module_code)
    asset = await session.scalar(
        select(ModuleAsset).where(
            ModuleAsset.module_code == module_code,
            ModuleAsset.asset_key == asset_key,
            ModuleAsset.language == language,
        )
    )
    if asset is None or asset.asset_type != "document":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no document asset {asset_key!r} for language {language!r}",
        )
    path = _local_asset_path(asset.file_uri)
    if path is None or not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"document file for {asset_key!r} is missing on local storage",
        )
    text = await to_thread.run_sync(path.read_text, "utf-8")
    return TextAssetOut(asset_key=asset_key, language=language, content=text)


@router.delete(
    "/modules/{module_code}/assets/{asset_id}",
    summary=(
        "Remove an asset from a module (ADMIN only); the response names "
        "the served package that went stale when it still referenced "
        "the asset, so the admin knows to republish"
    ),
    response_model=dict[str, str | None],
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
    # A published package's manifest is a FROZEN snapshot: it names this
    # asset by key + language, and packages/latest refuses to serve a
    # package whose assets left the registry. Deleting is ALLOWED (the
    # registry is the live truth and republish snapshots it), but the
    # response names the served package that still references the
    # asset so the admin knows to republish - between the delete and
    # the republish, device syncs keep their already-downloaded
    # content (offline-first) but a NEW sync would 409. Blocking the
    # delete instead would deadlock retirement: a republish can never
    # drop an asset the registry still holds.
    blocking = (
        await session.scalars(
            select(ContentPackage.package_version)
            .where(
                ContentPackage.approval_status == "published",
                ContentPackage.audience_track == module.audience_track,
            )
            .order_by(ContentPackage.created_at_utc.desc())
            .limit(1)
        )
    ).first()
    stale: str | None = None
    if blocking is not None:
        frozen = await session.get(ContentPackage, blocking)
        if frozen is not None:
            try:
                manifest = json.loads(frozen.manifest_json or "{}")
            except json.JSONDecodeError:
                manifest = {}
            if any(
                a.get("asset_key") == asset.asset_key
                and a.get("language") == asset.language
                for a in manifest.get("assets", [])
            ):
                stale = frozen.package_version
    asset_key, language = asset.asset_key, asset.language
    await session.delete(asset)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=ASSET_DELETED,
        target=module.module_code,
        detail={
            "asset_key": asset_key,
            "language": language,
            "stale_published_package": stale,
        },
    )
    await session.commit()
    return {"status": "ok", "stale_published_package": stale}


@router.get(
    "/assets",
    response_model=list[AssetListItem],
    summary=(
        "All registered assets across modules (both admin roles; "
        "updated_at_utc desc, limit 200)"
    ),
)
async def list_assets(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[AssetListItem]:
    rows = (
        await session.execute(
            select(ModuleAsset, Module)
            .join(Module, ModuleAsset.module_code == Module.module_code)
            .order_by(
                ModuleAsset.updated_at_utc.desc(),
                ModuleAsset.module_code,
                ModuleAsset.asset_key,
                ModuleAsset.language,
            )
            .limit(200)
        )
    ).all()
    return [
        AssetListItem(
            id=asset.id,
            module_code=asset.module_code,
            module_title=module.title,
            audience_track=module.audience_track,  # type: ignore[arg-type]  # DB values
            asset_key=asset.asset_key,
            asset_type=asset.asset_type,  # type: ignore[arg-type]  # DB values
            language=asset.language,  # type: ignore[arg-type]  # DB values
            file_uri=asset.file_uri,
            sha256=asset.sha256,
            duration_sec=asset.duration_sec,
            size_bytes=asset.size_bytes,
            updated_at_utc=asset.updated_at_utc,
        )
        for asset, module in rows
    ]


@router.get(
    "/assets/{asset_id}/file",
    response_class=FileResponse,
    summary="Stream an asset's stored file bytes (both admin roles; local storage only)",
)
async def get_asset_file(
    asset_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> FileResponse:
    asset = await session.get(ModuleAsset, asset_id)
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"asset {asset_id!r} not found",
        )
    # Only ever serve files inside asset storage, external URIs (JSON
    # endpoint) and traversal-shaped URIs are refused, not read from disk.
    path = _local_asset_path(asset.file_uri)
    if path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"asset {asset_id!r} has no file on local storage "
                f"(file_uri {asset.file_uri!r})"
            ),
        )
    if not await to_thread.run_sync(path.is_file):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"asset file for {asset_id!r} is missing on disk "
                f"(expected at {asset.file_uri!r})"
            ),
        )
    media_type = _MEDIA_TYPES_BY_EXT.get(
        path.suffix.lstrip(".").lower(),
        _MEDIA_TYPE_BY_FAMILY.get(asset.asset_type, "application/octet-stream"),
    )
    return FileResponse(path, media_type=media_type, filename=path.name)


# --------------------------------------------------------------- publish ----


def _contract_game_deck(module_code: str, game: ModuleGame) -> dict[str, object] | None:
    """Map one stored admin deck onto the tablet contract shape
    (contracts/game-deck.schema.json). Media fields keep the asset KEY
    (the registry's stable reference); the bundle packaging pipeline
    resolves keys to per-language package paths when it fills bundle_url.

    A mapped game whose deck has no cards yet is NOT a deck the engine
    can run: the contract requires at least one card, so it stays out of
    the package until the author fills it. The admin games page says
    exactly that.
    """
    try:
        deck = GameDeck.model_validate(game.deck or {})
    except ValidationError:
        return None
    if len(deck.cards) == 0:
        return None

    template = game.game_code
    if game.game_code == "G03":
        template = "G03_PLATE" if deck.mode == "build_plate" else "G03_CLASSIFY"

    def choice_out(choice: DeckChoice) -> dict[str, object]:
        out: dict[str, object] = {
            "option_id": choice.option_id,
            "image_asset": choice.image_asset_key or "",
        }
        if choice.is_valid is not None:
            out["is_valid"] = choice.is_valid
        if choice.outcome_asset_key:
            out["outcome_asset"] = choice.outcome_asset_key
        if choice.outcome_audio_asset_key:
            out["outcome_audio"] = choice.outcome_audio_asset_key
        return out

    def card_out(index: int, card: DeckCard) -> dict[str, object]:
        out: dict[str, object] = {
            "card_id": card.key,
            "order": card.order if card.order is not None else index,
            "image_asset": card.image_asset_key or "",
        }
        if card.label:
            out["label"] = card.label
        if card.question_audio_asset_key:
            out["question_audio"] = card.question_audio_asset_key
        if card.prompt_text_en:
            out["prompt_text_en"] = card.prompt_text_en
        if card.answer_items_en:
            out["answer_items_en"] = card.answer_items_en
        if card.classify_target is not None:
            out["classify_target"] = card.classify_target
        if card.explanation_audio_asset_key:
            out["explanation_audio"] = card.explanation_audio_asset_key
        if card.choices:
            out["choices"] = [choice_out(c) for c in card.choices]
        if card.action_code:
            out["action_code"] = card.action_code
        if card.age_band is not None:
            out["age_band"] = card.age_band
        return out

    contract: dict[str, object] = {
        "deck_id": f"{module_code}_{game.game_code}_v1.0.0",
        "game_template": template,
        "module_id": module_code,
        "skip_allowed": deck.skip_allowed,
        "aggregate_only": deck.aggregate_only,
        "cards": [card_out(i, c) for i, c in enumerate(deck.cards)],
    }
    if deck.question_en:
        contract["question_en"] = deck.question_en
    if deck.instruction_en:
        contract["instruction_en"] = deck.instruction_en
    if deck.mode is not None:
        contract["mode"] = deck.mode
    if deck.child_age_band is not None:
        contract["child_age_band"] = deck.child_age_band
    return contract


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

    # Game decks travel with the package: every active mapped game whose
    # deck carries at least one card, mapped onto the tablet contract.
    games = (
        await session.scalars(
            select(ModuleGame)
            .where(ModuleGame.module_code == module.module_code, ModuleGame.active)
            .order_by(ModuleGame.order_in_module, ModuleGame.game_code)
        )
    ).all()
    contract_decks = [
        deck
        for game in games
        if (deck := _contract_game_deck(module.module_code, game)) is not None
    ]

    # The flow itself travels with the package: the module's screens in
    # delivery order, each game-capable screen carrying the deck it
    # runs as <MODULE>-<Gxx> (the tablet's parseGameRef shape). An
    # unbound game screen ships without game_ref and the tablet falls
    # back to its fixture deck for that screen, never a broken one.
    # The snapshot freezes composition at publish time; later flow
    # edits land with the NEXT publish.
    screens = (
        await session.scalars(
            select(ModuleScreen)
            .where(ModuleScreen.module_code == module.module_code)
            .order_by(ModuleScreen.block_order)
        )
    ).all()
    # The course-map card row is authoring surface for the module's
    # cover, NOT a session screen: the tablet contract has no
    # module_card block type, and the card renders on the course map
    # before any session. Shipping it would make the tablet reject the
    # whole composed flow, so it never enters the manifest.
    session_screens = [s for s in screens if s.block_type != "module_card"]

    def _screen_game_code(screen: ModuleScreen) -> str | None:
        for slot in screen.slots:
            code = slot.get("game_code")
            if slot.get("type") == "game_ref" and code in GAME_LABELS:
                return str(code)
        return None

    manifest_blocks = [
        {
            "block_id": s.block_id,
            "type": s.block_type,
            "label_en": s.label_en,
            "order": s.block_order,
            **(
                {"game_ref": f"{module.module_code}-{code}"}
                if (code := _screen_game_code(s)) is not None
                else {}
            ),
        }
        for s in session_screens
    ]

    # Canonical manifest: sorted keys, sorted assets, compact separators -
    # the same module state always hashes to the same digest.
    manifest = {
        "module_code": module.module_code,
        "audience_track": module.audience_track,
        "title": module.title,
        "module_order": module.module_order,
        "blocks": manifest_blocks,
        "games": contract_decks,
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
            # Frozen snapshot of the canonical manifest, packages/latest
            # serves THIS, never a recomputation from live module state.
            manifest_json=canonical,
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
        package.manifest_json = canonical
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
            "screens": len(session_screens),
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


# ----------------------------------------------------------------- games ----


def _game_out(game: ModuleGame) -> GameOut:
    return GameOut(
        id=game.id,
        module_code=game.module_code,
        game_code=game.game_code,
        game_label=GAME_LABELS.get(game.game_code, game.game_code),
        deck=game.deck,
        order_in_module=game.order_in_module,
        active=game.active,
        updated_at_utc=game.updated_at_utc,
    )


def _deck_gate(game_code: str, deck: GameDeck) -> HTTPException | None:
    """G05 Family Promise invariants (spec 5.2): skipping MUST be allowed
    and logging MUST be aggregate-only. The tablet asserts the same on
    load; the registry refuses to store a deck the engine would reject.
    """
    if game_code == "G05" and not (deck.skip_allowed and deck.aggregate_only):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "G05 Family Promise decks must allow skipping and log "
                "aggregate counts only. Set skip_allowed and aggregate_only "
                "to true before saving."
            ),
        )
    return None


async def _get_game_or_404(session: AsyncSession, module: Module, game_id: str) -> ModuleGame:
    game = await session.scalar(
        select(ModuleGame).where(
            ModuleGame.id == game_id, ModuleGame.module_code == module.module_code
        )
    )
    if game is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"game {game_id!r} not found on module {module.module_code!r}",
        )
    return game


@router.get(
    "/modules/{module_code}/games",
    response_model=list[GameOut],
    summary="Games mapped to a module, ordered by order_in_module (both roles)",
)
async def list_module_games(
    module_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[GameOut]:
    module = await _get_module_or_404(session, module_code)
    rows = (
        await session.scalars(
            select(ModuleGame)
            .where(ModuleGame.module_code == module.module_code)
            .order_by(ModuleGame.order_in_module, ModuleGame.game_code)
        )
    ).all()
    return [_game_out(g) for g in rows]


@router.post(
    "/modules/{module_code}/games",
    response_model=GameOut,
    status_code=status.HTTP_201_CREATED,
    summary="Map a game template to a module with its deck (ADMIN only)",
)
async def add_module_game(
    module_code: str,
    body: GameAddRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> GameOut:
    module = await _get_module_or_404(session, module_code)
    gate = _deck_gate(body.game_code, body.deck)
    if gate is not None:
        raise gate
    clash = await session.scalar(
        select(ModuleGame).where(
            ModuleGame.module_code == module.module_code,
            ModuleGame.game_code == body.game_code,
        )
    )
    if clash is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{module.module_code} already maps {body.game_code}"
                f" ({GAME_LABELS[body.game_code]})"
            ),
        )
    game = ModuleGame(
        module_code=module.module_code,
        game_code=body.game_code,
        deck=body.deck.model_dump(),
        order_in_module=body.order_in_module,
        active=body.active,
    )
    session.add(game)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=GAME_ADDED,
        target=f"{module.module_code}/{body.game_code}",
        detail={
            "cards": len(body.deck.cards),
            "order_in_module": body.order_in_module,
            "active": body.active,
        },
    )
    await session.commit()
    await session.refresh(game)
    return _game_out(game)


@router.patch(
    "/modules/{module_code}/games/{game_id}",
    response_model=GameOut,
    summary="Edit a mapped game's deck/order/active (ADMIN only)",
)
async def patch_module_game(
    module_code: str,
    game_id: str,
    body: GamePatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> GameOut:
    module = await _get_module_or_404(session, module_code)
    game = await _get_game_or_404(session, module, game_id)
    if body.deck is None and body.order_in_module is None and body.active is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    if body.deck is not None:
        gate = _deck_gate(game.game_code, body.deck)
        if gate is not None:
            raise gate
    changed: list[str] = []
    if body.deck is not None:
        game.deck = body.deck.model_dump()
        changed.append(f"deck({len(body.deck.cards)} cards)")
    if body.order_in_module is not None and body.order_in_module != game.order_in_module:
        game.order_in_module = body.order_in_module
        changed.append("order_in_module")
    if body.active is not None and body.active != game.active:
        game.active = body.active
        changed.append("active")
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=GAME_UPDATED,
        target=f"{module.module_code}/{game.game_code}",
        detail={"fields": changed},
    )
    await session.commit()
    await session.refresh(game)
    return _game_out(game)


@router.delete(
    "/modules/{module_code}/games/{game_id}",
    response_model=DeleteResult,
    summary="Unmap a game from a module (ADMIN only; assets stay)",
)
async def delete_module_game(
    module_code: str,
    game_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    module = await _get_module_or_404(session, module_code)
    game = await _get_game_or_404(session, module, game_id)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=GAME_REMOVED,
        target=f"{module.module_code}/{game.game_code}",
        detail={"cards": len(game.deck.get("cards", []))},
    )
    await session.delete(game)
    await session.commit()
    return DeleteResult(entity="game", code=f"{module.module_code}/{game.game_code}")


# ------------------------------------------------------- module screens ----


@router.get(
    "/modules/{module_code}/screens",
    response_model=list[ScreenOut],
    summary="The module's session-flow blocks in order, with live slot coverage (both roles)",
)
async def list_module_screens(
    module_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[ScreenOut]:
    """The screen map: every block the tablet will show, in delivery
    order, with the slots each block consumes and which uploads fill
    them (per language, keyed by the canonical <field>_<block_id>).
    Coverage is computed live against module_assets, never stored, so
    an upload appears the moment it lands. game_ref slots point at deck
    authoring (game authoring page), not uploads."""
    module = await _get_module_or_404(session, module_code)
    blocks = (
        await session.scalars(
            select(ModuleScreen)
            .where(ModuleScreen.module_code == module.module_code)
            .order_by(ModuleScreen.block_order)
        )
    ).all()
    assets = (
        await session.scalars(
            select(ModuleAsset).where(ModuleAsset.module_code == module.module_code)
        )
    ).all()
    by_key: dict[str, list[ModuleAsset]] = {}
    for a in assets:
        by_key.setdefault(a.asset_key, []).append(a)
    def _slot_out(slot: dict) -> ScreenSlotOut:
        key = slot.get("expected_key")
        game_code = slot.get("game_code")
        return ScreenSlotOut(
            field=str(slot.get("field", "")),
            order=int(slot.get("order", 0)),
            type=str(slot.get("type", "")),
            required=bool(slot.get("required", False)),
            label=str(slot.get("label", str(slot.get("field", "")))),
            expected_key=key,
            game_code=game_code if game_code in GAME_LABELS else None,
            coverage=[
                SlotCoverage(
                    language=a.language,
                    asset_key=a.asset_key,
                    file_uri=a.file_uri,
                    updated_at_utc=a.updated_at_utc,
                )
                for a in sorted(
                    by_key.get(str(key), []),
                    key=lambda x: x.language,
                )
            ],
            children=[_slot_out(child) for child in slot.get("children", [])],
        )

    return [
        ScreenOut(
            block_id=b.block_id,
            block_order=b.block_order,
            block_type=b.block_type,
            label_en=b.label_en,
            slots=[_slot_out(slot) for slot in b.slots],
        )
        for b in blocks
    ]


# ----------------------------------------------- screen flow composition ----
#
# The flow itself is admin-owned now: staff compose a module's session
# the same way they author its content. Templates freeze the slot
# SCHEMA per block kind (contract-versioned); composition (which
# screens, which order, which deck) is data. A published package keeps
# serving its frozen manifest, so edits land with the NEXT publish.


def _next_block_id(module_code: str, existing_ids: list[str]) -> str:
    """MIL01 -> m1 (the seeded convention: audience letter + module
    number, m1-b1..m6-b8); the next free 'mN-bM' after the highest
    existing numeric tail. Suffix letters (m1-b4b) never collide: the
    regex only counts pure numeric tails."""
    match = re.match(r"^([A-Za-z]+)(\d+)$", module_code)
    prefix = (
        f"{match.group(1)[0].lower()}{int(match.group(2))}" if match else module_code.lower()[:10]
    )
    highest = 0
    for block_id in existing_ids:
        tail = re.fullmatch(rf"{re.escape(prefix)}-b(\d+)", block_id)
        if tail:
            highest = max(highest, int(tail.group(1)))
    candidate = f"{prefix}-b{highest + 1}"
    while candidate in existing_ids:  # belt and braces, never in practice
        highest += 1
        candidate = f"{prefix}-b{highest + 1}"
    return candidate


def _slot_keys(slots: list) -> list[str]:
    """Every canonical expected_key a block's slot tree consumes."""
    keys: list[str] = []
    for slot in slots:
        key = slot.get("expected_key")
        if key:
            keys.append(str(key))
        keys.extend(_slot_keys(slot.get("children", [])))
    return keys


async def _screen_or_404(
    session: AsyncSession, module: Module, block_id: str
) -> ModuleScreen:
    screen = (
        await session.scalars(
            select(ModuleScreen).where(
                ModuleScreen.module_code == module.module_code,
                ModuleScreen.block_id == block_id,
            )
        )
    ).first()
    if screen is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"module {module.module_code!r} has no screen {block_id!r}",
        )
    return screen


async def _module_game_codes(session: AsyncSession, module_code: str) -> set[str]:
    rows = await session.scalars(
        select(ModuleGame.game_code).where(ModuleGame.module_code == module_code)
    )
    return set(rows.all())


async def _screen_with_coverage(
    session: AsyncSession, module: Module, screen: ModuleScreen
) -> ScreenOut:
    """The single-screen response shape, identical to the map's rows:
    slots with live coverage computed against module_assets."""
    assets = (
        await session.scalars(
            select(ModuleAsset).where(ModuleAsset.module_code == module.module_code)
        )
    ).all()
    by_key: dict[str, list[ModuleAsset]] = {}
    for a in assets:
        by_key.setdefault(a.asset_key, []).append(a)

    def slot_out(slot: dict) -> ScreenSlotOut:
        key = slot.get("expected_key")
        game_code = slot.get("game_code")
        return ScreenSlotOut(
            field=str(slot.get("field", "")),
            order=int(slot.get("order", 0)),
            type=str(slot.get("type", "")),
            required=bool(slot.get("required", False)),
            label=str(slot.get("label", str(slot.get("field", "")))),
            expected_key=key,
            game_code=game_code if game_code in GAME_LABELS else None,
            coverage=[
                SlotCoverage(
                    language=a.language,
                    asset_key=a.asset_key,
                    file_uri=a.file_uri,
                    updated_at_utc=a.updated_at_utc,
                )
                for a in sorted(by_key.get(str(key), []), key=lambda x: x.language)
            ],
            children=[slot_out(child) for child in slot.get("children", [])],
        )

    return ScreenOut(
        block_id=screen.block_id,
        block_order=screen.block_order,
        block_type=screen.block_type,
        label_en=screen.label_en,
        slots=[slot_out(slot) for slot in screen.slots],
    )


@router.get(
    "/modules/{module_code}/screen-templates",
    response_model=list[ScreenTemplateOut],
    summary="The block types a new screen can be created from (both roles)",
)
async def list_screen_templates(
    module_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[ScreenTemplateOut]:
    """The template picker: every screen kind with its slot schema, so
    staff see what a screen needs before adding it. Templates are
    read-only reference data; the created screen owns its slots."""
    await _get_module_or_404(session, module_code)

    def slot_out(slot: dict) -> ScreenSlotOut:
        return ScreenSlotOut(
            field=str(slot.get("field", "")),
            order=int(slot.get("order", 0)),
            type=str(slot.get("type", "")),
            required=bool(slot.get("required", False)),
            label=str(slot.get("label", str(slot.get("field", "")))),
            expected_key=slot.get("expected_key"),
            game_code=None,  # templates arrive unbound by construction
            coverage=[],
            children=[slot_out(child) for child in slot.get("children", [])],
        )

    return [
        ScreenTemplateOut(
            block_type=str(t["block_type"]),
            label_en=str(t["label_en"]),
            slots=[slot_out(s) for s in t["slots"]],  # type: ignore[arg-type]
        )
        for t in block_templates()
    ]


@router.post(
    "/modules/{module_code}/screens",
    response_model=ScreenOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add a screen to the flow from a template (ADMIN only)",
)
async def create_module_screen(
    module_code: str,
    payload: ScreenCreate,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ScreenOut:
    """Compose a new screen: the block type's frozen slot schema with
    expected_keys rewritten to the new block id, so every upload lands
    against its own canonical keys. position inserts (others shift);
    absent appends. The next publish carries the new screen; the
    previously published package keeps its frozen flow."""
    module = await _get_module_or_404(session, module_code)
    template = next(
        (t for t in block_templates() if str(t["block_type"]) == payload.block_type),
        None,
    )
    if template is None:
        valid = ", ".join(str(t["block_type"]) for t in block_templates())
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"unknown screen type {payload.block_type!r}; valid types: {valid}",
        )

    blocks = list(
        await session.scalars(
            select(ModuleScreen)
            .where(ModuleScreen.module_code == module.module_code)
            .order_by(ModuleScreen.block_order)
        )
    )
    block_id = _next_block_id(
        module.module_code, [b.block_id for b in blocks]
    )
    norm = block_id.replace("-", "_")
    slots = copy.deepcopy(template["slots"])
    for slot in slots:  # type: ignore[union-attr]
        if slot.get("expected_key") is not None:
            slot["expected_key"] = f"{slot['field']}_{norm}"
        for child in slot.get("children", []):
            if child.get("expected_key") is not None:
                child["expected_key"] = f"{child['field']}_{norm}"

    insert_at = payload.position if payload.position is not None else len(blocks) + 1
    insert_at = max(1, min(insert_at, len(blocks) + 1))
    screen = ModuleScreen(
        module_code=module.module_code,
        block_id=block_id,
        block_order=insert_at,
        block_type=payload.block_type,
        label_en=payload.label_en or str(template["label_en"]),
        slots=slots,
    )
    blocks.insert(insert_at - 1, screen)
    for index, block in enumerate(blocks, start=1):
        block.block_order = index
    session.add(screen)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=SCREEN_CREATED,
        target=f"{module.module_code}/{block_id}",
        detail={
            "block_type": payload.block_type,
            "position": insert_at,
            "label_en": screen.label_en,
        },
    )
    await session.commit()
    return await _screen_with_coverage(session, module, screen)


@router.patch(
    "/modules/{module_code}/screens/{block_id}",
    response_model=ScreenOut,
    summary="Rename, move, or re-deck one screen (ADMIN only)",
)
async def patch_module_screen(
    module_code: str,
    block_id: str,
    payload: ScreenUpdate,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ScreenOut:
    """Three independent edits: the label staff see on the rail, the
    delivery position (orders renormalize to 1..n, no gaps), and the
    deck a game-capable screen runs. game_code must name one of the
    module's mapped games; explicit null unbinds (the tablet runs its
    fixture deck for that screen)."""
    module = await _get_module_or_404(session, module_code)
    screen = await _screen_or_404(session, module, block_id)
    changed: dict[str, object] = {}

    if "label_en" in payload.model_fields_set and payload.label_en is not None:
        screen.label_en = payload.label_en
        changed["label_en"] = payload.label_en

    if "game_code" in payload.model_fields_set:
        game_slots = [s for s in screen.slots if s.get("type") == "game_ref"]
        if not game_slots:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"screen {block_id!r} is a {screen.block_type!r} block and "
                    f"runs no deck; game_code does not apply"
                ),
            )
        if payload.game_code is not None:
            mapped = await _module_game_codes(session, module.module_code)
            if payload.game_code not in mapped:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        f"game {payload.game_code!r} is not mapped to module "
                        f"{module.module_code!r}; mapped games: "
                        f"{', '.join(sorted(mapped)) or 'none'}"
                    ),
                )
        # JSON columns do not track in-place mutation: rebuild the slot
        # list and reassign the attribute so the UPDATE actually lands.
        rebound = [dict(s) for s in screen.slots]
        for slot in rebound:
            if slot.get("type") != "game_ref":
                continue
            if payload.game_code is None:
                slot.pop("game_code", None)
            else:
                slot["game_code"] = payload.game_code
        screen.slots = rebound
        changed["game_code"] = payload.game_code

    if payload.position is not None:
        blocks = list(
            await session.scalars(
                select(ModuleScreen)
                .where(ModuleScreen.module_code == module.module_code)
                .order_by(ModuleScreen.block_order)
            )
        )
        others = [b for b in blocks if b.block_id != screen.block_id]
        target = max(1, min(payload.position, len(others) + 1))
        others.insert(target - 1, screen)
        for index, block in enumerate(others, start=1):
            block.block_order = index
        changed["position"] = target

    if not changed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="nothing to change: send label_en, position, or game_code",
        )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=SCREEN_UPDATED,
        target=f"{module.module_code}/{screen.block_id}",
        detail=changed,
    )
    await session.commit()
    return await _screen_with_coverage(session, module, screen)


@router.delete(
    "/modules/{module_code}/screens/{block_id}",
    response_model=ScreenRemoved,
    summary="Remove a screen from the flow (ADMIN only)",
)
async def delete_module_screen(
    module_code: str,
    block_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ScreenRemoved:
    """Remove a screen from the NEXT publish; published packages keep
    their frozen flow. A module must keep at least one screen (the
    tablet contract requires a flow). Uploads already made against the
    screen's canonical keys are NOT deleted: they are reported back as
    orphans so staff can reuse or clean them knowingly."""
    module = await _get_module_or_404(session, module_code)
    screen = await _screen_or_404(session, module, block_id)
    remaining = (
        await session.scalars(
            select(ModuleScreen.id).where(
                ModuleScreen.module_code == module.module_code,
                ModuleScreen.block_id != screen.block_id,
            )
        )
    ).all()
    if not remaining:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"module {module.module_code!r} must keep at least one "
                f"screen; retire the module instead if the flow is gone"
            ),
        )
    keys = _slot_keys(screen.slots)
    orphaned = (
        await session.scalars(
            select(ModuleAsset.asset_key)
            .where(
                ModuleAsset.module_code == module.module_code,
                ModuleAsset.asset_key.in_(keys),
            )
            .distinct()
        )
    ).all() if keys else []
    await session.delete(screen)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=SCREEN_REMOVED,
        target=f"{module.module_code}/{screen.block_id}",
        detail={
            "block_type": screen.block_type,
            "orphaned_asset_keys": list(orphaned),
        },
    )
    await session.commit()
    return ScreenRemoved(block_id=screen.block_id, orphaned_asset_keys=list(orphaned))


# ------------------------------------------------------------- languages ----


@router.get(
    "/languages",
    response_model=list[LanguageAssetCount],
    summary="Governed language catalogue + live asset coverage (both roles)",
)
async def list_languages(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[LanguageAssetCount]:
    """The catalogue table is the source of which languages exist; asset
    counts join in so coverage is real, never assumed. Assets whose
    language never entered the catalogue still surface, the union keeps
    the old asset-derived honesty."""
    counts: dict[str, int] = dict(
        (
            await session.execute(
                select(ModuleAsset.language, func.count())
                .group_by(ModuleAsset.language)
            )
        ).all()
    )
    catalogue = (
        await session.scalars(select(Language).order_by(Language.code))
    ).all()
    rows: list[LanguageAssetCount] = [
        LanguageAssetCount(
            language=lang.code,
            asset_count=counts.pop(lang.code, 0),
            label=lang.label,
            status=lang.status,
            notes=lang.notes,
            updated_at_utc=lang.updated_at_utc,
        )
        for lang in catalogue
    ]
    rows.extend(
        LanguageAssetCount(
            language=code,
            asset_count=count,
            label=code,
            status="active",
            notes="Registered by assets only - not in the governed catalogue.",
            updated_at_utc=None,  # type: ignore[arg-type]
        )
        for code, count in sorted(counts.items())
    )
    return rows


@router.post(
    "/languages",
    response_model=LanguageAssetCount,
    status_code=status.HTTP_201_CREATED,
    summary="Add a language to the catalogue (ADMIN only)",
)
async def add_language(
    body: LanguageAddRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> LanguageAssetCount:
    existing = await session.get(Language, body.code)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Language {body.code!r} already exists in the catalogue.",
        )
    lang = Language(
        code=body.code, label=body.label, status="active", notes=body.notes
    )
    session.add(lang)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=LANGUAGE_ADDED,
        target=body.code,
        detail={"label": body.label},
    )
    await session.commit()
    await session.refresh(lang)
    return LanguageAssetCount(
        language=lang.code,
        asset_count=0,
        label=lang.label,
        status=lang.status,
        notes=lang.notes,
        updated_at_utc=lang.updated_at_utc,
    )


async def _get_language_or_404(session: AsyncSession, code: str) -> Language:
    lang = await session.get(Language, code)
    if lang is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Language {code!r} not found in the catalogue.",
        )
    return lang


@router.patch(
    "/languages/{code}",
    response_model=LanguageAssetCount,
    summary="Edit a language's label/status/notes (ADMIN only)",
)
async def patch_language(
    code: str,
    body: LanguagePatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> LanguageAssetCount:
    lang = await _get_language_or_404(session, code)
    if body.label is None and body.status is None and body.notes is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    changed: list[str] = []
    if body.label is not None:
        lang.label = body.label
        changed.append("label")
    if body.status is not None:
        lang.status = body.status
        changed.append(f"status={body.status}")
    if body.notes is not None:
        lang.notes = body.notes
        changed.append("notes")
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=LANGUAGE_UPDATED,
        target=lang.code,
        detail={"changed": changed},
    )
    await session.commit()
    await session.refresh(lang)
    count = int(
        await session.scalar(
            select(func.count()).where(ModuleAsset.language == lang.code)
        )
        or 0
    )
    return LanguageAssetCount(
        language=lang.code,
        asset_count=count,
        label=lang.label,
        status=lang.status,
        notes=lang.notes,
        updated_at_utc=lang.updated_at_utc,
    )


@router.delete(
    "/languages/{code}",
    response_model=DeleteResult,
    summary="Remove a language from the catalogue (ADMIN only, guarded)",
)
async def delete_language(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    lang = await _get_language_or_404(session, code)
    assets = int(
        await session.scalar(
            select(func.count()).where(ModuleAsset.language == lang.code)
        )
        or 0
    )
    if assets > 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"{assets} registered asset(s) still reference"
                f" {lang.code!r} - retire the language instead of deleting it."
            ),
        )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=LANGUAGE_REMOVED,
        target=lang.code,
        detail={"label": lang.label},
    )
    await session.delete(lang)
    await session.commit()
    return DeleteResult(entity="language", code=lang.code)
