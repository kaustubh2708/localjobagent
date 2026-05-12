"""
modules/salary.py — Salary Intelligence.

Estimates salary ranges by scraping Glassdoor, extracting from JD text,
or falling back to the user's static salary table in config.yaml.
"""

import logging
import re
from datetime import datetime

from playwright.async_api import async_playwright
from sqlalchemy import select

from db.models import Job, Score, SalaryEstimate
from db.session import get_session
from modules.config import salary_fallback_cfg, apply_cfg, scoring_cfg

logger = logging.getLogger(__name__)


def _extract_salary_from_jd(jd_text: str) -> tuple[int, int, str] | None:
    """
    Attempt to extract salary range from JD text using regex.
    Returns (low, high, currency) or None.
    """
    jd_lower = jd_text.lower()

    # INR patterns: ₹, rs, inr, lpa, lakhs, crore
    inr_patterns = [
        # "₹18,00,000 - ₹35,00,000" or "Rs. 18,00,000 - Rs. 35,00,000"
        r'(?:₹|rs\.?\s*|inr\s*)(\d[\d,]*)\s*[-–to]+\s*(?:₹|rs\.?\s*|inr\s*)(\d[\d,]*)',
        # "18 LPA - 35 LPA" or "18-35 lpa"
        r'(\d+(?:\.\d+)?)\s*[-–to]+\s*(\d+(?:\.\d+)?)\s*(?:lpa|lakhs?\s*(?:per\s*annum)?)',
        # "CTC: 18-35 lakhs"
        r'ctc[:\s]*(\d+(?:\.\d+)?)\s*[-–to]+\s*(\d+(?:\.\d+)?)\s*(?:lakh|lac)',
    ]

    for pattern in inr_patterns:
        match = re.search(pattern, jd_lower)
        if match:
            low_str, high_str = match.group(1), match.group(2)
            low_str = low_str.replace(",", "")
            high_str = high_str.replace(",", "")
            low = float(low_str)
            high = float(high_str)

            # If values look like LPA (< 200), convert to absolute
            if low < 200:
                low = int(low * 100000)
                high = int(high * 100000)
            else:
                low = int(low)
                high = int(high)

            return low, high, "INR"

    # USD patterns
    usd_patterns = [
        r'\$(\d[\d,]*)\s*[-–to]+\s*\$(\d[\d,]*)',
        r'(\d[\d,]*)\s*[-–to]+\s*(\d[\d,]*)\s*(?:usd|per\s*year|annually)',
    ]

    for pattern in usd_patterns:
        match = re.search(pattern, jd_lower)
        if match:
            low = int(match.group(1).replace(",", ""))
            high = int(match.group(2).replace(",", ""))
            return low, high, "USD"

    return None


async def _scrape_glassdoor(title: str, location: str) -> tuple[int, int] | None:
    """
    Scrape Glassdoor for salary estimate.
    Returns (low, high) or None if blocked/failed.
    """
    headed = apply_cfg().get("headed", True)

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=not headed)
            context = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0.0.0 Safari/537.36"
                )
            )
            page = await context.new_page()

            # Build Glassdoor search URL
            role_slug = title.lower().replace(" ", "-")
            loc_slug = location.split(",")[0].strip().lower().replace(" ", "-")
            url = f"https://www.glassdoor.co.in/Salaries/{loc_slug}-{role_slug}-salary-SRCH_IL.0,{len(loc_slug)}_IC2868007_KO{len(loc_slug)+1},{len(loc_slug)+1+len(role_slug)}.htm"

            await page.goto(url, wait_until="domcontentloaded", timeout=20000)

            # Try to extract median salary
            salary_el = await page.query_selector(
                "[data-test='mediaPay'], .css-1uyte9r, .salary-estimate"
            )
            if salary_el:
                text = await salary_el.inner_text()
                # Parse ₹18L or $120K etc.
                nums = re.findall(r'[\d,]+', text)
                if nums:
                    median = int(nums[0].replace(",", ""))
                    # Estimate range as ±20%
                    low = int(median * 0.8)
                    high = int(median * 1.2)
                    await browser.close()
                    return low, high

            await browser.close()

    except Exception as e:
        logger.debug("Glassdoor scrape failed: %s", e)

    return None


def _get_fallback_salary(title: str) -> tuple[int, int, str] | None:
    """Look up salary from the config.yaml fallback table."""
    fallback = salary_fallback_cfg()
    if not fallback:
        return None

    # Try exact match first, then partial
    title_lower = title.lower()
    for role, data in fallback.items():
        if role.lower() in title_lower or title_lower in role.lower():
            return data.get("low", 0), data.get("high", 0), data.get("currency", "INR")

    return None


async def fetch_salary_for_job(job_id: int):
    """
    Fetch salary estimate for a single job and store in DB.
    Tries: JD text extraction → Glassdoor → fallback table.
    """
    async with get_session() as session:
        # Check if already fetched
        existing = await session.execute(
            select(SalaryEstimate).where(SalaryEstimate.job_id == job_id)
        )
        if existing.scalar_one_or_none():
            return

        # Get job details
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        job = job_result.scalar_one_or_none()
        if not job:
            return

    title = job.title
    location = job.location or ""
    jd_text = job.jd_text or ""

    estimate_low = None
    estimate_high = None
    currency = "INR"
    source = "not_found"

    # 1. Try extracting from JD text
    jd_salary = _extract_salary_from_jd(jd_text)
    if jd_salary:
        estimate_low, estimate_high, currency = jd_salary
        source = "jd_listed"
        logger.info("Salary from JD for job %d: %d–%d %s",
                     job_id, estimate_low, estimate_high, currency)

    # 2. Try Glassdoor scraping
    if not estimate_low:
        glassdoor_result = await _scrape_glassdoor(title, location)
        if glassdoor_result:
            estimate_low, estimate_high = glassdoor_result
            source = "glassdoor"
            logger.info("Salary from Glassdoor for job %d: %d–%d",
                         job_id, estimate_low, estimate_high)

    # 3. Fallback table
    if not estimate_low:
        fallback = _get_fallback_salary(title)
        if fallback:
            estimate_low, estimate_high, currency = fallback
            source = "fallback"
            logger.info("Salary from fallback for job %d: %d–%d %s",
                         job_id, estimate_low, estimate_high, currency)

    # Store in DB
    async with get_session() as session:
        salary = SalaryEstimate(
            job_id=job_id,
            estimate_low=estimate_low,
            estimate_high=estimate_high,
            currency=currency,
            source=source,
            fetched_at=datetime.utcnow(),
        )
        session.add(salary)


async def fetch_salaries_for_scored_jobs():
    """
    Fetch salary estimates for all jobs that passed scoring
    but don't have salary data yet.
    """
    min_score = scoring_cfg().get("llm_score_threshold", 70)

    async with get_session() as session:
        result = await session.execute(
            select(Job.id)
            .join(Score, Job.id == Score.job_id)
            .outerjoin(SalaryEstimate, Job.id == SalaryEstimate.job_id)
            .where(Score.llm_score >= min_score)
            .where(SalaryEstimate.id.is_(None))
        )
        job_ids = [row[0] for row in result.all()]

    logger.info("Fetching salaries for %d jobs", len(job_ids))
    for job_id in job_ids:
        await fetch_salary_for_job(job_id)
