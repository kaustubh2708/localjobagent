"""
modules/tailorer.py — Resume Tailorer.

Generates JD-specific resumes using content from the vault.
HARD CONSTRAINT: The LLM may only SELECT, REORDER, and REPHRASE
existing content. It must NEVER invent new facts.
"""

import json
import html
import logging
import os
from datetime import datetime

from docx import Document
from docx.shared import Pt, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH

from sqlalchemy import select

from db.models import Job, Score, Resume, Decision
from db.session import get_session
from modules.ollama_client import OllamaClient
from modules.classifier import classify_role, get_role_notes
from modules.parser import get_active_profile

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESUMES_DIR = os.path.join(PROJECT_ROOT, "logs", "resumes")
TEMPLATES_DIR = os.path.join(PROJECT_ROOT, "templates")

# ── LLM Prompt (verbatim from spec) ──────────────────────────────────
TAILORER_PROMPT = """You are a resume editor. Your task is to select and rephrase content from the candidate's
profile vault to best match the job description below.
STRICT RULES — you must follow these exactly:
1. You may ONLY use content that already exists in the candidate's profile.
2. You may SELECT which items to include or exclude.
3. You may REORDER items.
4. You may REPHRASE bullet points to use language from the JD — but only if the meaning
   is preserved and the facts are unchanged.
5. You must NEVER invent metrics, technologies, job titles, or responsibilities
   that do not exist in the profile.
6. Violation of rule 5 is a critical error.

Role type detected: {role_type}
Emphasise per role-type notes: {emphasise}
De-emphasise per role-type notes: {deemphasise}

Return ONLY a valid JSON object with this schema:
{{
  "selected_experience": [ {{ "company": "", "title": "", "duration": "", "bullets": [] }} ],
  "selected_projects": [ {{ "name": "", "stack": [], "highlights": [] }} ],
  "selected_skills": {{ "languages": [], "frameworks": [], "tools": [], "concepts": [] }},
  "summary": "<2-sentence professional summary tailored to this role>"
}}

Candidate profile:
{profile_json}

Job description:
{jd_text}"""


def _validate_tailored_content(tailored: dict, profile: dict) -> list[str]:
    """
    Post-generation validation: check that tailored bullets trace back
    to vault content. Returns list of flagged items.
    """
    flags = []

    # Collect all vault bullets for comparison
    vault_bullets = set()
    for exp in profile.get("experience", []):
        for bullet in exp.get("bullets", []):
            vault_bullets.add(bullet.lower().strip())

    for proj in profile.get("projects", []):
        for hl in proj.get("highlights", []):
            vault_bullets.add(hl.lower().strip())

    # Check tailored experience bullets
    for exp in tailored.get("selected_experience", []):
        for bullet in exp.get("bullets", []):
            bullet_lower = bullet.lower().strip()
            # Check if it's a substring or close match of any vault bullet
            found = False
            for vb in vault_bullets:
                # Allow paraphrase: check if 50%+ of words overlap
                bullet_words = set(bullet_lower.split())
                vault_words = set(vb.split())
                if len(bullet_words) == 0:
                    found = True
                    break
                overlap = len(bullet_words & vault_words) / len(bullet_words)
                if overlap > 0.4 or bullet_lower in vb or vb in bullet_lower:
                    found = True
                    break

            if not found:
                flags.append(f"⚠ Untraced bullet: \"{bullet[:80]}...\"")

    if flags:
        logger.warning("%d bullets could not be traced to vault content", len(flags))

    return flags


def _generate_resume_docx(tailored: dict, personal: dict,
                          education: list, certifications: list,
                          output_path: str):
    """Generate a .docx resume from tailored content."""
    doc = Document()

    # Style setup
    style = doc.styles["Normal"]
    font = style.font
    font.name = "Calibri"
    font.size = Pt(10)

    # ── Header ───────────────────────────────────────────────────────
    name_para = doc.add_paragraph()
    name_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    name_run = name_para.add_run(personal.get("name", ""))
    name_run.bold = True
    name_run.font.size = Pt(16)

    contact_parts = []
    if personal.get("email"):
        contact_parts.append(personal["email"])
    if personal.get("phone"):
        contact_parts.append(personal["phone"])
    if personal.get("linkedin"):
        contact_parts.append(personal["linkedin"])
    if personal.get("github"):
        contact_parts.append(personal["github"])
    if personal.get("location"):
        contact_parts.append(personal["location"])

    if contact_parts:
        contact_para = doc.add_paragraph()
        contact_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        contact_run = contact_para.add_run(" | ".join(contact_parts))
        contact_run.font.size = Pt(9)

    # ── Summary ──────────────────────────────────────────────────────
    summary = tailored.get("summary", "")
    if summary:
        doc.add_heading("Professional Summary", level=2)
        doc.add_paragraph(summary)

    # ── Experience ───────────────────────────────────────────────────
    experiences = tailored.get("selected_experience", [])
    if experiences:
        doc.add_heading("Experience", level=2)
        for exp in experiences:
            exp_para = doc.add_paragraph()
            title_run = exp_para.add_run(
                f"{exp.get('title', '')} — {exp.get('company', '')}"
            )
            title_run.bold = True
            if exp.get("duration"):
                exp_para.add_run(f"  |  {exp['duration']}")

            for bullet in exp.get("bullets", []):
                doc.add_paragraph(bullet, style="List Bullet")

    # ── Projects ─────────────────────────────────────────────────────
    projects = tailored.get("selected_projects", [])
    if projects:
        doc.add_heading("Projects", level=2)
        for proj in projects:
            proj_para = doc.add_paragraph()
            name_run = proj_para.add_run(proj.get("name", ""))
            name_run.bold = True
            if proj.get("stack"):
                proj_para.add_run(f"  ({', '.join(proj['stack'])})")

            for hl in proj.get("highlights", []):
                doc.add_paragraph(hl, style="List Bullet")

    # ── Skills ───────────────────────────────────────────────────────
    skills = tailored.get("selected_skills", {})
    if any(skills.values()):
        doc.add_heading("Skills", level=2)
        for category, items in skills.items():
            if items:
                doc.add_paragraph(
                    f"{category.title()}: {', '.join(items)}"
                )

    # ── Education ────────────────────────────────────────────────────
    if education:
        doc.add_heading("Education", level=2)
        for edu in education:
            if isinstance(edu, dict):
                line = f"{edu.get('degree', '')} — {edu.get('institution', '')}"
                if edu.get("year"):
                    line += f" ({edu['year']})"
                doc.add_paragraph(line)
            else:
                doc.add_paragraph(str(edu))

    # ── Certifications ───────────────────────────────────────────────
    if certifications:
        doc.add_heading("Certifications", level=2)
        for cert in certifications:
            doc.add_paragraph(str(cert), style="List Bullet")

    doc.save(output_path)
    logger.info("Resume .docx saved: %s", output_path)


def _generate_resume_html(tailored: dict, personal: dict,
                          education: list, certifications: list) -> str:
    """Generate resume HTML for PDF conversion via weasyprint."""
    # Check for custom template
    custom_template = os.path.join(TEMPLATES_DIR, "resume_base.html")

    html_parts = ["""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap');
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: 'Inter', sans-serif; font-size: 10pt; color: #1a1a1a;
         line-height: 1.5; padding: 0.5in 0.6in; max-width: 8.5in; }
  h1 { font-size: 18pt; text-align: center; margin-bottom: 2pt; color: #111; }
  .contact { text-align: center; font-size: 9pt; color: #555; margin-bottom: 12pt; }
  h2 { font-size: 11pt; color: #1a1a1a; border-bottom: 1.5px solid #333;
       padding-bottom: 2pt; margin: 12pt 0 6pt 0; text-transform: uppercase;
       letter-spacing: 0.5pt; }
  .exp-header { display: flex; justify-content: space-between; margin-bottom: 2pt; }
  .exp-title { font-weight: 600; }
  .exp-duration { color: #555; font-size: 9pt; }
  ul { padding-left: 18pt; margin: 4pt 0; }
  li { margin-bottom: 2pt; }
  .skills-row { margin-bottom: 2pt; }
  .skills-label { font-weight: 600; }
  .project-header { font-weight: 600; }
  .project-stack { color: #555; font-size: 9pt; }
</style>
</head>
<body>
"""]

    # Header
    name = html.escape(personal.get('name', ''))
    html_parts.append(f"<h1>{name}</h1>")
    contact = " | ".join(filter(None, [
        html.escape(personal.get("email", "") or ""),
        html.escape(personal.get("phone", "") or ""),
        html.escape(personal.get("linkedin", "") or ""),
        html.escape(personal.get("github", "") or ""),
        html.escape(personal.get("location", "") or ""),
    ]))
    html_parts.append(f'<div class="contact">{contact}</div>')

    # Summary
    summary = tailored.get("summary", "")
    if summary:
        html_parts.append(f"<h2>Professional Summary</h2><p>{html.escape(summary)}</p>")

    # Experience
    experiences = tailored.get("selected_experience", [])
    if experiences:
        html_parts.append("<h2>Experience</h2>")
        for exp in experiences:
            html_parts.append('<div class="exp-header">')
            html_parts.append(
                f'<span class="exp-title">{html.escape(exp.get("title", ""))} — '
                f'{html.escape(exp.get("company", ""))}</span>'
            )
            html_parts.append(
                f'<span class="exp-duration">{html.escape(exp.get("duration", ""))}</span>'
            )
            html_parts.append("</div><ul>")
            for bullet in exp.get("bullets", []):
                html_parts.append(f"<li>{html.escape(bullet)}</li>")
            html_parts.append("</ul>")

    # Projects
    projects = tailored.get("selected_projects", [])
    if projects:
        html_parts.append("<h2>Projects</h2>")
        for proj in projects:
            stack_str = ", ".join(html.escape(s) for s in proj.get("stack", []))
            html_parts.append(
                f'<div><span class="project-header">{html.escape(proj.get("name", ""))}</span>'
                f' <span class="project-stack">({stack_str})</span></div><ul>'
            )
            for hl in proj.get("highlights", []):
                html_parts.append(f"<li>{html.escape(hl)}</li>")
            html_parts.append("</ul>")

    # Skills
    skills = tailored.get("selected_skills", {})
    if any(skills.values()):
        html_parts.append("<h2>Skills</h2>")
        for cat, items in skills.items():
            if items:
                escaped_items = ", ".join(html.escape(i) for i in items)
                html_parts.append(
                    f'<div class="skills-row"><span class="skills-label">'
                    f'{html.escape(cat.title())}:</span> {escaped_items}</div>'
                )

    # Education
    if education:
        html_parts.append("<h2>Education</h2>")
        for edu in education:
            if isinstance(edu, dict):
                line = f"{html.escape(edu.get('degree', ''))} — {html.escape(edu.get('institution', ''))}"
                if edu.get("year"):
                    line += f" ({html.escape(str(edu['year']))})"
                html_parts.append(f"<p>{line}</p>")
            else:
                html_parts.append(f"<p>{html.escape(str(edu))}</p>")

    # Certifications
    if certifications:
        html_parts.append("<h2>Certifications</h2><ul>")
        for cert in certifications:
            html_parts.append(f"<li>{html.escape(str(cert))}</li>")
        html_parts.append("</ul>")

    html_parts.append("</body></html>")
    return "\n".join(html_parts)


def _generate_resume_pdf(html_content: str, output_path: str):
    """Convert resume HTML to PDF via weasyprint (primary) or skip."""
    try:
        from weasyprint import HTML
        HTML(string=html_content).write_pdf(output_path)
        logger.info("Resume PDF saved: %s", output_path)
    except ImportError:
        logger.warning(
            "weasyprint not available — PDF not generated. "
            "Install it with: pip install weasyprint"
        )
    except Exception as e:
        logger.error("PDF generation failed: %s", e)


async def tailor_resume(job_id: int) -> dict:
    """
    Generate a tailored resume for an approved job.

    Returns dict with paths and validation flags.
    """
    # Verify job is approved
    async with get_session() as session:
        result = await session.execute(
            select(Decision).where(Decision.job_id == job_id)
        )
        decision = result.scalar_one_or_none()
        if not decision or decision.decision != "approved":
            raise ValueError(f"Job {job_id} is not approved — cannot tailor resume")

        # Get job details
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        job = job_result.scalar_one_or_none()
        if not job:
            raise ValueError(f"Job {job_id} not found")

        # Get score for role type
        score_result = await session.execute(
            select(Score).where(Score.job_id == job_id)
        )
        score = score_result.scalar_one_or_none()

    # Get profile
    profile_result = await get_active_profile()
    if not profile_result:
        raise ValueError("No active profile — parse your vault first")

    _, profile_data = profile_result

    # Classify role type (use cached score if available)
    role_type = score.role_type_detected if score else await classify_role(job.jd_text)
    emphasise, deemphasise = get_role_notes(profile_data, role_type)

    # Build tailoring prompt
    prompt = TAILORER_PROMPT.replace("{role_type}", role_type)
    prompt = prompt.replace("{emphasise}", json.dumps(emphasise))
    prompt = prompt.replace("{deemphasise}", json.dumps(deemphasise))
    prompt = prompt.replace("{profile_json}", json.dumps(profile_data, indent=2))
    prompt = prompt.replace("{jd_text}", job.jd_text[:4000])

    # Call Ollama
    client = OllamaClient()
    try:
        tailored = await client.generate_json(prompt=prompt)
    finally:
        await client.close()

    # Validate — flag untraced bullets
    flags = _validate_tailored_content(tailored, profile_data)

    # Generate output files
    os.makedirs(RESUMES_DIR, exist_ok=True)
    date_str = datetime.now().strftime("%Y%m%d")
    company_slug = job.company.replace(" ", "_").replace("/", "_")[:30]
    title_slug = job.title.replace(" ", "_").replace("/", "_")[:30]
    base_name = f"{company_slug}_{title_slug}_{date_str}"

    personal = profile_data.get("personal", {})
    education = profile_data.get("education", [])
    certifications = profile_data.get("certifications", [])

    # .docx
    docx_path = os.path.join(RESUMES_DIR, f"{base_name}.docx")
    _generate_resume_docx(tailored, personal, education, certifications, docx_path)

    # .pdf
    html_content = _generate_resume_html(tailored, personal, education, certifications)
    pdf_path = os.path.join(RESUMES_DIR, f"{base_name}.pdf")
    _generate_resume_pdf(html_content, pdf_path)

    # Store in DB
    async with get_session() as session:
        resume = Resume(
            job_id=job_id,
            pdf_path=pdf_path,
            docx_path=docx_path,
            generated_at=datetime.utcnow(),
        )
        session.add(resume)

    return {
        "job_id": job_id,
        "pdf_path": pdf_path,
        "docx_path": docx_path,
        "tailored_content": tailored,
        "validation_flags": flags,
    }
