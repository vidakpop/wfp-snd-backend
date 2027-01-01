"""Content registry: module/asset admin CRUD, MIL06 gate, publish flow.

Isolated per-test database (conftest), no Neon mutation. The canonical
24-module seed (app/services/content_registry.MODULE_SEED_ROWS, the exact
rows migration 0007 inserts into every environment) is applied per test,
so list/filter/gate behaviour runs against the real registry shape. The
approved titles are also asserted verbatim here: content governance means
no invented or reworded curriculum copy can slip into the seed unnoticed.
"""

from __future__ import annotations

import re

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_admin_token,
    create_device_token,
)
from app.models import AuditLog, ContentPackage, Module
from app.services.content_registry import (
    MIL06_GATE_MESSAGE,
    seed_languages,
    seed_modules,
)
from tests.conftest import TEST_DEVICE

ADMIN_API = "/api/v1/admin"

# Valid lowercase-hex digests for asset payloads ("a"*64 is real hex).
SHA_A = "a" * 64
SHA_B = "b" * 64

# The approved master curriculum, verbatim (order = audience_track, module_order).
EXPECTED_REGISTRY = [
    ("HUSB01", "HUSBAND", 1, "Family vision and using mobile money for family nutrition"),
    ("HUSB02", "HUSBAND", 2, "Strong mother, healthy baby"),
    ("HUSB03", "HUSBAND", 3, "How fathers support good family nutrition every day"),
    ("HUSB04", "HUSBAND", 4, "Planning for a safe pregnancy and healthy child"),
    ("HUSB05", "HUSBAND", 5, "Healthy borrowing for the family"),
    ("HUSB06", "HUSBAND", 6, "How do we protect the women who give life?"),
    ("MIL01", "MIL", 1, "Our Vision for a Happy, Healthy Family"),
    ("MIL02", "MIL", 2, "Nutrition support for a healthy mother and a growing baby"),
    ("MIL03", "MIL", 3, "Sharing the work, supporting the mother"),
    ("MIL04", "MIL", 4, "Care that protects mother and baby"),
    ("MIL05", "MIL", 5, "Caring for young children"),
    ("MIL06", "MIL", 6, "Recognising illness and seeking care for young children"),
    ("PBW01", "PBW", 1, "Family vision and tablet care"),
    ("PBW02", "PBW", 2, "Getting ready for M-PESA registration"),
    ("PBW03", "PBW", 3, "Your phone is your bank"),
    ("PBW04", "PBW", 4, "What can 300 KES buy?"),
    ("PBW05", "PBW", 5, "Buying nutritious foods at the market"),
    ("PBW06", "PBW", 6, "Savings for goals"),
    ("PBW07", "PBW", 7, "Planning ahead for health and emergencies"),
    ("PBW08", "PBW", 8, "Kitchen gardens"),
    ("PBW09", "PBW", 9, "Eating enough during pregnancy and breastfeeding"),
    ("PBW10", "PBW", 10, "Preparing one nutritious meal every day"),
    ("PBW11", "PBW", 11, "Hygiene and sanitation"),
    ("PBW12", "PBW", 12, "Mobility, agency, access and gender sensitivity"),
]

ASSET_FIELDS = {
    "id",
    "module_code",
    "asset_key",
    "asset_type",
    "language",
    "file_uri",
    "sha256",
    "duration_sec",
    "size_bytes",
    "updated_at_utc",
}


def _admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        await seed_modules(s)
        await seed_languages(s)


async def _audit_rows(
    session_maker: async_sessionmaker[AsyncSession], *actions: str
) -> list[AuditLog]:
    async with session_maker() as s:
        stmt = select(AuditLog).order_by(AuditLog.occurred_at_utc)
        if actions:
            stmt = stmt.where(AuditLog.action.in_(actions))
        return list((await s.scalars(stmt)).all())


def _asset_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "asset_key": "welcome_audio",
        "asset_type": "audio",
        "language": "samburu",
        "file_uri": "https://cdn.example.org/mil01/welcome_samburu.mp3",
        "sha256": SHA_A,
        "duration_sec": 120,
        "size_bytes": 5_000_000,
    }
    body.update(overrides)
    return body


# ------------------------------------------------------------- list/detail ----


async def test_modules_list_seeded_registry_and_audience_filter(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    r = await client.get(f"{ADMIN_API}/modules", headers=_admin_headers())
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 24

    # Deterministic order (audience_track, module_order) + the approved
    # curriculum verbatim, codes, audiences, orders and titles.
    got = [
        (row["module_code"], row["audience_track"], row["module_order"], row["title"])
        for row in rows
    ]
    assert got == EXPECTED_REGISTRY

    # Row shape: registry facts + the asset rollup, all seeded as draft/locked.
    first = rows[0]
    assert set(first) == {
        "module_code",
        "audience_track",
        "title",
        "module_order",
        "status",
        "publishable",
        "updated_at_utc",
        "asset_count",
        "languages",
    }
    assert first["status"] == "draft"
    assert first["publishable"] is False
    assert first["asset_count"] == 0
    assert first["languages"] == []
    # Every seeded module starts locked, MIL06 included.
    assert all(row["publishable"] is False for row in rows)

    # Audience filter: 6 MIL modules in curriculum order.
    r = await client.get(
        f"{ADMIN_API}/modules", headers=_admin_headers(), params={"audience_track": "MIL"}
    )
    assert r.status_code == 200
    mil_rows = r.json()
    assert [row["module_code"] for row in mil_rows] == [
        f"MIL0{i}" for i in range(1, 7)
    ]
    assert [row["title"] for row in mil_rows] == [
        title for code, _, _, title in EXPECTED_REGISTRY if code.startswith("MIL")
    ]

    # Unknown audience track → honest 422 (closed set, never a silent default).
    r = await client.get(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        params={"audience_track": "SAMBURU"},
    )
    assert r.status_code == 422


async def test_module_detail_shape_and_404(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    r = await client.get(f"{ADMIN_API}/modules/MIL01", headers=_admin_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "module_code",
        "audience_track",
        "title",
        "module_order",
        "status",
        "publishable",
        "created_at_utc",
        "updated_at_utc",
        "assets",
    }
    assert body["title"] == "Our Vision for a Happy, Healthy Family"
    assert body["assets"] == []

    r = await client.get(f"{ADMIN_API}/modules/NOPE01", headers=_admin_headers())
    assert r.status_code == 404
    assert "NOPE01" in r.json()["detail"]


# ----------------------------------------------------------------- create ----


async def test_create_module_valid_and_audit(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "PBW13",
            "audience_track": "PBW",
            "title": "Registry test module (placeholder)",
            "module_order": 13,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["module_code"] == "PBW13"
    assert body["status"] == "draft"
    assert body["publishable"] is False
    assert body["assets"] == []

    # publishable=True is allowed at create time for non-gated modules.
    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "MIL90",
            "audience_track": "MIL",
            "title": "Registry test module two (placeholder)",
            "module_order": 90,
            "publishable": True,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["publishable"] is True

    # Both appear in the list next to the seeded 24.
    listing = await client.get(f"{ADMIN_API}/modules", headers=_admin_headers())
    codes = {row["module_code"] for row in listing.json()}
    assert {"PBW13", "MIL90"} <= codes
    assert len(codes) == 26

    # Audit: one MODULE_CREATED row per create, target + registry facts.
    rows = await _audit_rows(session_maker, "MODULE_CREATED")
    assert len(rows) == 2
    assert rows[0].target == "PBW13"
    assert rows[0].actor_role == ROLE_ADMIN
    assert rows[0].detail == {"audience_track": "PBW", "module_order": 13}
    assert rows[1].target == "MIL90"

    # DB truth.
    async with session_maker() as s:
        module = await s.get(Module, "PBW13")
        assert module is not None
        assert module.status == "draft"
        assert module.publishable is False


async def test_create_module_rejections(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    # Duplicate code → honest 422 naming the clash.
    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "MIL01",
            "audience_track": "MIL",
            "title": "Registry test module three (placeholder)",
            "module_order": 99,
        },
    )
    assert r.status_code == 422
    assert "MIL01" in r.json()["detail"]
    assert "already exists" in r.json()["detail"]

    # Fresh code but a taken (audience, order) pair → 422 naming the owner.
    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "MIL99",
            "audience_track": "MIL",
            "title": "Registry test module four (placeholder)",
            "module_order": 1,
        },
    )
    assert r.status_code == 422
    assert "order" in r.json()["detail"]
    assert "MIL01" in r.json()["detail"]

    # Unknown audience track / malformed code → 422 (closed sets).
    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "XNW01",
            "audience_track": "TEENAGERS",
            "title": "Registry test module five (placeholder)",
            "module_order": 1,
        },
    )
    assert r.status_code == 422
    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "mil01",
            "audience_track": "MIL",
            "title": "Registry test module six (placeholder)",
            "module_order": 98,
        },
    )
    assert r.status_code == 422

    # Clinical gate applies at create too: MIL06 may never be publishable.
    r = await client.post(
        f"{ADMIN_API}/modules",
        headers=_admin_headers(),
        json={
            "module_code": "MIL06",
            "audience_track": "MIL",
            "title": "Recognising illness and seeking care for young children",
            "module_order": 6,
            "publishable": True,
        },
    )
    assert r.status_code == 422
    assert r.json()["detail"] == MIL06_GATE_MESSAGE

    # None of the rejected creates reached the DB or the audit trail.
    assert await _audit_rows(session_maker, "MODULE_CREATED") == []
    async with session_maker() as s:
        assert await s.get(Module, "MIL99") is None


# ------------------------------------------------------------------ patch ----


async def test_patch_module_and_mil06_hard_gate(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    # Status workflow move is audited with the changed field.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL01", headers=_admin_headers(), json={"status": "review"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "review"
    rows = await _audit_rows(session_maker, "MODULE_UPDATED")
    assert len(rows) == 1
    assert rows[0].target == "MIL01"
    assert rows[0].detail == {"fields": ["status"]}

    # Multi-field patch: one audit row listing both changed fields.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL01",
        headers=_admin_headers(),
        json={"title": "Patched title (test)", "module_order": 60},
    )
    assert r.status_code == 200
    assert r.json()["title"] == "Patched title (test)"
    assert r.json()["module_order"] == 60
    rows = await _audit_rows(session_maker, "MODULE_UPDATED")
    assert len(rows) == 2
    assert rows[1].detail == {"fields": ["module_order", "title"]}

    # HARD GATE: MIL06 can never become publishable via PATCH.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL06", headers=_admin_headers(), json={"publishable": True}
    )
    assert r.status_code == 422
    assert r.json()["detail"] == MIL06_GATE_MESSAGE
    r = await client.get(f"{ADMIN_API}/modules/MIL06", headers=_admin_headers())
    assert r.json()["publishable"] is False

    # HARD GATE (status path): 'published' is refused on PATCH too, not
    # just on the publish endpoint. A direct status patch is the same
    # clinical breach (found verifying the gate against prod).
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL06",
        headers=_admin_headers(),
        json={"status": "published"},
    )
    assert r.status_code == 422
    assert r.json()["detail"] == MIL06_GATE_MESSAGE
    r = await client.get(f"{ADMIN_API}/modules/MIL06", headers=_admin_headers())
    assert r.json()["status"] == "draft"

    # MIL06's other fields are not gated: status moves, publishable=False is
    # an audited no-op-free 200 (nothing changed, so no audit row).
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL06",
        headers=_admin_headers(),
        json={"publishable": False},
    )
    assert r.status_code == 200
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL06", headers=_admin_headers(), json={"status": "review"}
    )
    assert r.status_code == 200
    assert r.json()["status"] == "review"

    # Validation: unknown status, empty body, order clash, unknown module.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL01", headers=_admin_headers(), json={"status": "live"}
    )
    assert r.status_code == 422
    r = await client.patch(f"{ADMIN_API}/modules/MIL01", headers=_admin_headers(), json={})
    assert r.status_code == 422
    assert "editable" in r.json()["detail"].lower()
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL01", headers=_admin_headers(), json={"module_order": 2}
    )
    assert r.status_code == 422
    assert "MIL02" in r.json()["detail"]
    r = await client.patch(
        f"{ADMIN_API}/modules/NOPE01", headers=_admin_headers(), json={"title": "Nope"}
    )
    assert r.status_code == 404

    # Audit truth: only the three real changes (MIL01 x2, MIL06 status) wrote rows.
    rows = await _audit_rows(session_maker, "MODULE_UPDATED")
    assert len(rows) == 3
    assert [row.target for row in rows] == ["MIL01", "MIL01", "MIL06"]


# ----------------------------------------------------------------- assets ----


async def test_asset_upsert_validation_delete_and_audit(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    # Unknown module → 404 before anything is written.
    r = await client.post(
        f"{ADMIN_API}/modules/NOPE01/assets", headers=_admin_headers(), json=_asset_body()
    )
    assert r.status_code == 404

    # First upload creates the (module, key, language) asset → 201.
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets", headers=_admin_headers(), json=_asset_body()
    )
    assert r.status_code == 201, r.text
    asset = r.json()
    assert set(asset) == ASSET_FIELDS
    assert asset["module_code"] == "MIL01"
    assert asset["sha256"] == SHA_A

    # Same key + language → 200, SAME row id, facts replaced in place.
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json=_asset_body(
            file_uri="https://cdn.example.org/mil01/welcome_samburu_v2.mp3",
            sha256=SHA_B,
        ),
    )
    assert r.status_code == 200, r.text
    updated = r.json()
    assert updated["id"] == asset["id"]
    assert updated["sha256"] == SHA_B
    assert updated["file_uri"].endswith("welcome_samburu_v2.mp3")

    # Same key, other language → a new row (language is part of the key).
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json=_asset_body(language="sw"),
    )
    assert r.status_code == 201, r.text
    sw_asset = r.json()
    assert sw_asset["id"] != asset["id"]

    # sha256 must be a 64-char lowercase hex digest, no exceptions.
    for bad_sha in ("abcd", "z" * 64, "A" * 64, SHA_A[:63]):
        r = await client.post(
            f"{ADMIN_API}/modules/MIL01/assets",
            headers=_admin_headers(),
            json=_asset_body(sha256=bad_sha),
        )
        assert r.status_code == 422, f"{bad_sha!r} should be rejected: {r.text}"

    # Closed sets: asset_type and language are validated too.
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json=_asset_body(asset_type="pdf"),
    )
    assert r.status_code == 422
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json=_asset_body(language="english"),
    )
    assert r.status_code == 422

    # List rollup: two assets on MIL01 across both languages.
    r = await client.get(f"{ADMIN_API}/modules", headers=_admin_headers())
    mil01 = next(row for row in r.json() if row["module_code"] == "MIL01")
    assert mil01["asset_count"] == 2
    assert mil01["languages"] == ["samburu", "sw"]

    # Detail lists the assets sorted by (asset_key, language).
    r = await client.get(f"{ADMIN_API}/modules/MIL01", headers=_admin_headers())
    assert [a["language"] for a in r.json()["assets"]] == ["samburu", "sw"]

    # Audit: one ASSET_UPSERTED row per upsert with created true/false.
    rows = await _audit_rows(session_maker, "ASSET_UPSERTED")
    assert len(rows) == 3
    assert all(row.target == "MIL01" for row in rows)
    assert rows[0].detail == {
        "asset_key": "welcome_audio",
        "language": "samburu",
        "created": True,
    }
    assert rows[1].detail["created"] is False
    assert rows[2].detail == {
        "asset_key": "welcome_audio",
        "language": "sw",
        "created": True,
    }

    # Delete: an asset under the wrong module is a 404, the right one works.
    r = await client.delete(
        f"{ADMIN_API}/modules/MIL02/assets/{sw_asset['id']}", headers=_admin_headers()
    )
    assert r.status_code == 404
    r = await client.delete(
        f"{ADMIN_API}/modules/MIL01/assets/{sw_asset['id']}", headers=_admin_headers()
    )
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "stale_published_package": None}

    # Gone from the module, the rollup, and re-deleting is a 404.
    r = await client.get(f"{ADMIN_API}/modules/MIL01", headers=_admin_headers())
    assert [a["id"] for a in r.json()["assets"]] == [asset["id"]]
    r = await client.get(f"{ADMIN_API}/modules", headers=_admin_headers())
    mil01 = next(row for row in r.json() if row["module_code"] == "MIL01")
    assert mil01["asset_count"] == 1
    assert mil01["languages"] == ["samburu"]
    r = await client.delete(
        f"{ADMIN_API}/modules/MIL01/assets/{sw_asset['id']}", headers=_admin_headers()
    )
    assert r.status_code == 404

    # Audit: one ASSET_DELETED row naming what was removed.
    rows = await _audit_rows(session_maker, "ASSET_DELETED")
    assert len(rows) == 1
    assert rows[0].target == "MIL01"
    assert rows[0].detail == {
        "asset_key": "welcome_audio",
        "language": "sw",
        "stale_published_package": None,
    }


# ---------------------------------------------------------------- publish ----


async def test_publish_happy_path_creates_content_package(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    # Walk the module through the workflow: review + publishable + asset.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL01",
        headers=_admin_headers(),
        json={"status": "review", "publishable": True},
    )
    assert r.status_code == 200
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets", headers=_admin_headers(), json=_asset_body()
    )
    assert r.status_code == 201

    r = await client.post(f"{ADMIN_API}/modules/MIL01/publish", headers=_admin_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "module_code",
        "audience_track",
        "package_version",
        "manifest_sha256",
        "approval_status",
        "asset_count",
    }
    assert body["module_code"] == "MIL01"
    assert body["audience_track"] == "MIL"
    assert body["package_version"].startswith("MIL-MIL01-v")
    assert re.fullmatch(r"[0-9a-f]{64}", body["manifest_sha256"])
    assert body["approval_status"] == "published"
    assert body["asset_count"] == 1

    # DB truth: the content_packages row the APK-facing /packages/latest reads.
    async with session_maker() as s:
        package = await s.get(ContentPackage, body["package_version"])
        assert package is not None
        assert package.audience_track == "MIL"
        assert package.manifest_sha256 == body["manifest_sha256"]
        assert package.approval_status == "published"
        assert package.publishable is True
        # No fabricated bundle URLs, the packaging pipeline fills this.
        assert package.bundle_url is None
        module = await s.get(Module, "MIL01")
        assert module is not None
        assert module.status == "published"

    # The module shows published in the API.
    r = await client.get(f"{ADMIN_API}/modules/MIL01", headers=_admin_headers())
    assert r.json()["status"] == "published"

    # Audit: MODULE_PUBLISHED with the package version in detail.
    rows = await _audit_rows(session_maker, "MODULE_PUBLISHED")
    assert len(rows) == 1
    assert rows[0].target == "MIL01"
    assert rows[0].detail["package_version"] == body["package_version"]
    assert rows[0].detail["manifest_sha256"] == body["manifest_sha256"]
    assert rows[0].detail["assets"] == 1

    # Re-review + republish mints a fresh package version row (upsert-safe).
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL01", headers=_admin_headers(), json={"status": "review"}
    )
    assert r.status_code == 200
    r = await client.post(f"{ADMIN_API}/modules/MIL01/publish", headers=_admin_headers())
    assert r.status_code == 200
    republished = r.json()
    assert republished["package_version"].startswith("MIL-MIL01-v")
    async with session_maker() as s:
        versions = [
            p.package_version
            for p in (
                await s.scalars(
                    select(ContentPackage).where(
                        ContentPackage.audience_track == "MIL"
                    )
                )
            ).all()
        ]
        assert body["package_version"] in versions
        assert republished["package_version"] in versions
    rows = await _audit_rows(session_maker, "MODULE_PUBLISHED")
    assert len(rows) == 2


async def test_publish_preconditions_and_mil06_gate(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    r = await client.post(f"{ADMIN_API}/modules/NOPE01/publish", headers=_admin_headers())
    assert r.status_code == 404

    # Draft module (even publishable, with assets) → must be in review first.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL02", headers=_admin_headers(), json={"publishable": True}
    )
    assert r.status_code == 200
    r = await client.post(
        f"{ADMIN_API}/modules/MIL02/assets", headers=_admin_headers(), json=_asset_body()
    )
    assert r.status_code == 201
    r = await client.post(f"{ADMIN_API}/modules/MIL02/publish", headers=_admin_headers())
    assert r.status_code == 422
    assert "review" in r.json()["detail"]
    assert "draft" in r.json()["detail"]

    # In review with assets but not publishable → 422.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL04", headers=_admin_headers(), json={"status": "review"}
    )
    assert r.status_code == 200
    r = await client.post(
        f"{ADMIN_API}/modules/MIL04/assets", headers=_admin_headers(), json=_asset_body()
    )
    assert r.status_code == 201
    r = await client.post(f"{ADMIN_API}/modules/MIL04/publish", headers=_admin_headers())
    assert r.status_code == 422
    assert "not publishable" in r.json()["detail"]

    # In review + publishable but no assets → 422.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL03",
        headers=_admin_headers(),
        json={"status": "review", "publishable": True},
    )
    assert r.status_code == 200
    r = await client.post(f"{ADMIN_API}/modules/MIL03/publish", headers=_admin_headers())
    assert r.status_code == 422
    assert "no assets" in r.json()["detail"].lower()

    # MIL06: even fully reviewable with assets, the clinical gate holds.
    r = await client.patch(
        f"{ADMIN_API}/modules/MIL06", headers=_admin_headers(), json={"status": "review"}
    )
    assert r.status_code == 200
    r = await client.post(
        f"{ADMIN_API}/modules/MIL06/assets", headers=_admin_headers(), json=_asset_body()
    )
    assert r.status_code == 201
    r = await client.post(f"{ADMIN_API}/modules/MIL06/publish", headers=_admin_headers())
    assert r.status_code == 422
    assert r.json()["detail"] == MIL06_GATE_MESSAGE
    r = await client.get(f"{ADMIN_API}/modules/MIL06", headers=_admin_headers())
    assert r.json()["publishable"] is False

    # Honesty check: nothing was published, nothing audited as published.
    async with session_maker() as s:
        assert (await s.scalars(select(ContentPackage))).all() == []
    assert await _audit_rows(session_maker, "MODULE_PUBLISHED") == []


# -------------------------------------------------------------- languages ----


async def test_languages_endpoint_counts(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)

    # No assets yet → the catalogue still lists the seeded languages,
    # each with an honest zero count.
    r = await client.get(f"{ADMIN_API}/languages", headers=_admin_headers())
    assert r.status_code == 200
    by_code = {row["language"]: row for row in r.json()}
    assert by_code["samburu"]["asset_count"] == 0
    assert by_code["sw"]["asset_count"] == 0
    assert by_code["samburu"]["label"] == "Samburu"
    assert by_code["samburu"]["status"] == "active"

    # Two samburu assets + one sw asset across modules.
    assert (
        await client.post(
            f"{ADMIN_API}/modules/MIL01/assets",
            headers=_admin_headers(),
            json=_asset_body(),
        )
    ).status_code == 201
    assert (
        await client.post(
            f"{ADMIN_API}/modules/MIL02/assets",
            headers=_admin_headers(),
            json=_asset_body(asset_key="jingle_close"),
        )
    ).status_code == 201
    assert (
        await client.post(
            f"{ADMIN_API}/modules/MIL03/assets",
            headers=_admin_headers(),
            json=_asset_body(asset_key="story_video_p1", language="sw"),
        )
    ).status_code == 201

    r = await client.get(f"{ADMIN_API}/languages", headers=_admin_headers())
    assert r.status_code == 200
    by_code = {row["language"]: row for row in r.json()}
    assert by_code["samburu"]["asset_count"] == 2
    assert by_code["sw"]["asset_count"] == 1

    # ME_READONLY reads the language inventory too.
    r = await client.get(f"{ADMIN_API}/languages", headers=_me_headers())
    assert r.status_code == 200
    assert {row["language"] for row in r.json()} >= {"samburu", "sw"}


# ------------------------------------------------------------------ RBAC ----


async def test_content_registry_rbac(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    me = _me_headers()
    admin = _admin_headers()

    # ME_READONLY keeps full READ access to the registry.
    assert (await client.get(f"{ADMIN_API}/modules", headers=me)).status_code == 200
    assert (await client.get(f"{ADMIN_API}/modules/MIL01", headers=me)).status_code == 200
    assert (await client.get(f"{ADMIN_API}/languages", headers=me)).status_code == 200

    # ...but every write path is ADMIN only (403: role known, insufficient).
    assert (
        await client.post(
            f"{ADMIN_API}/modules",
            headers=me,
            json={
                "module_code": "PBW13",
                "audience_track": "PBW",
                "title": "Read-only attempt (placeholder)",
                "module_order": 13,
            },
        )
    ).status_code == 403
    assert (
        await client.patch(
            f"{ADMIN_API}/modules/MIL01", headers=me, json={"status": "review"}
        )
    ).status_code == 403
    assert (
        await client.post(
            f"{ADMIN_API}/modules/MIL01/assets", headers=me, json=_asset_body()
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"{ADMIN_API}/modules/MIL01/assets/00000000-0000-0000-0000-000000000000",
            headers=me,
        )
    ).status_code == 403
    assert (
        await client.post(f"{ADMIN_API}/modules/MIL01/publish", headers=me)
    ).status_code == 403

    # No writes happened and nothing was audited.
    r = await client.get(f"{ADMIN_API}/modules", headers=admin)
    assert len(r.json()) == 24
    assert await _audit_rows(session_maker) == []


async def test_content_registry_requires_admin_auth(client: AsyncClient) -> None:
    # No token → 401 across every registry endpoint.
    assert (await client.get(f"{ADMIN_API}/modules")).status_code == 401
    assert (await client.get(f"{ADMIN_API}/modules/MIL01")).status_code == 401
    assert (await client.get(f"{ADMIN_API}/languages")).status_code == 401
    assert (
        await client.post(
            f"{ADMIN_API}/modules",
            json={
                "module_code": "PBW13",
                "audience_track": "PBW",
                "title": "Unauthenticated attempt (placeholder)",
                "module_order": 13,
            },
        )
    ).status_code == 401
    assert (
        await client.patch(f"{ADMIN_API}/modules/MIL01", json={"status": "review"})
    ).status_code == 401
    assert (
        await client.post(f"{ADMIN_API}/modules/MIL01/assets", json=_asset_body())
    ).status_code == 401
    assert (
        await client.post(f"{ADMIN_API}/modules/MIL01/publish")
    ).status_code == 401
    assert (
        await client.delete(
            f"{ADMIN_API}/modules/MIL01/assets/00000000-0000-0000-0000-000000000000"
        )
    ).status_code == 401

    # Garbage tokens and device tokens are not admin tokens either.
    assert (
        await client.get(
            f"{ADMIN_API}/modules", headers={"authorization": "Bearer garbage"}
        )
    ).status_code == 401
    device_token = create_device_token(TEST_DEVICE)
    assert (
        await client.get(
            f"{ADMIN_API}/modules",
            headers={"authorization": f"Bearer {device_token}"},
        )
    ).status_code == 401
