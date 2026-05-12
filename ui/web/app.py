"""
ui/web/app.py — FastAPI Web Dashboard for LocalJobAgent.

Routes:
  /            — Overview stats (jobs found, applied, pending, response rate)
  /jobs        — All jobs with filters (platform, score, status, role type)
  /jobs/{id}   — Job detail with score breakdown, salary, approve/skip buttons
  /applications — Applied jobs with status tracking
  /skill-gaps  — Aggregated gap report
  /resumes/{job_id} — View or download tailored resume
  /api/*       — JSON API endpoints for HTMX interactions
"""

import json
import logging
import os
from datetime import datetime, timedelta

from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, func

from db.models import (
    Job, Score, Decision, SalaryEstimate, Resume, Application,
    SkillGap, Profile
)
from db.session import get_session, init_db

logger = logging.getLogger(__name__)

# ── Paths ─────────────────────────────────────────────────────────────
_WEB_DIR = os.path.dirname(os.path.abspath(__file__))
_TEMPLATES_DIR = os.path.join(_WEB_DIR, "templates")
_STATIC_DIR = os.path.join(_WEB_DIR, "static")

# Ensure directories exist
os.makedirs(_TEMPLATES_DIR, exist_ok=True)
os.makedirs(_STATIC_DIR, exist_ok=True)

app = FastAPI(title="LocalJobAgent Dashboard", version="1.0.0")

# Mount static files
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

# Templates
templates = Jinja2Templates(directory=_TEMPLATES_DIR)


# ── Startup ───────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    await init_db()


# ── Template Filters ──────────────────────────────────────────────────

def format_salary(value):
    if value and value > 0:
        if value >= 100000:
            return f"₹{value / 100000:.1f}L"
        return f"₹{value:,}"
    return "N/A"


def format_datetime(value):
    if value:
        if isinstance(value, str):
            return value[:16]
        return value.strftime("%Y-%m-%d %H:%M")
    return "N/A"


templates.env.filters["format_salary"] = format_salary
templates.env.filters["format_datetime"] = format_datetime


# ═══════════════════════════════════════════════════════════════════════
# Overview Dashboard
# ═══════════════════════════════════════════════════════════════════════

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    """Main overview dashboard."""
    today = datetime.utcnow().date()

    async with get_session() as session:
        # Jobs found today
        jobs_today = await session.execute(
            select(func.count(Job.id)).where(
                func.date(Job.scraped_at) == today
            )
        )
        jobs_today_count = jobs_today.scalar() or 0

        # Total jobs
        total_jobs = await session.execute(select(func.count(Job.id)))
        total_jobs_count = total_jobs.scalar() or 0

        # Pending review
        pending = await session.execute(
            select(func.count(Job.id))
            .join(Score, Job.id == Score.job_id)
            .outerjoin(Decision, Job.id == Decision.job_id)
            .where(Decision.id.is_(None))
            .where(Score.llm_score >= 70)
        )
        pending_count = pending.scalar() or 0

        # Applied
        applied = await session.execute(
            select(func.count(Application.id))
            .where(Application.status == "applied")
        )
        applied_count = applied.scalar() or 0

        # Interviewing
        interviewing = await session.execute(
            select(func.count(Application.id))
            .where(Application.status == "interviewing")
        )
        interviewing_count = interviewing.scalar() or 0

        # Rejected / ghosted
        rejected = await session.execute(
            select(func.count(Application.id))
            .where(Application.status.in_(["rejected", "ghosted"]))
        )
        rejected_count = rejected.scalar() or 0

        # Response rate
        response_rate = 0
        if applied_count > 0:
            responses = interviewing_count + rejected_count
            response_rate = round(responses / applied_count * 100, 1)

        # Recent high-scoring jobs
        recent = await session.execute(
            select(Job, Score)
            .join(Score, Job.id == Score.job_id)
            .where(Score.llm_score >= 70)
            .order_by(Score.scored_at.desc())
            .limit(5)
        )
        recent_jobs = [
            {"title": j.title, "company": j.company, "score": s.llm_score,
             "platform": j.platform, "id": j.id}
            for j, s in recent.all()
        ]

    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "page_title": "Dashboard",
        "stats": {
            "jobs_today": jobs_today_count,
            "total_jobs": total_jobs_count,
            "pending_review": pending_count,
            "applied": applied_count,
            "interviewing": interviewing_count,
            "rejected": rejected_count,
            "response_rate": response_rate,
        },
        "recent_jobs": recent_jobs,
    })


# ═══════════════════════════════════════════════════════════════════════
# Jobs List
# ═══════════════════════════════════════════════════════════════════════

@app.get("/jobs", response_class=HTMLResponse)
async def jobs_list(request: Request, platform: str = "",
                    min_score: int = 0, status: str = "",
                    role_type: str = ""):
    """All jobs with filtering."""
    async with get_session() as session:
        query = (
            select(Job, Score, Decision, SalaryEstimate)
            .outerjoin(Score, Job.id == Score.job_id)
            .outerjoin(Decision, Job.id == Decision.job_id)
            .outerjoin(SalaryEstimate, Job.id == SalaryEstimate.job_id)
        )

        if platform:
            query = query.where(Job.platform == platform)
        if min_score > 0:
            query = query.where(Score.llm_score >= min_score)
        if role_type:
            query = query.where(Score.role_type_detected == role_type)

        query = query.order_by(Score.llm_score.desc().nullslast())
        result = await session.execute(query)
        rows = result.all()

    jobs = []
    for job, score, decision, salary in rows:
        if status:
            dec = decision.decision if decision else "pending"
            if dec != status:
                continue

        jobs.append({
            "id": job.id,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "platform": job.platform,
            "score": score.llm_score if score else None,
            "role_type": score.role_type_detected if score else None,
            "seniority": score.seniority_match if score else None,
            "confidence": score.confidence if score else None,
            "needs_review": score.needs_human_review if score else False,
            "decision": decision.decision if decision else "pending",
            "salary_low": salary.estimate_low if salary else None,
            "salary_high": salary.estimate_high if salary else None,
            "salary_source": salary.source if salary else None,
            "scraped_at": job.scraped_at,
        })

    return templates.TemplateResponse("jobs.html", {
        "request": request,
        "page_title": "Jobs",
        "jobs": jobs,
        "filters": {
            "platform": platform,
            "min_score": min_score,
            "status": status,
            "role_type": role_type,
        },
    })


# ═══════════════════════════════════════════════════════════════════════
# Job Detail
# ═══════════════════════════════════════════════════════════════════════

@app.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_detail(request: Request, job_id: int):
    """Single job detail page."""
    async with get_session() as session:
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        job = job_result.scalar_one_or_none()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")

        score_result = await session.execute(
            select(Score).where(Score.job_id == job_id)
        )
        score = score_result.scalar_one_or_none()

        decision_result = await session.execute(
            select(Decision).where(Decision.job_id == job_id)
        )
        decision = decision_result.scalar_one_or_none()

        salary_result = await session.execute(
            select(SalaryEstimate).where(SalaryEstimate.job_id == job_id)
        )
        salary = salary_result.scalar_one_or_none()

        resume_result = await session.execute(
            select(Resume).where(Resume.job_id == job_id)
        )
        resume = resume_result.scalar_one_or_none()

    return templates.TemplateResponse("job_detail.html", {
        "request": request,
        "page_title": f"{job.title} at {job.company}",
        "job": job,
        "score": score,
        "decision": decision,
        "salary": salary,
        "resume": resume,
        "matched_skills": json.loads(score.matched_skills) if score and score.matched_skills else [],
        "gaps": json.loads(score.gaps) if score and score.gaps else [],
    })


# ═══════════════════════════════════════════════════════════════════════
# Job Actions (HTMX)
# ═══════════════════════════════════════════════════════════════════════

@app.post("/api/jobs/{job_id}/decide")
async def decide_job(job_id: int, decision: str = Form(...)):
    """Approve, skip, or bookmark a job."""
    if decision not in ("approved", "skipped", "bookmarked"):
        raise HTTPException(status_code=400, detail="Invalid decision")

    async with get_session() as session:
        # Check if already decided
        existing = await session.execute(
            select(Decision).where(Decision.job_id == job_id)
        )
        if existing.scalar_one_or_none():
            return JSONResponse({"status": "already_decided"})

        session.add(Decision(
            job_id=job_id,
            decision=decision,
            decided_at=datetime.utcnow(),
        ))

    # If approved, trigger resume tailoring
    if decision == "approved":
        try:
            from modules.tailorer import tailor_resume
            await tailor_resume(job_id)

            # Check if cover letter needed
            async with get_session() as session:
                job_result = await session.execute(select(Job).where(Job.id == job_id))
                job = job_result.scalar_one_or_none()
                if job and job.requires_cover_letter:
                    from modules.cover_letter import generate_cover_letter
                    await generate_cover_letter(job_id)
        except Exception as e:
            logger.error("Post-approval processing failed for job %d: %s",
                         job_id, e)

    return RedirectResponse(url=f"/jobs/{job_id}", status_code=303)


# ═══════════════════════════════════════════════════════════════════════
# Applications
# ═══════════════════════════════════════════════════════════════════════

@app.get("/applications", response_class=HTMLResponse)
async def applications_list(request: Request):
    """All applications with status tracking."""
    async with get_session() as session:
        result = await session.execute(
            select(Application, Job)
            .join(Job, Application.job_id == Job.id)
            .order_by(Application.applied_at.desc().nullslast())
        )
        rows = result.all()

    apps = []
    for app_record, job in rows:
        apps.append({
            "id": app_record.id,
            "job_id": job.id,
            "title": job.title,
            "company": job.company,
            "platform": job.platform,
            "applied_at": app_record.applied_at,
            "status": app_record.status,
            "notes": app_record.notes,
        })

    return templates.TemplateResponse("applications.html", {
        "request": request,
        "page_title": "Applications",
        "applications": apps,
    })


@app.post("/api/applications/{app_id}/status")
async def update_application_status(app_id: int, status: str = Form(...)):
    """Update application status (interviewing, rejected, ghosted)."""
    valid = ["applied", "interviewing", "rejected", "ghosted", "failed"]
    if status not in valid:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {valid}")

    async with get_session() as session:
        result = await session.execute(
            select(Application).where(Application.id == app_id)
        )
        app_record = result.scalar_one_or_none()
        if not app_record:
            raise HTTPException(status_code=404, detail="Application not found")
        app_record.status = status

    return RedirectResponse(url="/applications", status_code=303)


# ═══════════════════════════════════════════════════════════════════════
# Skill Gaps
# ═══════════════════════════════════════════════════════════════════════

@app.get("/skill-gaps", response_class=HTMLResponse)
async def skill_gaps(request: Request):
    """Aggregated skill gap report."""
    async with get_session() as session:
        result = await session.execute(
            select(SkillGap)
            .order_by(SkillGap.frequency.desc())
            .limit(50)
        )
        gaps = result.scalars().all()

    gap_data = [
        {
            "skill": g.skill,
            "frequency": g.frequency,
            "last_seen": g.last_seen,
        }
        for g in gaps
    ]

    return templates.TemplateResponse("skill_gaps.html", {
        "request": request,
        "page_title": "Skill Gaps",
        "gaps": gap_data,
    })


# ═══════════════════════════════════════════════════════════════════════
# Resumes
# ═══════════════════════════════════════════════════════════════════════

@app.get("/resumes/{job_id}")
async def view_resume(job_id: int):
    """Download the tailored resume PDF for a job."""
    async with get_session() as session:
        result = await session.execute(
            select(Resume).where(Resume.job_id == job_id)
        )
        resume = result.scalar_one_or_none()

    if not resume or not resume.pdf_path:
        raise HTTPException(status_code=404, detail="Resume not found")

    if not os.path.exists(resume.pdf_path):
        raise HTTPException(status_code=404, detail="Resume file not found on disk")

    return FileResponse(
        resume.pdf_path,
        media_type="application/pdf",
        filename=os.path.basename(resume.pdf_path),
    )
