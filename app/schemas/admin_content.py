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
AssetType = Literal["audio", "video", "image", "document"]
AssetLanguage = Literal["samburu", "sw"]
GameCode = Literal["G01", "G02", "G03", "G04", "G05"]

# Human labels for the five reusable game templates (developer brief v1.2).
GAME_LABELS: dict[str, str] = {
    "G01": "Flip & Discover",
    "G02": "What Happens Next?",
    "G03": "Food Classification / Healthy Plate",
    "G04": "Who Can Help?",
    "G05": "Family Promise",
}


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


class SlotCoverage(BaseModel):
    language: str
    asset_key: str
    file_uri: str
    updated_at_utc: datetime


class ScreenSlotOut(BaseModel):
    """One slot a screen block consumes, in authoring order. game_ref
    slots are filled by deck authoring (not uploads). Media slots
    carry their LMS-style attachments as ordered children — a transcript
    (and for video, WebVTT captions) bound to that exact media file,
    not free-floating."""

    field: str
    order: int
    type: str  # audio | video | image | document | game_ref
    required: bool
    label: str
    expected_key: str | None
    coverage: list[SlotCoverage]
    children: list[ScreenSlotOut] = []


class ScreenOut(BaseModel):
    """One block of the module's session flow, in delivery order, with
    each slot's live upload coverage (computed, never stored)."""

    block_id: str
    block_order: int
    block_type: str
    label_en: str
    slots: list[ScreenSlotOut]


class LanguageAssetCount(BaseModel):
    """Catalogue row: the governed language plus its live asset coverage.
    The first two fields kept their names from the asset-derived version —
    the portal reads them; the rest is the governance the catalogue adds."""
    language: str
    asset_count: int
    label: str
    status: str  # active | retired
    notes: str
    # None only for asset-only rows that predate the catalogue.
    updated_at_utc: datetime | None


class LanguageAddRequest(BaseModel):
    code: str = Field(min_length=2, max_length=16, pattern=r"^[a-z0-9_-]+$")
    label: str = Field(min_length=2, max_length=64)
    notes: str = Field(default="", max_length=500)


class LanguagePatchRequest(BaseModel):
    label: str | None = Field(default=None, min_length=2, max_length=64)
    status: Literal["active", "retired"] | None = None
    notes: str | None = Field(default=None, max_length=500)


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


# ------------------------------------------------------------ game decks ----

class DeckCard(BaseModel):
    """One card in a game deck. The five templates share this shape:

    G01 Flip & Discover   image front, reveal audio/text on the back
    G02 What Happens Next scenario audio + option cards (category = answer)
    G03 Classification   item cards; category = Go/Grow/Glow bucket
    G04 Who Can Help?     helper cards; multi-select, no single "correct"
    G05 Family Promise    commitment cards the household chooses from

    Keys reference module_assets (uploaded media, per language); text
    fields are authoring metadata, never participant-facing copy that
    programme approval hasn't cleared.
    """

    model_config = ConfigDict(extra="forbid")

    # Stable card key within the deck (g01_card_01, food_ugali…).
    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    # Short authoring label shown in the admin table (not tablet copy).
    label: str | None = Field(default=None, max_length=120)
    image_asset_key: str | None = Field(default=None, max_length=64)
    audio_asset_key: str | None = Field(default=None, max_length=64)
    # Classification bucket / answer group (G02 options, G03 buckets).
    category: str | None = Field(default=None, max_length=64)
    # Free-form authoring note (facilitation tip, media status…).
    note: str | None = Field(default=None, max_length=240)


class GameDeck(BaseModel):
    """Deck manifest for one game activity. instruction_audio_asset_key
    plays the spoken prompt before the first card; categories list the
    buckets a classification game sorts into (empty for free-form games)."""

    model_config = ConfigDict(extra="forbid")

    instruction_audio_asset_key: str | None = Field(default=None, max_length=64)
    categories: list[str] = Field(default_factory=list, max_length=12)
    cards: list[DeckCard] = Field(min_length=0, max_length=60)


class GameOut(BaseModel):
    id: str
    module_code: str
    game_code: GameCode
    game_label: str
    deck: GameDeck
    order_in_module: int
    active: bool
    updated_at_utc: datetime


class GameAddRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_code: GameCode
    deck: GameDeck
    order_in_module: int = Field(default=1, ge=1)
    active: bool = True


class GamePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deck: GameDeck | None = None
    order_in_module: int | None = Field(default=None, ge=1)
    active: bool | None = None
