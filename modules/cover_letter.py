"""
modules/cover_letter.py — Cover Letter Generator.

Generates a tailored cover letter when the JD requires one.
Max 250 words, uses ONLY facts from the vault.
"""

import json
import html
import logging
import os
from datetime import datetime

from sqlalchemy import select

from db.models import Job, Resume
from db.session import get_session
from modules.ollama_client import OllamaClient
from modules.parser import get_active_profile

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESUMES_DIR = os.path.join(PROJECT_ROOT, "logs", "resumes")

# ── LLM Prompt (verbatim from spec) ──────────────────────────────────
COVER_LETTER_PROMPT = """Write a professional cover letter for this job application. Max 250 words.
Rules:
1. Opening: specific reference to the company and role — no generic openers
2. Body: connect 2-3 of the candidate's strongest matching skills to the JD's stated needs
3. Closing: confident, brief
4. Use ONLY facts present in the candidate profile — invent nothing
5. Tone: professional but human, not stiff

Return ONLY the cover letter text. No preamble.

Candidate profile:
{profile_json}

Job description:
{jd_text}"""


async def generate_cover_letter(job_id: int) -> dict:
    """
    Generate a cover letter for a job that requires one.

    Returns dict with cover letter text and PDF path.
    """
    async with get_session() as session:
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        job = job_result.scalar_one_or_none()
        if not job:
            raise ValueError(f"Job {job_id} not found")

    # Get profile
    profile_result = await get_active_profile()
    if not profile_result:
        raise ValueError("No active profile — parse your vault first")
    _, profile_data = profile_result

    # Build prompt
    prompt = COVER_LETTER_PROMPT.replace(
        "{profile_json}", json.dumps(profile_data, indent=2)
    ).replace(
        "{jd_text}", job.jd_text[:3000]
    )

    # Generate
    client = OllamaClient()
    try:
        cover_letter_text = await client.generate(prompt=prompt)
        cover_letter_text = cover_letter_text.strip()
    finally:
        await client.close()

    # Generate PDF
    os.makedirs(RESUMES_DIR, exist_ok=True)
    date_str = datetime.now().strftime("%Y%m%d")
    company_slug = job.company.replace(" ", "_").replace("/", "_")[:30]
    title_slug = job.title.replace(" ", "_").replace("/", "_")[:30]
    pdf_filename = f"{company_slug}_{title_slug}_{date_str}_cover_letter.pdf"
    pdf_path = os.path.join(RESUMES_DIR, pdf_filename)

    personal = profile_data.get("personal", {})
    _generate_cover_letter_pdf(cover_letter_text, personal, job, pdf_path)

    # Update resume record in DB
    async with get_session() as session:
        result = await session.execute(
            select(Resume).where(Resume.job_id == job_id)
        )
        resume = result.scalar_one_or_none()
        if resume:
            resume.cover_letter_pdf_path = pdf_path
            resume.cover_letter_text = cover_letter_text
        else:
            resume = Resume(
                job_id=job_id,
                cover_letter_pdf_path=pdf_path,
                cover_letter_text=cover_letter_text,
                generated_at=datetime.utcnow(),
            )
            session.add(resume)

    logger.info("Cover letter generated for job %d", job_id)

    return {
        "job_id": job_id,
        "cover_letter_text": cover_letter_text,
        "cover_letter_pdf_path": pdf_path,
    }


def _generate_cover_letter_pdf(text: str, personal: dict, job, output_path: str):
    """Convert cover letter text to a PDF."""
    esc_name = html.escape(personal.get('name', ''))
    esc_email = html.escape(personal.get('email', ''))
    esc_phone = html.escape(personal.get('phone', ''))
    esc_location = html.escape(personal.get('location', ''))
    esc_company = html.escape(job.company)
    esc_text = html.escape(text)

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600&display=swap');
  body {{ font-family: 'Inter', sans-serif; font-size: 11pt; color: #1a1a1a;
         line-height: 1.6; padding: 1in; max-width: 8.5in; }}
  .header {{ margin-bottom: 24pt; }}
  .name {{ font-size: 14pt; font-weight: 600; }}
  .contact {{ font-size: 9pt; color: #555; margin-top: 4pt; }}
  .date {{ margin: 16pt 0 8pt 0; color: #555; }}
  .recipient {{ margin-bottom: 16pt; }}
  .body {{ white-space: pre-wrap; }}
  .signature {{ margin-top: 24pt; font-weight: 600; }}
</style>
</head>
<body>
  <div class="header">
    <div class="name">{esc_name}</div>
    <div class="contact">{esc_email} | {esc_phone} | {esc_location}</div>
  </div>
  <div class="date">{datetime.now().strftime('%B %d, %Y')}</div>
  <div class="recipient">
    <div>Hiring Manager</div>
    <div>{esc_company}</div>
  </div>
  <div class="body">{esc_text}</div>
  <div class="signature">{esc_name}</div>
</body>
</html>"""

    try:
        from weasyprint import HTML as WeasyprintHTML
        WeasyprintHTML(string=html_content).write_pdf(output_path)
        logger.info("Cover letter PDF saved: %s", output_path)
    except ImportError:
        logger.warning("weasyprint not available — cover letter PDF skipped")
    except Exception as e:
        logger.error("Cover letter PDF generation failed: %s", e)
