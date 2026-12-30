"""Canonical content registry facts — approved seed rows + the MIL06 gate.

The module seed below IS the approved master curriculum spec (audience,
code, order, title) — copied verbatim, never authored or edited here.
Migration 0007 inserts these rows so every environment (Neon, CI, local)
gets the same registry; tests apply them through ``seed_modules`` because
the test harness builds its schema from the ORM metadata, not migrations.

Content governance (non-negotiable):
- Titles are frozen strings from the approved spec. Engineering never
  invents, rewords or reorders curriculum content.
- MIL06 ("Recognising illness and seeking care for young children") is
  clinically sensitive: it stays ``publishable=False`` until programme
  sign-off. The gate is enforced in the API layer for every write path
  (create, patch, publish) — data alone is not protection.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Module

# Clinical gate: MIL06 may not become publishable, nor be published,
# until programme sign-off lifts the gate deliberately in code.
MIL06_MODULE_CODE = "MIL06"
MIL06_GATE_MESSAGE = "MIL06 stays locked until programme sign-off"

# One row per curriculum module: module_code, audience_track, module_order, title.
# Order matches the approved spec; all rows seed as draft / not publishable.
MODULE_SEED_ROWS: list[dict[str, object]] = [
    {"module_code": "MIL01", "audience_track": "MIL", "module_order": 1,
     "title": "Our Vision for a Happy, Healthy Family"},
    {"module_code": "MIL02", "audience_track": "MIL", "module_order": 2,
     "title": "Nutrition support for a healthy mother and a growing baby"},
    {"module_code": "MIL03", "audience_track": "MIL", "module_order": 3,
     "title": "Sharing the work, supporting the mother"},
    {"module_code": "MIL04", "audience_track": "MIL", "module_order": 4,
     "title": "Care that protects mother and baby"},
    {"module_code": "MIL05", "audience_track": "MIL", "module_order": 5,
     "title": "Caring for young children"},
    {"module_code": "MIL06", "audience_track": "MIL", "module_order": 6,
     "title": "Recognising illness and seeking care for young children"},
    {"module_code": "HUSB01", "audience_track": "HUSBAND", "module_order": 1,
     "title": "Family vision and using mobile money for family nutrition"},
    {"module_code": "HUSB02", "audience_track": "HUSBAND", "module_order": 2,
     "title": "Strong mother, healthy baby"},
    {"module_code": "HUSB03", "audience_track": "HUSBAND", "module_order": 3,
     "title": "How fathers support good family nutrition every day"},
    {"module_code": "HUSB04", "audience_track": "HUSBAND", "module_order": 4,
     "title": "Planning for a safe pregnancy and healthy child"},
    {"module_code": "HUSB05", "audience_track": "HUSBAND", "module_order": 5,
     "title": "Healthy borrowing for the family"},
    {"module_code": "HUSB06", "audience_track": "HUSBAND", "module_order": 6,
     "title": "How do we protect the women who give life?"},
    {"module_code": "PBW01", "audience_track": "PBW", "module_order": 1,
     "title": "Family vision and tablet care"},
    {"module_code": "PBW02", "audience_track": "PBW", "module_order": 2,
     "title": "Getting ready for M-PESA registration"},
    {"module_code": "PBW03", "audience_track": "PBW", "module_order": 3,
     "title": "Your phone is your bank"},
    {"module_code": "PBW04", "audience_track": "PBW", "module_order": 4,
     "title": "What can 300 KES buy?"},
    {"module_code": "PBW05", "audience_track": "PBW", "module_order": 5,
     "title": "Buying nutritious foods at the market"},
    {"module_code": "PBW06", "audience_track": "PBW", "module_order": 6,
     "title": "Savings for goals"},
    {"module_code": "PBW07", "audience_track": "PBW", "module_order": 7,
     "title": "Planning ahead for health and emergencies"},
    {"module_code": "PBW08", "audience_track": "PBW", "module_order": 8,
     "title": "Kitchen gardens"},
    {"module_code": "PBW09", "audience_track": "PBW", "module_order": 9,
     "title": "Eating enough during pregnancy and breastfeeding"},
    {"module_code": "PBW10", "audience_track": "PBW", "module_order": 10,
     "title": "Preparing one nutritious meal every day"},
    {"module_code": "PBW11", "audience_track": "PBW", "module_order": 11,
     "title": "Hygiene and sanitation"},
    {"module_code": "PBW12", "audience_track": "PBW", "module_order": 12,
     "title": "Mobility, agency, access and gender sensitivity"},
]


# Approved game mapping (developer brief v1.2): module → (game, order).
# Same rows as migration 0008 — the admin authors decks on top of this
# structure; PBW household modules author their own activities later.
GAME_SEED_ROWS: list[dict[str, object]] = [
    {"module_code": "MIL01", "game_code": "G01", "order_in_module": 1},
    {"module_code": "MIL01", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL02", "game_code": "G03", "order_in_module": 1},
    {"module_code": "MIL02", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL03", "game_code": "G04", "order_in_module": 1},
    {"module_code": "MIL03", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL04", "game_code": "G02", "order_in_module": 1},
    {"module_code": "MIL04", "game_code": "G04", "order_in_module": 2},
    {"module_code": "MIL05", "game_code": "G04", "order_in_module": 1},
    {"module_code": "MIL05", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL06", "game_code": "G02", "order_in_module": 1},
    {"module_code": "HUSB01", "game_code": "G01", "order_in_module": 1},
    {"module_code": "HUSB01", "game_code": "G05", "order_in_module": 2},
    {"module_code": "HUSB02", "game_code": "G03", "order_in_module": 1},
    {"module_code": "HUSB03", "game_code": "G04", "order_in_module": 1},
    {"module_code": "HUSB04", "game_code": "G02", "order_in_module": 1},
    {"module_code": "HUSB05", "game_code": "G04", "order_in_module": 1},
    {"module_code": "HUSB06", "game_code": "G02", "order_in_module": 1},
]

EMPTY_DECK = {"instruction_audio_asset_key": None, "categories": [], "cards": []}


async def seed_modules(session: AsyncSession) -> None:
    """Insert any seed rows missing by module_code (idempotent).

    Test/dev helper: the migration owns production seeding; this mirrors it
    for environments whose schema is created straight from ORM metadata.
    """
    existing = set(
        await session.scalars(
            select(Module.module_code).where(
                Module.module_code.in_(
                    [str(row["module_code"]) for row in MODULE_SEED_ROWS]
                )
            )
        )
    )
    session.add_all(
        Module(
            module_code=str(row["module_code"]),
            audience_track=str(row["audience_track"]),
            module_order=int(row["module_order"]),  # type: ignore[arg-type]
            title=str(row["title"]),
            status="draft",
            publishable=False,
        )
        for row in MODULE_SEED_ROWS
        if str(row["module_code"]) not in existing
    )
    await session.commit()


async def seed_module_games(session: AsyncSession) -> None:
    """Insert the approved game-mapping rows missing by (module, game)
    (idempotent). Test/dev twin of migration 0008's seed — decks start
    EMPTY; the admin authors cards per module."""
    from app.models import ModuleGame

    existing = {
        (module_code, game_code)
        for module_code, game_code in (
            await session.execute(
                select(ModuleGame.module_code, ModuleGame.game_code)
            )
        ).all()
    }
    session.add_all(
        ModuleGame(
            module_code=str(row["module_code"]),
            game_code=str(row["game_code"]),
            deck=dict(EMPTY_DECK),
            order_in_module=int(row["order_in_module"]),  # type: ignore[arg-type]
            active=True,
        )
        for row in GAME_SEED_ROWS
        if (str(row["module_code"]), str(row["game_code"])) not in existing
    )
    await session.commit()


# -------------------------------------------------------------- languages ----

# Test/dev twin of migration 0009's seed — production seeds via Alembic.
LANGUAGE_SEED_ROWS: list[dict[str, str]] = [
    {
        "code": "samburu",
        "label": "Samburu",
        "status": "active",
        "notes": "Primary field narration language for all three audiences.",
    },
    {
        "code": "sw",
        "label": "Swahili",
        "status": "active",
        "notes": "Approved secondary language for facilitator reference.",
    },
]


async def seed_languages(session: AsyncSession) -> None:
    """Insert the approved language rows missing by code (idempotent).

    Mirrors migration 0009 for environments whose schema is created
    straight from ORM metadata (tests, local dev create_all).
    """
    from app.models import Language

    existing = set(
        await session.scalars(
            select(Language.code).where(
                Language.code.in_(row["code"] for row in LANGUAGE_SEED_ROWS)
            )
        )
    )
    session.add_all(
        Language(
            code=row["code"],
            label=row["label"],
            status=row["status"],
            notes=row["notes"],
        )
        for row in LANGUAGE_SEED_ROWS
        if row["code"] not in existing
    )
    await session.commit()
