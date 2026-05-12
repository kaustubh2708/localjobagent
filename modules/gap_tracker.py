"""
modules/gap_tracker.py — Skill Gap Tracker.

Aggregates skill gaps from scored jobs, tracks frequency,
and exports weekly gap reports.
"""

import json
import logging
import os
from datetime import datetime, timedelta

from sqlalchemy import select, func

from db.models import Score, SkillGap
from db.session import get_session

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAP_REPORTS_DIR = os.path.join(PROJECT_ROOT, "logs", "gap_reports")


async def update_skill_gaps():
    """
    Aggregate gap skills from all scores in the last 30 days
    and update the skill_gaps table.
    """
    thirty_days_ago = datetime.utcnow() - timedelta(days=30)

    async with get_session() as session:
        result = await session.execute(
            select(Score.gaps)
            .where(Score.scored_at >= thirty_days_ago)
            .where(Score.gaps.isnot(None))
            .where(Score.gaps != "[]")
        )
        rows = result.all()

    # Count frequency of each gap skill
    gap_counts: dict[str, int] = {}
    for (gaps_json,) in rows:
        try:
            gaps = json.loads(gaps_json)
        except (json.JSONDecodeError, TypeError):
            continue

        for gap in gaps:
            skill = gap.strip().lower()
            if skill:
                gap_counts[skill] = gap_counts.get(skill, 0) + 1

    # Update DB
    async with get_session() as session:
        for skill, freq in gap_counts.items():
            result = await session.execute(
                select(SkillGap).where(
                    func.lower(SkillGap.skill) == skill
                )
            )
            existing = result.scalar_one_or_none()

            if existing:
                existing.frequency = freq
                existing.last_seen = datetime.utcnow()
            else:
                session.add(SkillGap(
                    skill=skill,
                    frequency=freq,
                    last_seen=datetime.utcnow(),
                ))

    logger.info("Skill gaps updated: %d unique skills tracked", len(gap_counts))


async def get_top_gaps(limit: int = 20) -> list[dict]:
    """Return the most frequently occurring skill gaps."""
    async with get_session() as session:
        result = await session.execute(
            select(SkillGap)
            .order_by(SkillGap.frequency.desc())
            .limit(limit)
        )
        gaps = result.scalars().all()

    return [
        {
            "skill": g.skill,
            "frequency": g.frequency,
            "last_seen": g.last_seen.isoformat() if g.last_seen else None,
        }
        for g in gaps
    ]


async def export_gap_report():
    """Export a gap report to logs/gap_reports/."""
    os.makedirs(GAP_REPORTS_DIR, exist_ok=True)
    date_str = datetime.now().strftime("%Y%m%d")
    report_path = os.path.join(GAP_REPORTS_DIR, f"gap_report_{date_str}.txt")

    gaps = await get_top_gaps(50)

    lines = [
        f"Skill Gap Report — {datetime.now().strftime('%B %d, %Y')}",
        "=" * 60,
        "",
        f"{'Rank':<6}{'Skill':<35}{'Frequency':<12}{'Last Seen'}",
        "-" * 60,
    ]

    for i, gap in enumerate(gaps, 1):
        lines.append(
            f"{i:<6}{gap['skill']:<35}{gap['frequency']:<12}"
            f"{gap['last_seen'] or 'N/A'}"
        )

    lines.append("")
    lines.append("=" * 60)
    lines.append(
        "Recommendations: Consider upskilling in the top 5 gaps "
        "if they align with your target roles."
    )

    with open(report_path, "w") as f:
        f.write("\n".join(lines))

    logger.info("Gap report exported: %s", report_path)
    return report_path
