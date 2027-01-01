"""Pydantic v2 schemas for the content registry admin API (modules/assets).

Governance invariants baked into the request shapes:
- audience_track / status / asset_type / language are closed Literals,
  so an invalid value never reaches the DB (honest 422, never a silent
  default).
- sha256 must be a 64-char lowercase hex digest, asset files are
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
AssetLanguage = Literal["samburu", "sw", "en"]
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


class TextAssetUpsert(BaseModel):
    """Document slots authored as text: the prompts and transcripts the
    admin types land on disk as the same .txt an upload would produce, so
    the tablet's package resolver never learns a second path."""

    model_config = ConfigDict(extra="forbid")

    asset_key: str = Field(min_length=1, max_length=64)
    language: AssetLanguage
    # Prompts are one-per-line; transcripts are free prose. The endpoint
    # stores the bytes verbatim, normalisation is the author's choice.
    content: str = Field(min_length=1, max_length=100_000)


class TextAssetOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_key: str
    language: AssetLanguage
    content: str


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
    slots are filled by deck authoring (not uploads); their game_code
    names WHICH of the module's mapped decks this screen runs (None =
    unbound, the tablet falls back to its fixture deck for the screen).
    Media slots carry their LMS-style attachments as ordered children,
    a transcript (and for video, WebVTT captions) bound to that exact
    media file, not free-floating."""

    field: str
    order: int
    type: str  # audio | video | image | document | game_ref
    required: bool
    label: str
    expected_key: str | None
    game_code: GameCode | None = None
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


class ScreenTemplateOut(BaseModel):
    """A screen template: the block type a new screen is created from,
    with the slot schema every screen of that kind carries. The
    template's own numbering-free label is the default screen label."""

    block_type: str
    label_en: str
    slots: list[ScreenSlotOut]


class ScreenCreate(BaseModel):
    """Compose a new screen into the module's flow. position is the
    1-based delivery slot the screen should occupy; absent means append
    at the end. The label defaults to the template's kind label."""

    block_type: str = Field(min_length=1, max_length=32)
    label_en: str | None = Field(default=None, min_length=1, max_length=120)
    position: int | None = Field(default=None, ge=1)


class ScreenUpdate(BaseModel):
    """Rename, move, or bind a screen's deck. game_code must name one
    of the module's mapped games; explicit null clears the binding and
    the screen runs its bundled fixture deck."""

    label_en: str | None = Field(default=None, min_length=1, max_length=120)
    position: int | None = Field(default=None, ge=1)
    game_code: GameCode | None = None


class ScreenRemoved(BaseModel):
    """A deleted screen plus the uploads it left behind. Assets are
    never cascade-deleted: their canonical keys stay in the registry,
    the coverage view shows them as orphans, and staff decide."""

    block_id: str
    orphaned_asset_keys: list[str]


class LanguageAssetCount(BaseModel):
    """Catalogue row: the governed language plus its live asset coverage.
    The first two fields kept their names from the asset-derived version -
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
    # 64-char lowercase hex digest, integrity-pinned, no exceptions.
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_sec: int | None = Field(default=None, ge=0)
    size_bytes: int = Field(ge=0)


# ------------------------------------------------------------ game decks ----

class DeckChoice(BaseModel):
    """One answer option on a card (G02 What Happens Next outcomes, G04
    Who Can Help helper picks). Media fields reference module_assets by
    asset key; the packager resolves them per language when the module
    is published."""

    model_config = ConfigDict(extra="forbid")

    option_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    image_asset_key: str | None = Field(default=None, max_length=64)
    # G04 multi-select: several helpers can be valid at once, the deck
    # says which; never a single "correct" answer.
    is_valid: bool | None = None
    # G02: the choice-specific illustrated or spoken outcome.
    outcome_asset_key: str | None = Field(default=None, max_length=64)
    outcome_audio_asset_key: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=240)


class DeckCard(BaseModel):
    """One card in a game deck, the authoring mirror of the tablet
    contract (contracts/game-deck.schema.json). The five templates share
    this shape and read the fields their engine needs:

    G01 Flip & Discover   image front; question audio + reveal stack
    G02 What Happens Next scenario audio + choices (outcome per choice)
    G03 Classification    item cards; classify_target = Go/Grow/Glow
    G04 Who Can Help?     helper choices with is_valid, no single correct
    G05 Family Promise    commitment cards, action_code per choice

    Media fields reference module_assets by asset_key (per language on
    upload); text fields are authoring metadata, never participant-facing
    copy that programme approval hasn't cleared."""

    model_config = ConfigDict(extra="forbid")

    # Stable card identity across restarts (the tablet persists
    # discovered state against it) and within the deck.
    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    # Explicit order wins; None means the card keeps its list position.
    order: int | None = Field(default=None, ge=0)
    # Short display label: the card's on-tablet caption (design p12:
    # "Enough food"), also shown in the admin table.
    label: str | None = Field(default=None, max_length=64)
    image_asset_key: str | None = Field(default=None, max_length=64)
    question_audio_asset_key: str | None = Field(default=None, max_length=64)
    prompt_text_en: str | None = Field(default=None, max_length=400)
    # Reveal stack for flip cards (design p13 reveal state).
    answer_items_en: list[str] = Field(default_factory=list, max_length=12)
    # G03 classify bucket; wrong choice opens a supportive explanation,
    # never a penalty.
    classify_target: Literal["GO", "GROW", "GLOW"] | None = None
    explanation_audio_asset_key: str | None = Field(default=None, max_length=64)
    choices: list[DeckChoice] = Field(default_factory=list, max_length=12)
    # G05 household action, e.g. ACT_WATER. Selection resets immediately;
    # prior choice never left visible.
    action_code: str | None = Field(default=None, max_length=32, pattern=r"^[A-Z0-9_]+$")
    # MIL05 care-plan cards filter by age band before rendering.
    age_band: Literal["under_6m", "6_to_23m", "24m_plus"] | None = None
    # Free-form authoring note (facilitation tip, media status...).
    note: str | None = Field(default=None, max_length=240)


class GameDeck(BaseModel):
    """Deck manifest for one game activity, the authoring mirror of the
    tablet contract. instruction_audio_asset_key plays the spoken prompt
    before the first card; mode selects the engine behaviour for
    templates that have more than one; categories list the buckets a
    classification game sorts into (empty for free-form games).

    G05 Family Promise decks MUST carry skip_allowed and aggregate_only
    true (spec 5.2), the API refuses anything else."""

    model_config = ConfigDict(extra="forbid")

    # Screen copy the tablet renders as the game's headings (design p12:
    # "What makes a happy family?" / "Choose a picture and tell the group
    # what it means to you."). Optional: the tablet keeps its template
    # headings when a deck does not carry them.
    question_en: str | None = Field(default=None, max_length=160)
    instruction_en: str | None = Field(default=None, max_length=240)
    instruction_audio_asset_key: str | None = Field(default=None, max_length=64)
    mode: (
        Literal[
            "multiple_valid_no_correct",
            "flip_and_discover",
            "choose_outcome",
            "classify_one_by_one",
            "build_plate",
            "multi_select_helpers",
            "promise",
        ]
        | None
    ) = None
    child_age_band: Literal["under_6m", "6_to_23m", "24m_plus"] | None = None
    skip_allowed: bool = False
    aggregate_only: bool = False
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
