"""
modules/applier.py — Auto Applier.

Automates job applications via Playwright for LinkedIn Easy Apply,
Naukri, Indeed, Wellfound, and external ATS forms.
Includes human-in-the-loop fallback for unknown questions.

SAFETY RAILS:
- NEVER applies without an approved_at timestamp in the DB
- NEVER applies to the same job twice (checks applied_at IS NULL)
- Headed browser by default — user watches every action
- Dry-run mode fills forms but never clicks Submit
"""

import asyncio
import json
import logging
import os
import random
import re
import subprocess
from datetime import datetime
from urllib.parse import quote

import yaml
from playwright.async_api import async_playwright, Page, BrowserContext
from sqlalchemy import select

from db.models import Job, Decision, Resume, Application
from db.session import get_session
from modules.config import apply_cfg, sessions_cfg, active_vault_path
from modules.parser import get_active_profile

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCREENSHOTS_DIR = os.path.join(PROJECT_ROOT, "logs", "applications")
ANSWERS_PATH = os.path.join(PROJECT_ROOT, "answers.yaml")


def _load_screening_answers(profile_data: dict) -> dict[str, str]:
    """
    Load screening Q&A from both the vault profile and answers.yaml.
    """
    answers: dict[str, str] = {}

    # From vault profile
    vault_answers = profile_data.get("screening_answers", {})
    if isinstance(vault_answers, dict):
        for q, a in vault_answers.items():
            answers[q.lower().strip()] = str(a)

    # From answers.yaml (auto-populated file)
    if os.path.exists(ANSWERS_PATH):
        with open(ANSWERS_PATH, "r") as f:
            yaml_answers = yaml.safe_load(f) or {}
        for q, a in yaml_answers.items():
            answers[q.lower().strip()] = str(a)

    return answers


def _match_answer(question: str, answers: dict[str, str]) -> str | None:
    """
    Try to match a screening question to known answers.
    Uses exact match first, then fuzzy keyword matching.
    """
    q_lower = question.lower().strip()

    # Exact match
    if q_lower in answers:
        return answers[q_lower]

    # Fuzzy match — check if enough keywords overlap
    q_words = set(re.findall(r'\w+', q_lower))
    best_score = 0.0
    best_answer = None

    for known_q, answer in answers.items():
        known_words = set(re.findall(r'\w+', known_q))
        if not known_words:
            continue
        overlap = len(q_words & known_words) / max(len(q_words), len(known_words))
        if overlap > best_score and overlap > 0.5:
            best_score = overlap
            best_answer = answer

    return best_answer


def _save_new_answer(question: str, answer: str):
    """Save a new Q&A to answers.yaml for future use."""
    existing = {}
    if os.path.exists(ANSWERS_PATH):
        with open(ANSWERS_PATH, "r") as f:
            existing = yaml.safe_load(f) or {}

    existing[question] = answer
    with open(ANSWERS_PATH, "w") as f:
        yaml.dump(existing, f, default_flow_style=False, allow_unicode=True)


async def _human_input(question: str) -> str:
    """
    Prompt the user for input when an unknown screening question is encountered.
    Runs in a separate thread to avoid blocking the event loop.
    """
    loop = asyncio.get_running_loop()
    answer = await loop.run_in_executor(
        None,
        lambda: input(f"\n⚠ Unknown question: {question}\nYour answer: ")
    )
    return answer.strip()


async def _take_screenshot(page: Page, job_id: int, step: str) -> str:
    """Take a screenshot and save it."""
    os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
    path = os.path.join(
        SCREENSHOTS_DIR,
        f"job_{job_id}_{step}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    )
    await page.screenshot(path=path, full_page=True)
    return path


async def _validate_can_apply(job_id: int) -> tuple[Job, Resume]:
    """
    Validate that a job can be applied to.
    Enforces: approved_at exists AND applied_at is NULL.
    """
    async with get_session() as session:
        # Check approval
        decision_result = await session.execute(
            select(Decision).where(
                Decision.job_id == job_id,
                Decision.decision == "approved"
            )
        )
        decision = decision_result.scalar_one_or_none()
        if not decision:
            raise ValueError(
                f"SAFETY: Job {job_id} has no 'approved' decision — cannot apply"
            )

        # Check not already applied
        app_result = await session.execute(
            select(Application).where(Application.job_id == job_id)
        )
        existing_app = app_result.scalar_one_or_none()
        if existing_app and existing_app.applied_at:
            raise ValueError(
                f"SAFETY: Job {job_id} already applied at {existing_app.applied_at} — "
                f"refusing to apply twice"
            )

        # Get job
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        job = job_result.scalar_one_or_none()
        if not job:
            raise ValueError(f"Job {job_id} not found")

        # Get resume
        resume_result = await session.execute(
            select(Resume).where(Resume.job_id == job_id)
        )
        resume = resume_result.scalar_one_or_none()
        if not resume:
            raise ValueError(f"No resume generated for job {job_id} — generate one first")

    return job, resume


# ═══════════════════════════════════════════════════════════════════════
# LinkedIn Easy Apply
# ═══════════════════════════════════════════════════════════════════════

async def _apply_linkedin_easy(page: Page, job: Job, resume: Resume,
                               profile_data: dict, dry_run: bool) -> str:
    """Handle LinkedIn Easy Apply flow."""
    answers = _load_screening_answers(profile_data)
    personal = profile_data.get("personal", {})

    await page.goto(job.url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(random.uniform(2, 4))

    # Click Easy Apply button
    easy_btn = await page.query_selector(
        "button.jobs-apply-button, "
        "[data-control-name='jobdetails_topcard_inapply']"
    )
    if not easy_btn:
        return "Easy Apply button not found"

    await easy_btn.click()
    await asyncio.sleep(random.uniform(1, 3))

    # Multi-step form handling
    max_steps = 10
    for step in range(max_steps):
        await asyncio.sleep(random.uniform(1, 2))

        # Fill text inputs
        inputs = await page.query_selector_all(
            "input[type='text'], input[type='email'], input[type='tel'], "
            "input[type='number'], textarea"
        )
        for inp in inputs:
            label_el = await inp.evaluate(
                "el => el.closest('.fb-dash-form-element')?.querySelector('label')?.textContent || "
                "el.getAttribute('aria-label') || el.getAttribute('placeholder') || ''"
            )
            label = str(label_el).strip().lower()

            current_val = await inp.input_value()
            if current_val.strip():
                continue  # Already filled

            # Map to profile data
            value = None
            if any(k in label for k in ["first name", "given name"]):
                value = personal.get("name", "").split()[0] if personal.get("name") else ""
            elif any(k in label for k in ["last name", "family name", "surname"]):
                parts = personal.get("name", "").split()
                value = parts[-1] if len(parts) > 1 else ""
            elif "email" in label:
                value = personal.get("email", "")
            elif "phone" in label or "mobile" in label:
                value = personal.get("phone", "")
            elif "linkedin" in label:
                value = personal.get("linkedin", "")
            elif "github" in label:
                value = personal.get("github", "")
            elif "city" in label or "location" in label:
                value = personal.get("location", "")

            if not value:
                # Try screening answers
                value = _match_answer(label_el, answers)

            if not value:
                value = await _human_input(f"[LinkedIn] {label_el}")
                _save_new_answer(label_el, value)

            if value:
                await inp.fill(value)
                await asyncio.sleep(random.uniform(0.3, 0.8))

        # Handle file uploads
        file_inputs = await page.query_selector_all("input[type='file']")
        for fi in file_inputs:
            if resume.pdf_path and os.path.exists(resume.pdf_path):
                await fi.set_input_files(resume.pdf_path)
                await asyncio.sleep(1)

        # Check for Next or Submit button
        submit_btn = await page.query_selector(
            "button[aria-label='Submit application'], "
            "button[aria-label='Review'], "
            "button:has-text('Submit application')"
        )
        next_btn = await page.query_selector(
            "button[aria-label='Continue to next step'], "
            "button:has-text('Next'), "
            "button:has-text('Review')"
        )

        if submit_btn:
            if dry_run:
                logger.info("DRY RUN: Would submit LinkedIn Easy Apply for job %d",
                            job.id)
                return "dry_run_success"
            else:
                await submit_btn.click()
                await asyncio.sleep(2)
                return "success"
        elif next_btn:
            await next_btn.click()
            await asyncio.sleep(random.uniform(1, 2))
        else:
            # No buttons found — might be done or stuck
            break

    return "completed_all_steps"


# ═══════════════════════════════════════════════════════════════════════
# Native Form Apply  (Naukri / Indeed / ATS)
# ═══════════════════════════════════════════════════════════════════════

async def _apply_native_form(page: Page, job: Job, resume: Resume,
                             profile_data: dict, dry_run: bool) -> str:
    """Handle native job application forms."""
    answers = _load_screening_answers(profile_data)
    personal = profile_data.get("personal", {})

    await page.goto(job.url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(random.uniform(2, 4))

    # Look for "Apply" button to start the flow
    apply_btn = await page.query_selector(
        "button:has-text('Apply'), "
        "a:has-text('Apply Now'), "
        "a:has-text('Apply on company'), "
        "button:has-text('Apply Now'), "
        "#apply-button"
    )
    if apply_btn:
        await apply_btn.click()
        await asyncio.sleep(random.uniform(2, 4))

    max_steps = 15
    for step in range(max_steps):
        await asyncio.sleep(random.uniform(1, 2))

        # Fill all visible inputs
        inputs = await page.query_selector_all(
            "input:visible, textarea:visible, select:visible"
        )
        for inp in inputs:
            input_type = await inp.get_attribute("type") or "text"
            name = await inp.get_attribute("name") or ""
            label = await inp.evaluate(
                "el => {"
                "  const label = el.closest('.form-group, .field-container, label');"
                "  return label ? label.textContent.trim() : "
                "    (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '');"
                "}"
            )
            label = str(label).strip().lower()

            if input_type == "file":
                if resume.pdf_path and os.path.exists(resume.pdf_path):
                    await inp.set_input_files(resume.pdf_path)
                    await asyncio.sleep(1)
                continue

            if input_type == "hidden":
                continue

            current_val = await inp.input_value() if input_type != "select-one" else ""
            if current_val.strip():
                continue

            # Auto-fill known fields
            value = None
            field_map = {
                "name": personal.get("name", ""),
                "email": personal.get("email", ""),
                "phone": personal.get("phone", ""),
                "mobile": personal.get("phone", ""),
                "linkedin": personal.get("linkedin", ""),
                "github": personal.get("github", ""),
                "city": personal.get("location", ""),
                "location": personal.get("location", ""),
            }
            for key, val in field_map.items():
                if key in label or key in name.lower():
                    value = val
                    break

            if not value:
                value = _match_answer(label, answers)

            if not value and label:
                value = await _human_input(f"[Form] {label}")
                _save_new_answer(label, value)

            if value:
                tag = await inp.evaluate("el => el.tagName.toLowerCase()")
                if tag == "select":
                    options = await inp.query_selector_all("option")
                    for opt in options:
                        opt_text = await opt.inner_text()
                        if value.lower() in opt_text.lower():
                            await inp.select_option(value=await opt.get_attribute("value"))
                            break
                else:
                    await inp.fill(value)
                await asyncio.sleep(random.uniform(0.3, 0.8))

        # Look for Next / Submit
        submit_btn = await page.query_selector(
            "button[type='submit']:has-text('Submit'), "
            "input[type='submit'], "
            "button:has-text('Submit Application'), "
            "button:has-text('Complete Application')"
        )
        next_btn = await page.query_selector(
            "button:has-text('Next'), button:has-text('Continue'), "
            "a:has-text('Next Step')"
        )

        if submit_btn:
            if dry_run:
                logger.info("DRY RUN: Would submit form for job %d", job.id)
                return "dry_run_success"
            else:
                await submit_btn.click()
                await asyncio.sleep(3)
                return "success"
        elif next_btn:
            await next_btn.click()
            await asyncio.sleep(random.uniform(1, 3))
        else:
            break

    return "form_completed"


# ═══════════════════════════════════════════════════════════════════════
# Email Application
# ═══════════════════════════════════════════════════════════════════════

async def _apply_email(job: Job, resume: Resume, profile_data: dict) -> str:
    """Generate email draft and open in default mail client."""
    personal = profile_data.get("personal", {})

    # Extract email from JD
    email_match = re.search(
        r'[\w.+-]+@[\w-]+\.[\w.]+', job.jd_text or ""
    )
    if not email_match:
        return "no_email_found"

    to_email = email_match.group()
    subject = f"Application: {job.title} at {job.company}"
    body = (
        f"Dear Hiring Manager,\n\n"
        f"Please find my application for the {job.title} position at {job.company}.\n\n"
        f"I have attached my resume for your review.\n\n"
        f"Best regards,\n{personal.get('name', '')}\n"
        f"{personal.get('email', '')}\n{personal.get('phone', '')}"
    )

    # Open default mail client with mailto: link
    mailto = f"mailto:{to_email}?subject={quote(subject)}&body={quote(body)}"
    try:
        subprocess.run(["open", mailto], check=True)
        return "email_draft_opened"
    except Exception:
        return "email_fallback_failed"


# ═══════════════════════════════════════════════════════════════════════
# Main Apply Orchestrator
# ═══════════════════════════════════════════════════════════════════════

async def apply_to_job(job_id: int, dry_run: bool | None = None) -> dict:
    """
    Apply to a single approved job.

    Safety: validates approval status and no-double-apply before proceeding.
    """
    cfg = apply_cfg()
    if dry_run is None:
        dry_run = cfg.get("dry_run", False)
    headed = cfg.get("headed", True)

    # SAFETY VALIDATION
    job, resume = await _validate_can_apply(job_id)

    profile_result = await get_active_profile()
    if not profile_result:
        raise ValueError("No active profile")
    _, profile_data = profile_result

    app_type = job.application_type or "native_form"
    status = "failed"
    screenshot_path = ""

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=not headed,
            args=["--disable-blink-features=AutomationControlled"]
        )

        # Load cookies if available
        platform = job.platform
        cookie_path = sessions_cfg().get(f"{platform}_cookies_path", "")
        context = await browser.new_context(
            user_agent=random.choice([
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
            ])
        )
        if cookie_path and os.path.exists(cookie_path):
            with open(cookie_path, "r") as f:
                cookies = json.loads(f.read())
            await context.add_cookies(cookies)

        page = await context.new_page()

        try:
            if app_type == "linkedin_easy_apply":
                result = await _apply_linkedin_easy(
                    page, job, resume, profile_data, dry_run
                )
            elif app_type == "email":
                result = await _apply_email(job, resume, profile_data)
            else:
                result = await _apply_native_form(
                    page, job, resume, profile_data, dry_run
                )

            if "success" in result or "dry_run" in result:
                status = "applied" if "success" in result else "dry_run"
                screenshot_path = await _take_screenshot(page, job_id, "confirmation")
            else:
                status = "failed"
                screenshot_path = await _take_screenshot(page, job_id, "failed")

        except Exception as e:
            logger.error("Application failed for job %d: %s", job_id, e)
            status = "failed"
            try:
                screenshot_path = await _take_screenshot(page, job_id, "error")
            except Exception:
                pass

        finally:
            await browser.close()

    # Store application record
    if status != "dry_run":
        async with get_session() as session:
            application = Application(
                job_id=job_id,
                resume_id=resume.id if resume else None,
                applied_at=datetime.utcnow() if status == "applied" else None,
                status=status,
                confirmation_screenshot=screenshot_path,
            )
            session.add(application)

    logger.info("Application result for job %d: %s", job_id, status)

    return {
        "job_id": job_id,
        "status": status,
        "screenshot": screenshot_path,
        "dry_run": dry_run,
    }


async def apply_batch(job_ids: list[int], dry_run: bool | None = None):
    """
    Apply to multiple jobs with configurable delays between applications.
    """
    cfg = apply_cfg()
    delay_min = cfg.get("delay_between_applications_min", 300)
    delay_max = cfg.get("delay_between_applications_max", 900)

    results = []
    for i, job_id in enumerate(job_ids):
        result = await apply_to_job(job_id, dry_run=dry_run)
        results.append(result)

        # Delay between applications (not after the last one)
        if i < len(job_ids) - 1:
            delay = random.uniform(delay_min, delay_max)
            logger.info("Waiting %.0f seconds before next application...", delay)
            await asyncio.sleep(delay)

    return results
