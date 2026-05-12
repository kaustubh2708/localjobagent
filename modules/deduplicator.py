"""
modules/deduplicator.py — JD-based duplicate detection.

SHA-256 hash of normalised JD text (lowercase, stripped whitespace, stripped HTML)
to prevent re-processing the same job discovered from multiple platforms.
"""

import hashlib
import json
import logging
import re
from datetime import datetime

from sqlalchemy import select

from db.models import Job, DedupLog
from db.session import get_session

logger = logging.getLogger(__name__)


def normalise_jd(text: str) -> str:
    """
    Normalise JD text for consistent hashing:
    - Strip HTML tags
    - Lowercase
    - Collapse all whitespace
    """
    # Strip HTML tags
    text = re.sub(r"<[^>]+>", "", text)
    # Lowercase
    text = text.lower()
    # Collapse whitespace
    text = re.sub(r"\s+", "", text)
    return text


def hash_jd(text: str) -> str:
    """Return SHA-256 hex digest of the normalised JD text."""
    normalised = normalise_jd(text)
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


async def is_duplicate(jd_text: str) -> tuple[bool, str]:
    """
    Check if a JD has already been seen.

    Returns:
        (is_dup, jd_hash) — True + hash if duplicate, False + hash if new.
    """
    jd_hash = hash_jd(jd_text)

    async with get_session() as session:
        result = await session.execute(
            select(Job).where(Job.jd_hash == jd_hash).limit(1)
        )
        existing = result.scalar_one_or_none()

        if existing:
            logger.info(
                "Duplicate detected: '%s' at '%s' already seen from %s",
                existing.title, existing.company, existing.platform
            )
            return True, jd_hash

    return False, jd_hash


async def log_duplicate(jd_hash: str, title: str, company: str,
                        platform: str):
    """
    Log a duplicate sighting in the dedup_log table.
    Updates platforms_seen if the hash already has a log entry.
    """
    async with get_session() as session:
        result = await session.execute(
            select(DedupLog).where(DedupLog.jd_hash == jd_hash).limit(1)
        )
        existing_log = result.scalar_one_or_none()

        if existing_log:
            # Update platforms list
            platforms = json.loads(existing_log.platforms_seen or "[]")
            if platform not in platforms:
                platforms.append(platform)
                existing_log.platforms_seen = json.dumps(platforms)
                logger.info(
                    "Dedup log updated: %s at %s now seen on %s",
                    title, company, platforms
                )
        else:
            # New dedup log entry
            new_log = DedupLog(
                jd_hash=jd_hash,
                title=title,
                company=company,
                platforms_seen=json.dumps([platform]),
                first_seen=datetime.utcnow()
            )
            session.add(new_log)
            logger.info(
                "Dedup log created: %s at %s [%s]",
                title, company, platform
            )
