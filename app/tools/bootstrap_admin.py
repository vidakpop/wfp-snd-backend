"""One-time bootstrap: create the first ADMIN user from .env credentials.

Usage:  python -m app.tools.bootstrap_admin
Idempotent: exits 0 if the admin already exists.
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.security import ROLE_ADMIN, hash_password
from app.models import AdminUser


async def main() -> int:
    settings = get_settings()
    email = settings.initial_admin_email.strip().lower()
    if not settings.initial_admin_password:
        print("INITIAL_ADMIN_PASSWORD is empty - set it in .env first.")
        return 1
    async with get_sessionmaker()() as session:
        existing = await session.scalar(select(AdminUser).where(AdminUser.email == email))
        if existing:
            print(f"Admin {email} already exists - nothing to do.")
            return 0
        session.add(
            AdminUser(
                email=email,
                password_hash=hash_password(settings.initial_admin_password),
                role=ROLE_ADMIN,
            )
        )
        await session.commit()
        print(f"Created bootstrap admin: {email}")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
