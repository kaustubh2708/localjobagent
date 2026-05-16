"""
modules/discoverer.py — Job Discovery Engine.

Scrapes jobs from LinkedIn, Naukri, Indeed, and Wellfound using Playwright.
Each platform has its own async scraper class inheriting from BaseScraper.
Config controls which platforms are active.
"""

import asyncio
import json
import logging
import random
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any
from urllib.parse import quote_plus

from playwright.async_api import async_playwright, Browser, Page, BrowserContext

from modules.config import search_cfg, sessions_cfg, apply_cfg
from modules.deduplicator import is_duplicate, hash_jd, log_duplicate
from db.models import Job
from db.session import get_session

logger = logging.getLogger(__name__)

# ── Realistic User-Agent rotation list ─────────────────────────────────
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.5; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 OPR/109.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Vivaldi/6.7",
]


async def _human_delay(min_s: float = 1.5, max_s: float = 4.0):
    """Sleep for a random human-like duration."""
    await asyncio.sleep(random.uniform(min_s, max_s))


async def _page_delay():
    """Longer delay between pages."""
    await asyncio.sleep(random.uniform(3.0, 8.0))


class JobData:
    """Standardised job data container before DB insertion."""
    def __init__(self, **kwargs):
        self.title: str = kwargs.get("title", "")
        self.company: str = kwargs.get("company", "")
        self.location: str = kwargs.get("location", "")
        self.jd_text: str = kwargs.get("jd_text", "")
        self.url: str = kwargs.get("url", "")
        self.platform: str = kwargs.get("platform", "")
        self.date_posted: str = kwargs.get("date_posted", "")
        self.experience_required: str = kwargs.get("experience_required", "")
        self.salary_range_listed: str = kwargs.get("salary_range_listed", "")
        self.requires_cover_letter: bool = kwargs.get("requires_cover_letter", False)
        self.employment_type: str = kwargs.get("employment_type", "")
        self.application_type: str = kwargs.get("application_type", "native_form")


def _detect_cover_letter_required(jd_text: str) -> bool:
    """Detect if the JD requests a cover letter."""
    indicators = [
        "cover letter", "covering letter", "please include a cover letter",
        "attach your cover letter", "submit a cover letter",
        "letter of motivation", "motivation letter"
    ]
    jd_lower = jd_text.lower()
    return any(ind in jd_lower for ind in indicators)


# ═══════════════════════════════════════════════════════════════════════
# Base Scraper
# ═══════════════════════════════════════════════════════════════════════

class BaseScraper(ABC):
    """Abstract base for all platform scrapers."""

    platform_name: str = ""

    def __init__(self):
        self.cfg = search_cfg()
        self.max_jobs = self.cfg.get("max_jobs_per_platform_per_run", 50)
        self.keywords: list[str] = self.cfg.get("keywords", [])
        self.location: str = self.cfg.get("location", "")

    async def _create_context(self, browser: Browser) -> BrowserContext:
        """Create a browser context with stealth settings."""
        ua = random.choice(USER_AGENTS)
        context = await browser.new_context(
            user_agent=ua,
            viewport={"width": 1366, "height": 768},
            locale="en-US",
        )
        # Load cookies if configured
        cookies_path = sessions_cfg().get(f"{self.platform_name}_cookies_path", "")
        if cookies_path and cookies_path.strip():
            try:
                with open(cookies_path, "r") as f:
                    cookies = json.loads(f.read())
                await context.add_cookies(cookies)
                logger.info("Loaded cookies for %s", self.platform_name)
            except Exception as e:
                logger.warning("Failed to load cookies for %s: %s",
                               self.platform_name, e)
        return context

    @abstractmethod
    async def scrape(self, browser: Browser) -> list[JobData]:
        """Scrape jobs from this platform. Implement in subclasses."""
        ...

    async def run(self, browser: Browser) -> list[dict[str, Any]]:
        """
        Run the scraper, deduplicate, and insert new jobs into SQLite.
        Returns list of inserted job dicts.
        """
        try:
            raw_jobs = await self.scrape(browser)
        except Exception as e:
            logger.error("Scraper %s failed: %s", self.platform_name, e)
            return []

        inserted = []
        for job_data in raw_jobs:
            if not job_data.jd_text.strip():
                continue

            # Auto-detect cover letter requirement
            if not job_data.requires_cover_letter:
                job_data.requires_cover_letter = _detect_cover_letter_required(
                    job_data.jd_text
                )

            # Deduplicate
            dup, jd_hash = await is_duplicate(job_data.jd_text)
            if dup:
                await log_duplicate(
                    jd_hash, job_data.title, job_data.company,
                    job_data.platform
                )
                continue

            # Insert into DB
            async with get_session() as session:
                job = Job(
                    title=job_data.title,
                    company=job_data.company,
                    location=job_data.location,
                    platform=job_data.platform,
                    url=job_data.url,
                    jd_text=job_data.jd_text,
                    jd_hash=jd_hash,
                    date_posted=job_data.date_posted,
                    employment_type=job_data.employment_type,
                    requires_cover_letter=job_data.requires_cover_letter,
                    application_type=job_data.application_type,
                    scraped_at=datetime.utcnow(),
                )
                session.add(job)

            inserted.append({
                "title": job_data.title,
                "company": job_data.company,
                "platform": job_data.platform,
            })
            logger.info("New job: %s at %s [%s]",
                        job_data.title, job_data.company, job_data.platform)

        logger.info("%s: %d new jobs inserted (out of %d scraped)",
                    self.platform_name, len(inserted), len(raw_jobs))
        return inserted


# ═══════════════════════════════════════════════════════════════════════
# LinkedIn Scraper
# ═══════════════════════════════════════════════════════════════════════

class LinkedInScraper(BaseScraper):
    platform_name = "linkedin"

    async def scrape(self, browser: Browser) -> list[JobData]:
        jobs: list[JobData] = []
        context = await self._create_context(browser)
        page = await context.new_page()

        try:
            for keyword in self.keywords:
                if len(jobs) >= self.max_jobs:
                    break

                search_url = (
                    f"https://www.linkedin.com/jobs/search/"
                    f"?keywords={quote_plus(keyword)}"
                    f"&location={quote_plus(self.location)}"
                    f"&f_TPR=r604800"  # Past week
                    f"&position=1&pageNum=0"
                )

                logger.info("LinkedIn: searching '%s'", keyword)
                await page.goto(search_url, wait_until="domcontentloaded",
                                timeout=30000)
                await _human_delay(2, 5)

                # Scroll to load more jobs
                for _ in range(3):
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await _human_delay(1, 2)

                # Extract job cards
                cards = await page.query_selector_all(
                    ".base-card, .job-search-card, [data-entity-urn]"
                )
                for card in cards[:self.max_jobs - len(jobs)]:
                    try:
                        title_el = await card.query_selector(
                            ".base-search-card__title, .job-search-card__title, h3"
                        )
                        company_el = await card.query_selector(
                            ".base-search-card__subtitle, h4, .job-search-card__company-name"
                        )
                        location_el = await card.query_selector(
                            ".job-search-card__location, .base-search-card__metadata"
                        )
                        link_el = await card.query_selector("a[href*='/jobs/']")

                        title = await title_el.inner_text() if title_el else ""
                        company = await company_el.inner_text() if company_el else ""
                        location = await location_el.inner_text() if location_el else ""
                        url = await link_el.get_attribute("href") if link_el else ""

                        title = title.strip()
                        company = company.strip()
                        location = location.strip()

                        if not title or not company:
                            continue

                        # Navigate to job detail to get full JD
                        if link_el:
                            await link_el.click()
                            await _human_delay(2, 4)

                        jd_el = await page.query_selector(
                            ".show-more-less-html__markup, "
                            ".description__text, "
                            ".jobs-description__content"
                        )
                        jd_text = await jd_el.inner_text() if jd_el else ""

                        # Detect Easy Apply
                        easy_apply = await page.query_selector(
                            "button.jobs-apply-button, "
                            "[data-control-name='jobdetails_topcard_inapply']"
                        )
                        app_type = "linkedin_easy_apply" if easy_apply else "native_form"

                        jobs.append(JobData(
                            title=title, company=company, location=location,
                            jd_text=jd_text.strip(), url=url.strip(),
                            platform="linkedin", application_type=app_type,
                        ))
                        await _human_delay()

                    except Exception as e:
                        logger.debug("LinkedIn card parse error: %s", e)
                        continue

                await _page_delay()

        except Exception as e:
            logger.error("LinkedIn scraper error: %s", e)
        finally:
            await context.close()

        return jobs


# ═══════════════════════════════════════════════════════════════════════
# Naukri Scraper
# ═══════════════════════════════════════════════════════════════════════

class NaukriScraper(BaseScraper):
    platform_name = "naukri"

    async def scrape(self, browser: Browser) -> list[JobData]:
        jobs: list[JobData] = []
        context = await self._create_context(browser)
        page = await context.new_page()

        try:
            for keyword in self.keywords:
                if len(jobs) >= self.max_jobs:
                    break

                slug = keyword.lower().replace(" ", "-")
                search_url = (
                    f"https://www.naukri.com/{slug}-jobs-in-"
                    f"{self.location.split(',')[0].strip().lower()}"
                )

                logger.info("Naukri: searching '%s'", keyword)
                await page.goto(search_url, wait_until="domcontentloaded",
                                timeout=30000)
                await _human_delay(2, 5)

                # Job listing cards
                cards = await page.query_selector_all(
                    ".srp-jobtuple-wrapper, article.jobTuple, .cust-job-tuple"
                )

                for card in cards[:self.max_jobs - len(jobs)]:
                    try:
                        title_el = await card.query_selector(
                            ".title, .job-title, a.title"
                        )
                        company_el = await card.query_selector(
                            ".comp-name, .company-name, a.subTitle"
                        )
                        location_el = await card.query_selector(
                            ".loc-wrap .loc, .location, .locWdth"
                        )
                        exp_el = await card.query_selector(
                            ".exp-wrap .expwdth, .experience"
                        )

                        title = await title_el.inner_text() if title_el else ""
                        company = await company_el.inner_text() if company_el else ""
                        location = await location_el.inner_text() if location_el else ""
                        exp = await exp_el.inner_text() if exp_el else ""

                        # Get detail URL
                        link_el = await card.query_selector("a[href*='naukri.com']")
                        url = await link_el.get_attribute("href") if link_el else ""

                        title = title.strip()
                        company = company.strip()

                        if not title or not company:
                            continue

                        # Navigate to detail page for full JD
                        if url:
                            detail_page = await context.new_page()
                            await detail_page.goto(url, wait_until="domcontentloaded",
                                                   timeout=30000)
                            await _human_delay(2, 4)

                            jd_el = await detail_page.query_selector(
                                ".job-desc, .jd-container, .dang-inner-html"
                            )
                            jd_text = await jd_el.inner_text() if jd_el else ""
                            await detail_page.close()
                        else:
                            jd_text = ""

                        jobs.append(JobData(
                            title=title, company=company,
                            location=location.strip(),
                            jd_text=jd_text.strip(), url=url.strip(),
                            platform="naukri",
                            experience_required=exp.strip(),
                            application_type="native_form",
                        ))
                        await _human_delay()

                    except Exception as e:
                        logger.debug("Naukri card parse error: %s", e)
                        continue

                await _page_delay()

        except Exception as e:
            logger.error("Naukri scraper error: %s", e)
        finally:
            await context.close()

        return jobs


# ═══════════════════════════════════════════════════════════════════════
# Indeed Scraper
# ═══════════════════════════════════════════════════════════════════════

class IndeedScraper(BaseScraper):
    platform_name = "indeed"

    async def scrape(self, browser: Browser) -> list[JobData]:
        jobs: list[JobData] = []
        context = await self._create_context(browser)
        page = await context.new_page()

        try:
            for keyword in self.keywords:
                if len(jobs) >= self.max_jobs:
                    break

                search_url = (
                    f"https://in.indeed.com/jobs"
                    f"?q={quote_plus(keyword)}"
                    f"&l={quote_plus(self.location.split(',')[0].strip())}"
                    f"&fromage=7"  # Last 7 days
                )

                logger.info("Indeed: searching '%s'", keyword)
                await page.goto(search_url, wait_until="domcontentloaded",
                                timeout=30000)
                await _human_delay(2, 5)

                # Check for captcha
                captcha = await page.query_selector(
                    "#captcha-form, .captcha, iframe[src*='captcha']"
                )
                if captcha:
                    logger.warning(
                        "Indeed CAPTCHA detected — please solve it in the browser window"
                    )
                    # Wait up to 2 minutes for user to solve
                    for _ in range(24):
                        await asyncio.sleep(5)
                        captcha = await page.query_selector(
                            "#captcha-form, .captcha, iframe[src*='captcha']"
                        )
                        if not captcha:
                            break
                    else:
                        logger.error("Indeed CAPTCHA not solved — skipping platform")
                        break

                # Job cards
                cards = await page.query_selector_all(
                    ".job_seen_beacon, .result, .jobsearch-ResultsList > li"
                )

                for card in cards[:self.max_jobs - len(jobs)]:
                    try:
                        title_el = await card.query_selector(
                            "h2.jobTitle a, .jobTitle span, a.jcs-JobTitle"
                        )
                        company_el = await card.query_selector(
                            "[data-testid='company-name'], .companyName"
                        )
                        location_el = await card.query_selector(
                            "[data-testid='text-location'], .companyLocation"
                        )

                        title = await title_el.inner_text() if title_el else ""
                        company = await company_el.inner_text() if company_el else ""
                        location = await location_el.inner_text() if location_el else ""

                        title = title.strip()
                        company = company.strip()

                        if not title or not company:
                            continue

                        # Click to get full JD in side panel
                        if title_el:
                            await title_el.click()
                            await _human_delay(2, 4)

                        jd_el = await page.query_selector(
                            "#jobDescriptionText, .jobsearch-jobDescriptionText"
                        )
                        jd_text = await jd_el.inner_text() if jd_el else ""

                        # Get job URL
                        url_el = await card.query_selector("a[href*='/viewjob']")
                        url = ""
                        if url_el:
                            href = await url_el.get_attribute("href")
                            if href and not href.startswith("http"):
                                url = f"https://in.indeed.com{href}"
                            else:
                                url = href or ""

                        jobs.append(JobData(
                            title=title, company=company,
                            location=location.strip(),
                            jd_text=jd_text.strip(), url=url.strip(),
                            platform="indeed",
                            application_type="native_form",
                        ))
                        await _human_delay()

                    except Exception as e:
                        logger.debug("Indeed card parse error: %s", e)
                        continue

                await _page_delay()

        except Exception as e:
            logger.error("Indeed scraper error: %s", e)
        finally:
            await context.close()

        return jobs


# ═══════════════════════════════════════════════════════════════════════
# Wellfound Scraper
# ═══════════════════════════════════════════════════════════════════════

class WellfoundScraper(BaseScraper):
    platform_name = "wellfound"

    async def scrape(self, browser: Browser) -> list[JobData]:
        jobs: list[JobData] = []
        context = await self._create_context(browser)
        page = await context.new_page()

        try:
            for keyword in self.keywords:
                if len(jobs) >= self.max_jobs:
                    break

                slug = keyword.lower().replace(" ", "-")
                search_url = f"https://wellfound.com/role/{slug}"

                logger.info("Wellfound: searching '%s'", keyword)
                await page.goto(search_url, wait_until="domcontentloaded",
                                timeout=30000)
                await _human_delay(2, 5)

                # Scroll to load more
                for _ in range(3):
                    await page.evaluate(
                        "window.scrollTo(0, document.body.scrollHeight)"
                    )
                    await _human_delay(1, 2)

                # Job listings
                cards = await page.query_selector_all(
                    "[data-test='StartupResult'], "
                    ".styles_component__ICDex, "
                    ".job-listing"
                )

                for card in cards[:self.max_jobs - len(jobs)]:
                    try:
                        title_el = await card.query_selector(
                            "a.job-title, h2, [data-test='JobTitle']"
                        )
                        company_el = await card.query_selector(
                            "a.startup-link, h3, [data-test='StartupName']"
                        )
                        location_el = await card.query_selector(
                            ".location, [data-test='Location']"
                        )
                        salary_el = await card.query_selector(
                            ".salary, [data-test='Salary']"
                        )

                        title = await title_el.inner_text() if title_el else ""
                        company = await company_el.inner_text() if company_el else ""
                        location = await location_el.inner_text() if location_el else ""
                        salary = await salary_el.inner_text() if salary_el else ""

                        title = title.strip()
                        company = company.strip()

                        if not title or not company:
                            continue

                        # Get job detail URL
                        link_el = await card.query_selector("a[href*='/jobs/']")
                        url = ""
                        if link_el:
                            href = await link_el.get_attribute("href")
                            if href and not href.startswith("http"):
                                url = f"https://wellfound.com{href}"
                            else:
                                url = href or ""

                        # Navigate to detail page for full JD
                        jd_text = ""
                        if url:
                            detail_page = await context.new_page()
                            await detail_page.goto(
                                url, wait_until="domcontentloaded", timeout=30000
                            )
                            await _human_delay(2, 4)

                            jd_el = await detail_page.query_selector(
                                ".job-description, .description, [data-test='JobDescription']"
                            )
                            jd_text = await jd_el.inner_text() if jd_el else ""
                            await detail_page.close()

                        jobs.append(JobData(
                            title=title, company=company,
                            location=location.strip(),
                            jd_text=jd_text.strip(), url=url.strip(),
                            platform="wellfound",
                            salary_range_listed=salary.strip(),
                            application_type="native_form",
                        ))
                        await _human_delay()

                    except Exception as e:
                        logger.debug("Wellfound card parse error: %s", e)
                        continue

                await _page_delay()

        except Exception as e:
            logger.error("Wellfound scraper error: %s", e)
        finally:
            await context.close()

        return jobs


# ═══════════════════════════════════════════════════════════════════════
# Discovery Orchestrator
# ═══════════════════════════════════════════════════════════════════════

# Map of platform name → scraper class
SCRAPER_REGISTRY: dict[str, type[BaseScraper]] = {
    "linkedin": LinkedInScraper,
    "naukri": NaukriScraper,
    "indeed": IndeedScraper,
    "wellfound": WellfoundScraper,
}


async def discover_jobs() -> list[dict]:
    """
    Run all active platform scrapers and return a list of newly inserted jobs.
    """
    cfg = search_cfg()
    platforms = cfg.get("platforms", {})
    headed = apply_cfg().get("headed", True)

    all_jobs: list[dict] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=not headed,
            args=["--disable-blink-features=AutomationControlled"]
        )

        for platform_name, scraper_cls in SCRAPER_REGISTRY.items():
            if not platforms.get(platform_name, False):
                logger.info("Skipping disabled platform: %s", platform_name)
                continue

            logger.info("Starting discovery on: %s", platform_name)
            scraper = scraper_cls()

            try:
                new_jobs = await scraper.run(browser)
                all_jobs.extend(new_jobs)
            except Exception as e:
                logger.error("Platform %s failed: %s", platform_name, e)

        await browser.close()

    logger.info("Discovery complete: %d new jobs across all platforms",
                len(all_jobs))
    return all_jobs
