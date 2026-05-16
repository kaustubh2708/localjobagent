"""
db/models.py — SQLAlchemy ORM models for LocalJobAgent.

All application state lives in SQLite. These models define every table
described in the project spec.
"""

from datetime import datetime, timezone
from sqlalchemy import (
    Column, Integer, Text, Boolean, Float, DateTime,
    ForeignKey, UniqueConstraint, CheckConstraint, create_engine
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class Profile(Base):
    """Parsed user resume vault profiles."""
    __tablename__ = "profiles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vault_filename = Column(Text, nullable=False)
    parsed_json = Column(Text, nullable=False)          # Full JSON blob
    parsed_at = Column(DateTime, default=datetime.now(timezone.utc))
    is_active = Column(Boolean, default=True)

    # Relationships
    jobs = relationship("Job", back_populates="profile")


class Job(Base):
    """Discovered job listings from all platforms."""
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(Text, nullable=False)
    company = Column(Text, nullable=False)
    location = Column(Text)
    platform = Column(Text, nullable=False)             # linkedin | naukri | indeed | wellfound
    url = Column(Text)
    jd_text = Column(Text)
    jd_hash = Column(Text, unique=True, nullable=False) # SHA-256 of normalised JD
    date_posted = Column(Text)
    employment_type = Column(Text)
    requires_cover_letter = Column(Boolean, default=False)
    application_type = Column(Text)                     # linkedin_easy_apply | native_form | email
    scraped_at = Column(DateTime, default=datetime.now(timezone.utc))
    profile_id = Column(Integer, ForeignKey("profiles.id"))

    # Relationships
    profile = relationship("Profile", back_populates="jobs")
    score = relationship("Score", back_populates="job", uselist=False)
    salary_estimate = relationship("SalaryEstimate", back_populates="job", uselist=False)
    decision = relationship("Decision", back_populates="job", uselist=False)
    resume = relationship("Resume", back_populates="job", uselist=False)
    application = relationship("Application", back_populates="job", uselist=False)


class Score(Base):
    """Two-stage match scores for jobs."""
    __tablename__ = "scores"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    embedding_similarity = Column(Float)
    llm_score = Column(Integer)
    matched_skills = Column(Text)      # JSON array string
    gaps = Column(Text)                # JSON array string
    role_type_detected = Column(Text)
    seniority_match = Column(Text)     # good | stretch | overqualified
    reasoning = Column(Text)
    confidence = Column(Text)          # high | medium | low
    needs_human_review = Column(Boolean, default=False)
    scored_at = Column(DateTime, default=datetime.now(timezone.utc))

    job = relationship("Job", back_populates="score")


class SalaryEstimate(Base):
    """Salary intelligence per job."""
    __tablename__ = "salary_estimates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    estimate_low = Column(Integer)
    estimate_high = Column(Integer)
    currency = Column(Text, default="INR")
    source = Column(Text)              # glassdoor | jd_listed | fallback | not_found
    fetched_at = Column(DateTime, default=datetime.now(timezone.utc))

    job = relationship("Job", back_populates="salary_estimate")


class Decision(Base):
    """User approval / skip / bookmark decisions."""
    __tablename__ = "decisions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    decision = Column(Text, nullable=False)   # approved | skipped | bookmarked
    decided_at = Column(DateTime, default=datetime.now(timezone.utc))

    # Safety constraint: decision must be one of the valid choices
    __table_args__ = (
        CheckConstraint(
            "decision IN ('approved', 'skipped', 'bookmarked')",
            name="valid_decision"
        ),
    )

    job = relationship("Job", back_populates="decision")


class Resume(Base):
    """Generated tailored resumes and cover letters."""
    __tablename__ = "resumes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    pdf_path = Column(Text)
    docx_path = Column(Text)
    cover_letter_pdf_path = Column(Text)
    cover_letter_text = Column(Text)
    generated_at = Column(DateTime, default=datetime.now(timezone.utc))

    job = relationship("Job", back_populates="resume")
    application = relationship("Application", back_populates="resume", uselist=False)


class Application(Base):
    """Application tracking and outcomes."""
    __tablename__ = "applications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    resume_id = Column(Integer, ForeignKey("resumes.id"))
    applied_at = Column(DateTime, default=datetime.now(timezone.utc))
    status = Column(Text, default="applied")  # applied | interviewing | rejected | ghosted | failed
    confirmation_screenshot = Column(Text)
    notes = Column(Text)

    __table_args__ = (
        CheckConstraint(
            "status IN ('applied', 'interviewing', 'rejected', 'ghosted', 'failed')",
            name="valid_status"
        ),
    )

    job = relationship("Job", back_populates="application")
    resume = relationship("Resume", back_populates="application")


class SkillGap(Base):
    """Aggregated skill gap tracking from scored jobs."""
    __tablename__ = "skill_gaps"

    id = Column(Integer, primary_key=True, autoincrement=True)
    skill = Column(Text, unique=True, nullable=False)
    frequency = Column(Integer, default=1)
    last_seen = Column(DateTime, default=datetime.now(timezone.utc))


class DedupLog(Base):
    """Deduplication log — tracks duplicate job sightings across platforms."""
    __tablename__ = "dedup_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    jd_hash = Column(Text, nullable=False)
    title = Column(Text)
    company = Column(Text)
    platforms_seen = Column(Text)     # JSON array of platform names
    first_seen = Column(DateTime, default=datetime.now(timezone.utc))
