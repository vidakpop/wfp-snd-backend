"""Seed a development tablet device and print its per-device JWT.

Usage:
    python -m app.tools.seed_dev [--device-id TAB-SMB-C-001] \\
        [--profile FACILITATOR] [--group GRP-SMBC-MIL-01]

Idempotent: updates the profile/group if the device already exists, and
always prints a fresh token (tokens are long-lived; revocation is checked
per request). For development and demos only - real provisioning is an
admin RBAC endpoint landing in Phase 1B.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.core.db import get_sessionmaker
from app.core.security import create_device_token
from app.models import TabletDevice


async def main() -> int:
    parser = argparse.ArgumentParser(description="Seed a dev tablet device")
    parser.add_argument("--device-id", default="TAB-SMB-C-001")
    parser.add_argument("--profile", choices=["FACILITATOR", "HOUSEHOLD"], default="FACILITATOR")
    parser.add_argument("--group", default=None)
    args = parser.parse_args()

    async with get_sessionmaker()() as session:
        device = await session.get(TabletDevice, args.device_id)
        if device is None:
            device = TabletDevice(tablet_device_id=args.device_id, device_profile=args.profile)
            session.add(device)
        device.device_profile = args.profile
        device.group_cohort_id = args.group
        device.revoked = False
        await session.commit()

    token = create_device_token(args.device_id)
    print(f"device: {args.device_id} ({args.profile})")
    print(f"token:  {token}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
