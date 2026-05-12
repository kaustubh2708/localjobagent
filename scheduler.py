"""
scheduler.py — APScheduler setup for timed discovery runs.

Configurable schedule with per-platform timing, rate limiting,
and duplicate run prevention.
"""

import asyncio
import logging
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from modules.config import schedule_cfg

logger = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None
_run_in_progress = False


async def _agent_run():
    """
    Execute a full agent loop iteration:
    parse → discover → deduplicate → score → fetch salary → notify
    """
    global _run_in_progress

    if _run_in_progress:
        logger.warning("Agent run already in progress — skipping scheduled trigger")
        return

    _run_in_progress = True
    logger.info("═══ Agent run started at %s ═══", datetime.now().isoformat())

    try:
        # 1. Parse vault (re-parse if modified)
        from modules.parser import parse_vault
        try:
            profile = await parse_vault()
            logger.info("✓ Vault parsed")
        except FileNotFoundError as e:
            logger.error("Vault not found: %s", e)
            return
        except Exception as e:
            logger.error("Vault parse failed: %s", e)
            return

        # 2. Discover jobs
        from modules.discoverer import discover_jobs
        new_jobs = await discover_jobs()
        logger.info("✓ Discovery complete: %d new jobs", len(new_jobs))

        # 3. Score jobs (dedup is handled inside discoverer)
        from modules.scorer import score_jobs
        scores = await score_jobs()
        logger.info("✓ Scoring complete: %d jobs scored", len(scores))

        # 4. Fetch salary data
        from modules.salary import fetch_salaries_for_scored_jobs
        await fetch_salaries_for_scored_jobs()
        logger.info("✓ Salary data fetched")

        # 5. Update skill gaps
        from modules.gap_tracker import update_skill_gaps
        await update_skill_gaps()
        logger.info("✓ Skill gaps updated")

        # 6. Notify about high-scoring jobs
        from modules.notifier import notify_new_jobs
        high_scoring = [
            s for s in scores
            if s.get("above_threshold") and s.get("llm_score", 0) >= 70
        ]
        if high_scoring:
            notify_new_jobs(high_scoring)
            logger.info("✓ Notifications sent for %d high-scoring jobs",
                        len(high_scoring))

    except Exception as e:
        logger.error("Agent run failed: %s", e, exc_info=True)
    finally:
        _run_in_progress = False
        logger.info("═══ Agent run completed at %s ═══", datetime.now().isoformat())


def create_scheduler() -> AsyncIOScheduler:
    """Create and configure the APScheduler instance."""
    global _scheduler

    cfg = schedule_cfg()
    _scheduler = AsyncIOScheduler()

    if cfg.get("enabled", True):
        time_str = cfg.get("time", "09:00")
        timezone = cfg.get("timezone", "Asia/Kolkata")

        hour, minute = time_str.split(":")

        trigger = CronTrigger(
            hour=int(hour),
            minute=int(minute),
            timezone=timezone,
        )

        _scheduler.add_job(
            _agent_run,
            trigger=trigger,
            id="agent_loop",
            name="Agent Discovery Loop",
            replace_existing=True,
            max_instances=1,
        )

        logger.info(
            "Scheduler configured: daily at %s (%s)",
            time_str, timezone
        )

    return _scheduler


async def run_now():
    """Trigger an immediate agent run (outside schedule)."""
    logger.info("Manual agent run triggered")
    await _agent_run()


def get_scheduler() -> AsyncIOScheduler | None:
    return _scheduler
