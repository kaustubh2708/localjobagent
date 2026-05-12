"""
modules/profiles.py — Multi-Profile Support.

Manages multiple .docx vault files. Users can switch active profile
via config.yaml, CLI, or web dashboard.
"""

import json
import logging
import os

from sqlalchemy import select

from db.models import Profile
from db.session import get_session
from modules.parser import parse_vault

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAULT_DIR = os.path.join(PROJECT_ROOT, "vault")


async def list_profiles() -> list[dict]:
    """
    List all profiles: both .docx files in vault/ and parsed records in DB.
    """
    profiles = []

    # Scan vault directory for .docx files
    if os.path.exists(VAULT_DIR):
        for filename in os.listdir(VAULT_DIR):
            if filename.endswith(".docx") and not filename.startswith("~"):
                filepath = os.path.join(VAULT_DIR, filename)
                profiles.append({
                    "filename": filename,
                    "path": filepath,
                    "parsed": False,
                    "is_active": False,
                    "parsed_at": None,
                })

    # Check which ones are parsed in DB
    async with get_session() as session:
        result = await session.execute(
            select(Profile).order_by(Profile.parsed_at.desc())
        )
        db_profiles = result.scalars().all()

    for db_p in db_profiles:
        for p in profiles:
            if p["filename"] == db_p.vault_filename:
                p["parsed"] = True
                p["is_active"] = db_p.is_active
                p["parsed_at"] = db_p.parsed_at.isoformat() if db_p.parsed_at else None
                p["profile_id"] = db_p.id
                break

    return profiles


async def switch_profile(vault_filename: str) -> dict:
    """
    Switch the active profile to the specified vault file.
    Parses it if not already parsed.
    """
    vault_path = os.path.join(VAULT_DIR, vault_filename)
    if not vault_filename.endswith(".docx"):
        vault_path += ".docx"
        vault_filename += ".docx"

    if not os.path.exists(vault_path):
        raise FileNotFoundError(f"Vault file not found: {vault_path}")

    # Deactivate all current profiles
    async with get_session() as session:
        result = await session.execute(select(Profile))
        for p in result.scalars().all():
            p.is_active = False

    # Parse (will use cache if unchanged)
    profile_data = await parse_vault(vault_path)

    # Activate this profile
    async with get_session() as session:
        result = await session.execute(
            select(Profile)
            .where(Profile.vault_filename == vault_filename)
            .order_by(Profile.parsed_at.desc())
            .limit(1)
        )
        profile = result.scalar_one_or_none()
        if profile:
            profile.is_active = True

    logger.info("Switched active profile to: %s", vault_filename)
    return profile_data


async def get_profile_by_name(name: str) -> dict | None:
    """Get a parsed profile by vault filename (without extension)."""
    async with get_session() as session:
        result = await session.execute(
            select(Profile)
            .where(
                Profile.vault_filename.like(f"%{name}%")
            )
            .order_by(Profile.parsed_at.desc())
            .limit(1)
        )
        profile = result.scalar_one_or_none()
        if profile:
            return json.loads(profile.parsed_json)
    return None
