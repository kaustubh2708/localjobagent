"""
modules/parser.py — Resume Vault Parser.

Reads the master .docx Resume Vault, sends it to Ollama for structured
JSON extraction, and stores the parsed profile in SQLite.
Re-parses only when the vault file has been modified since last parse.
"""

import json
import logging
import os
from datetime import datetime

from docx import Document
from sqlalchemy import select

from db.models import Profile
from db.session import get_session
from modules.ollama_client import OllamaClient
from modules.config import active_vault_path

logger = logging.getLogger(__name__)

# ── Output schema (given to the LLM) ─────────────────────────────────
PROFILE_SCHEMA = {
    "personal": {
        "name": "", "email": "", "phone": "", "linkedin": "", "github": "",
        "location": "", "target_roles": [], "open_to": []
    },
    "role_notes": {
        "backend": {"emphasise": [], "deemphasise": []},
        "ml": {"emphasise": [], "deemphasise": []}
    },
    "experience": [
        {"title": "", "company": "", "location": "", "duration": "",
         "type": "", "bullets": [], "tags": []}
    ],
    "projects": [
        {"name": "", "type": "", "duration": "", "stack": [],
         "description": "", "highlights": [], "tags": []}
    ],
    "skills": {
        "languages": {"proficient": [], "comfortable": [], "familiar": []},
        "frameworks": [], "tools": [], "concepts": []
    },
    "education": [],
    "certifications": [],
    "screening_answers": {}
}

# ── LLM Prompt ────────────────────────────────────────────────────────
PARSER_SYSTEM_PROMPT = (
    "You are a resume data extractor. Extract information from the resume vault "
    "document below and return ONLY a valid JSON object matching the schema exactly. "
    "No preamble, no explanation, no markdown fences. "
    "If a field has no data, use null or an empty array."
)


def _extract_vault_text(docx_path: str) -> str:
    """Extract full text from a .docx vault file."""
    doc = Document(docx_path)
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n".join(paragraphs)


def _get_vault_mtime(docx_path: str) -> float:
    """Return the modification timestamp of the vault file."""
    return os.path.getmtime(docx_path)


async def _should_reparse(vault_path: str) -> bool:
    """Check if the vault has been modified since the last parse."""
    vault_mtime = _get_vault_mtime(vault_path)
    vault_filename = os.path.basename(vault_path)

    async with get_session() as session:
        result = await session.execute(
            select(Profile)
            .where(Profile.vault_filename == vault_filename)
            .order_by(Profile.parsed_at.desc())
            .limit(1)
        )
        profile = result.scalar_one_or_none()

        if profile is None:
            return True

        last_parsed = profile.parsed_at.timestamp()
        return vault_mtime > last_parsed


async def parse_vault(vault_path: str | None = None,
                      force: bool = False) -> dict:
    """
    Parse the resume vault and return the structured profile JSON.

    If the vault hasn't been modified since the last parse, returns the
    cached version from SQLite unless force=True.
    """
    vault_path = vault_path or active_vault_path()

    if not os.path.exists(vault_path):
        raise FileNotFoundError(
            f"Resume vault not found: {vault_path}\n"
            f"Create your vault from vault/resume_vault_template.docx"
        )

    vault_filename = os.path.basename(vault_path)

    # Check if re-parse is needed
    if not force and not await _should_reparse(vault_path):
        logger.info("Vault unchanged since last parse — using cached profile")
        async with get_session() as session:
            result = await session.execute(
                select(Profile)
                .where(Profile.vault_filename == vault_filename)
                .where(Profile.is_active == True)
                .order_by(Profile.parsed_at.desc())
                .limit(1)
            )
            profile = result.scalar_one_or_none()
            if profile:
                return json.loads(profile.parsed_json)

    # Extract text from docx
    logger.info("Parsing vault: %s", vault_path)
    vault_text = _extract_vault_text(vault_path)

    if not vault_text.strip():
        raise ValueError("Vault file is empty or contains no text")

    # Build the prompt
    schema_json = json.dumps(PROFILE_SCHEMA, indent=2)
    prompt = (
        f"Schema: {schema_json}\n\n"
        f"Resume vault content:\n{vault_text}"
    )

    # Call Ollama
    client = OllamaClient()
    try:
        profile_data = await client.generate_json(
            prompt=prompt,
            system=PARSER_SYSTEM_PROMPT
        )
    finally:
        await client.close()

    # Validate basic structure
    if "personal" not in profile_data:
        logger.warning("Parsed profile missing 'personal' key — LLM output may be malformed")

    # Store in SQLite
    async with get_session() as session:
        # Deactivate previous profiles for this vault
        result = await session.execute(
            select(Profile).where(Profile.vault_filename == vault_filename)
        )
        for old_profile in result.scalars().all():
            old_profile.is_active = False

        # Insert new parsed profile
        new_profile = Profile(
            vault_filename=vault_filename,
            parsed_json=json.dumps(profile_data),
            parsed_at=datetime.utcnow(),
            is_active=True
        )
        session.add(new_profile)

    logger.info("Vault parsed successfully — profile stored in DB")
    return profile_data


async def get_active_profile() -> tuple[int, dict] | None:
    """Return (profile_id, parsed_json) for the currently active profile."""
    async with get_session() as session:
        result = await session.execute(
            select(Profile)
            .where(Profile.is_active == True)
            .order_by(Profile.parsed_at.desc())
            .limit(1)
        )
        profile = result.scalar_one_or_none()
        if profile:
            return profile.id, json.loads(profile.parsed_json)
    return None


def get_profile_text(profile_data: dict) -> str:
    """
    Flatten a parsed profile JSON into a plain-text string
    suitable for embedding. Used by the scorer for Stage 1 similarity.
    """
    parts = []

    personal = profile_data.get("personal", {})
    if personal.get("name"):
        parts.append(f"Name: {personal['name']}")
    if personal.get("target_roles"):
        parts.append(f"Target roles: {', '.join(personal['target_roles'])}")

    for exp in profile_data.get("experience", []):
        line = f"{exp.get('title', '')} at {exp.get('company', '')}"
        if exp.get("bullets"):
            line += " — " + "; ".join(exp["bullets"])
        parts.append(line)

    for proj in profile_data.get("projects", []):
        line = f"Project: {proj.get('name', '')}"
        if proj.get("stack"):
            line += f" ({', '.join(proj['stack'])})"
        if proj.get("highlights"):
            line += " — " + "; ".join(proj["highlights"])
        parts.append(line)

    skills = profile_data.get("skills", {})
    for category, value in skills.items():
        if isinstance(value, dict):
            for level, items in value.items():
                if items:
                    parts.append(f"Skills ({category}/{level}): {', '.join(items)}")
        elif isinstance(value, list) and value:
            parts.append(f"Skills ({category}): {', '.join(value)}")

    return "\n".join(parts)
