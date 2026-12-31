"""Module games: admin-controlled module→game mapping + deck authoring.

Isolated per-test database (conftest). The approved game mapping
(GAME_SEED_ROWS, the exact rows migration 0008 inserts everywhere)
seeds per test so list/order behaviour runs against the real structure;
deck authoring is exercised end-to-end (add cards, patch deck, active
toggle, unmap), plus RBAC, 404/409/422 rejections and audit rows.
"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_admin_token,
)
from app.models import AuditLog, ModuleGame
from app.services.content_registry import (
    GAME_SEED_ROWS,
    seed_module_games,
    seed_modules,
)

ADMIN_API = "/api/v1/admin"


def _admin_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"}


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        await seed_modules(s)
        await seed_module_games(s)


def _deck_body(**overrides: object) -> dict[str, object]:
    """A contract-shaped deck: G03 classification cards with buckets,
    spoken prompts and reveal stacks, plus one G02-style choice list to
    exercise every card field the packager maps."""
    deck: dict[str, object] = {
        "instruction_audio_asset_key": "g03_prompt",
        "mode": "classify_one_by_one",
        "skip_allowed": True,
        "categories": ["go", "grow", "glow"],
        "cards": [
            {
                "key": "card_ugali",
                "order": 0,
                "label": "Ugali / maize",
                "image_asset_key": "img_ugali",
                "question_audio_asset_key": "audio_ugali_question",
                "prompt_text_en": "Where does ugali go?",
                "answer_items_en": ["Go foods give energy"],
                "classify_target": "GO",
                "explanation_audio_asset_key": "audio_ugali_explain",
                "note": "Approved illustration",
            },
            {
                "key": "card_eggs",
                "label": "Eggs",
                "classify_target": "GROW",
                "choices": [
                    {
                        "option_id": "opt_market",
                        "image_asset_key": "img_market",
                        "is_valid": True,
                        "outcome_asset_key": "img_outcome_market",
                        "outcome_audio_asset_key": "audio_outcome_market",
                    }
                ],
            },
        ],
    }
    deck.update(overrides)
    return deck


async def test_games_list_seeded_mapping(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.get(f"{ADMIN_API}/modules/MIL02/games", headers=_admin_headers())
    assert res.status_code == 200
    body = res.json()
    codes = [g["game_code"] for g in body]
    assert codes == ["G03", "G05"]  # order_in_module then game_code
    assert body[0]["game_label"] == "Food Classification / Healthy Plate"
    assert body[0]["deck"]["cards"] == []  # seeded decks are empty
    assert body[0]["active"] is True

    # MIL01 carries the Family Promise across all six rule
    res = await client.get(f"{ADMIN_API}/modules/MIL01/games", headers=_me_headers())
    assert res.status_code == 200
    assert [g["game_code"] for g in res.json()] == ["G01", "G05"]


async def test_game_add_valid_and_audit(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/games",
        headers=_admin_headers(),
        json={
            "game_code": "G03",
            "deck": _deck_body(),
            "order_in_module": 3,
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["module_code"] == "MIL01"
    assert body["game_code"] == "G03"
    assert len(body["deck"]["cards"]) == 2
    assert body["deck"]["cards"][0]["key"] == "card_ugali"
    assert body["deck"]["cards"][0]["classify_target"] == "GO"
    assert body["deck"]["cards"][0]["question_audio_asset_key"] == "audio_ugali_question"
    assert body["deck"]["cards"][1]["choices"][0]["option_id"] == "opt_market"
    assert body["deck"]["categories"] == ["go", "grow", "glow"]
    assert body["deck"]["mode"] == "classify_one_by_one"

    async with session_maker() as s:
        rows = list(
            (await s.scalars(select(AuditLog).where(AuditLog.action == "GAME_ADDED"))).all()
        )
        assert len(rows) == 1
        assert rows[0].target == "MIL01/G03"
        assert rows[0].detail == {"cards": 2, "order_in_module": 3, "active": True}


async def test_game_add_rejections(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # Unknown module → 404
    res = await client.post(
        f"{ADMIN_API}/modules/NOPE01/games",
        headers=_admin_headers(),
        json={"game_code": "G01", "deck": _deck_body()},
    )
    assert res.status_code == 404
    # Duplicate mapping → 409
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/games",
        headers=_admin_headers(),
        json={"game_code": "G01", "deck": _deck_body()},
    )
    assert res.status_code == 409
    assert "already maps G01" in res.json()["detail"]
    # Invalid game code → 422
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/games",
        headers=_admin_headers(),
        json={"game_code": "G09", "deck": _deck_body()},
    )
    assert res.status_code == 422
    # Bad card key → 422
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/games",
        headers=_admin_headers(),
        json={
            "game_code": "G02",
            "deck": _deck_body(cards=[{"key": "Bad Key!"}]),
        },
    )
    assert res.status_code == 422
    # Unknown field → 422 (extra=forbid)
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/games",
        headers=_admin_headers(),
        json={"game_code": "G02", "deck": _deck_body(), "surprise": 1},
    )
    assert res.status_code == 422


async def test_g05_deck_gate_enforced(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """G05 Family Promise invariants are registry-enforced on add and
    patch: skip must be allowed and logging aggregate-only (spec 5.2).
    """
    await _seed(session_maker)
    games = (
        await client.get(f"{ADMIN_API}/modules/MIL01/games", headers=_admin_headers())
    ).json()
    g05_id = next(g["id"] for g in games if g["game_code"] == "G05")

    # Patch with an off-invariant deck -> 422 with the plain reason.
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/games/{g05_id}",
        headers=_admin_headers(),
        json={"deck": _deck_body(skip_allowed=False)},
    )
    assert res.status_code == 422
    assert "aggregate counts only" in res.json()["detail"]

    # A deck that honours the invariants saves.
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/games/{g05_id}",
        headers=_admin_headers(),
        json={"deck": _deck_body(skip_allowed=True, aggregate_only=True)},
    )
    assert res.status_code == 200
    assert res.json()["deck"]["skip_allowed"] is True
    assert res.json()["deck"]["aggregate_only"] is True

    # Adding a G05 mapping with a violating deck -> 422 before insert.
    res = await client.post(
        f"{ADMIN_API}/modules/MIL04/games",
        headers=_admin_headers(),
        json={"game_code": "G05", "deck": _deck_body()},
    )
    assert res.status_code == 422


async def test_game_patch_deck_order_active(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    games = (
        await client.get(f"{ADMIN_API}/modules/MIL02/games", headers=_admin_headers())
    ).json()
    game_id = games[0]["id"]

    res = await client.patch(
        f"{ADMIN_API}/modules/MIL02/games/{game_id}",
        headers=_admin_headers(),
        json={"deck": _deck_body(), "active": False},
    )
    assert res.status_code == 200
    body = res.json()
    assert len(body["deck"]["cards"]) == 2
    assert body["active"] is False

    # Empty patch → 422
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL02/games/{game_id}",
        headers=_admin_headers(),
        json={},
    )
    assert res.status_code == 422

    # Unknown game id → 404
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL02/games/does-not-exist",
        headers=_admin_headers(),
        json={"active": True},
    )
    assert res.status_code == 404

    async with session_maker() as s:
        rows = list(
            (await s.scalars(select(AuditLog).where(AuditLog.action == "GAME_UPDATED"))).all()
        )
        assert len(rows) == 1
        assert rows[0].target == "MIL02/G03"


async def test_game_delete_unmaps(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    games = (
        await client.get(f"{ADMIN_API}/modules/HUSB06/games", headers=_admin_headers())
    ).json()
    game_id = games[0]["id"]
    res = await client.delete(
        f"{ADMIN_API}/modules/HUSB06/games/{game_id}", headers=_admin_headers()
    )
    assert res.status_code == 200
    assert res.json()["code"] == "HUSB06/G02"

    remaining = (
        await client.get(f"{ADMIN_API}/modules/HUSB06/games", headers=_admin_headers())
    ).json()
    assert remaining == []

    async with session_maker() as s:
        rows = list(
            (await s.scalars(select(AuditLog).where(AuditLog.action == "GAME_REMOVED"))).all()
        )
        assert len(rows) == 1


async def test_games_rbac(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # M&E read-only: list OK, writes 403
    res = await client.get(f"{ADMIN_API}/modules/MIL01/games", headers=_me_headers())
    assert res.status_code == 200
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/games",
        headers=_me_headers(),
        json={"game_code": "G02", "deck": _deck_body()},
    )
    assert res.status_code == 403
    games = (
        await client.get(f"{ADMIN_API}/modules/MIL01/games", headers=_admin_headers())
    ).json()
    res = await client.delete(
        f"{ADMIN_API}/modules/MIL01/games/{games[0]['id']}", headers=_me_headers()
    )
    assert res.status_code == 403


async def test_seed_mapping_is_the_approved_brief(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """Governance: the seeded mapping matches the approved developer brief
    v1.2 exactly, one assertion per module, so a drifting edit to
    GAME_SEED_ROWS fails here loudly."""
    await _seed(session_maker)
    expected = {
        "MIL01": {"G01", "G05"},
        "MIL02": {"G03", "G05"},
        "MIL03": {"G04", "G05"},
        "MIL04": {"G02", "G04"},
        "MIL05": {"G04", "G05"},
        "MIL06": {"G02"},
        "HUSB01": {"G01", "G05"},
        "HUSB02": {"G03"},
        "HUSB03": {"G04"},
        "HUSB04": {"G02"},
        "HUSB05": {"G04"},
        "HUSB06": {"G02"},
    }
    for module_code, games in expected.items():
        res = await client.get(
            f"{ADMIN_API}/modules/{module_code}/games", headers=_admin_headers()
        )
        assert res.status_code == 200
        assert {g["game_code"] for g in res.json()} == games, module_code
    async with session_maker() as s:
        count = len(list((await s.scalars(select(ModuleGame))).all()))
        assert count == len(GAME_SEED_ROWS)
