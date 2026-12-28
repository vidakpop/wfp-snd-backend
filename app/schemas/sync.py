"""Pydantic v2 request/response models mirroring contracts/sync-batch.schema.json.

CONTRACT INVARIANT (v1.0.0): this module and the JSON Schema are hand-maintained
twins. A contract bump changes BOTH files plus contracts/CONTRACT_VERSION, and
evolution is additive-only (new fields optional, safe server defaults) while
older APKs roam the field.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TransportMethod = Literal["4G_LTE", "OFFICE_WIFI", "HOTSPOT", "USB_OTG", "MICROSD"]

EntityTable = Literal[
    "sessions",
    "media_playback",
    "game_and_quiz_interactions",
    "voluntary_commitments",
    "offline_events",
    "pbw_voice_questions_and_ivr",
    "device_health",
    "attendance_records",
]


class SyncBatchHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sync_batch_uuid: str = Field(min_length=36, max_length=36)
    tablet_device_id: str = Field(pattern=r"^TAB-[A-Z0-9-]+$")
    transport_method: TransportMethod
    initiated_at_local: datetime
    monotonic_ms: int = Field(ge=0)
    boot_sequence_id: int = Field(ge=0)
    app_version: str
    contract_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    content_version: str


class SyncRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_table: EntityTable
    entity_uuid: str = Field(min_length=36, max_length=36)
    payload: dict[str, Any] = Field(
        description=(
            "Verbatim tablet row JSON. MUST carry timestamp_local, monotonic_ms and "
            "boot_sequence_id for clock reconciliation."
        )
    )


class SyncBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    header: SyncBatchHeader
    rows: list[SyncRow] = Field(max_length=250)


class SyncAckResponse(BaseModel):
    batch_uuid: str
    server_received_at_utc: datetime
    clock_skew_offset_sec: int
    accepted: int
    deduped: int
    rejected: int
    ack_token: str
    detail: str | None = None


class DeviceCheckResponse(BaseModel):
    tablet_device_id: str
    device_profile: str
    revoked: bool
    active_package_version: str | None = None
    message: str
