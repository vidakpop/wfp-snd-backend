"""Pydantic v2 schemas for the content registry admin API (modules/assets).

Governance invariants baked into the request shapes:
- audience_track / status / asset_type / language are closed Literals,
  so an invalid value never reaches the DB (honest 422, never a silent
  default).
- sha256 must be a 64-char lowercase hex digest — asset files are
  always integrity-pinned; file_uri must point at an already-uploaded
  file (the registry never fabricates media).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AudienceTrack = Literal["MIL", "HUSBAND", "PBW"]
ModuleStatus = Literal["draft", "review", "published", "retired"]
AssetType = Literal["audio", "video", "image"]
AssetLanguage = Literal["samburu", "sw"]


# ------------------------------------------------------------- responses ----

class ModuleListItem(BaseModel):
    # One registry row with its asset rollup (count + distinct languages).
    module_code: str
    audience_track: AudienceTrack
    title: str
    module_order: int
    status: ModuleStatus
    publishable: bool
    updated_at_utc: datetime
    asset_count: int
    languages: list[str]


class AssetOut(BaseModel):
    # One uploaded asset; file_uri references an uploaded file, never a fabricated one.
    id: str
    module_code: str
    asset_key: str
    asset_type: AssetType
    language: AssetLanguage
    file_uri: str
    sha256: str
    duration_sec: int | None
    size_bytes: int
    updated_at_utc: datetime


class AssetListItem(AssetOut):
    # One asset row joined to its module (GET /admin/assets) so the portal
    # can render the module title/audience without a second round-trip.
    module_title: str
    audience_track: AudienceTrack


class ModuleDetail(BaseModel):
    # Full module record incl. its assets (sorted by asset_key, language).
    module_code: str
    audience_track: AudienceTrack
    title: str
    module_order: int
    status: ModuleStatus
    publishable: bool
    created_at_utc: datetime
    updated_at_utc: datetime
    assets: list[AssetOut]


class PublishResult(BaseModel):
    # The content_packages row the publish created (or refreshed).
    module_code: str
    audience_track: AudienceTrack
    package_version: str
    manifest_sha256: str
    approval_status: str
    asset_count: int


class LanguageAssetCount(BaseModel):
    # Distinct language across module_assets + how many assets use it.
    language: str
    asset_count: int


# -------------------------------------------------------------- requests ----

class ModuleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Stable identifier, uppercase letters/digits/hyphens (MIL01-style).
    module_code: str = Field(min_length=2, max_length=16, pattern=r"^[A-Z0-9-]+$")
    audience_track: AudienceTrack
    title: str = Field(min_length=3, max_length=200)
    module_order: int = Field(ge=1)
    publishable: bool = False


class ModulePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=3, max_length=200)
    module_order: int | None = Field(default=None, ge=1)
    status: ModuleStatus | None = None
    publishable: bool | None = None


class AssetUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Logical role of the asset within the module (welcome_audio, jingle_close).
    asset_key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    asset_type: AssetType
    language: AssetLanguage
    file_uri: str = Field(min_length=1)
    # 64-char lowercase hex digest — integrity-pinned, no exceptions.
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_sec: int | None = Field(default=None, ge=0)
    size_bytes: int = Field(ge=0)
