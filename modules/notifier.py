"""
modules/notifier.py — Notification System.

Cross-platform desktop notifications via plyer.
Optional SMTP email notifications.
"""

import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from modules.config import notification_cfg

logger = logging.getLogger(__name__)


def _send_desktop_notification(title: str, message: str):
    """Send a cross-platform desktop notification via plyer."""
    try:
        from plyer import notification
        notification.notify(
            title=title,
            message=message[:256],  # Some platforms limit length
            app_name="LocalJobAgent",
            timeout=10,
        )
    except ImportError:
        logger.warning("plyer not installed — desktop notification skipped")
    except Exception as e:
        logger.warning("Desktop notification failed: %s", e)


def _send_email_notification(subject: str, body: str):
    """Send email notification via SMTP (if configured)."""
    cfg = notification_cfg()
    email_cfg = cfg.get("email", {})

    if not email_cfg.get("enabled", False):
        return

    try:
        msg = MIMEMultipart()
        msg["From"] = email_cfg["from_address"]
        msg["To"] = email_cfg["to_address"]
        msg["Subject"] = f"[LocalJobAgent] {subject}"
        msg.attach(MIMEText(body, "plain"))

        with smtplib.SMTP(email_cfg["smtp_host"], email_cfg.get("smtp_port", 587)) as server:
            server.starttls()
            server.login(email_cfg["from_address"], email_cfg["password"])
            server.send_message(msg)

        logger.info("Email notification sent: %s", subject)

    except Exception as e:
        logger.warning("Email notification failed: %s", e)


def notify(title: str, message: str):
    """Send notifications through all configured channels."""
    cfg = notification_cfg()

    if cfg.get("desktop", True):
        _send_desktop_notification(title, message)

    if cfg.get("email", {}).get("enabled", False):
        _send_email_notification(title, message)


def notify_new_jobs(jobs: list[dict]):
    """Notify about new high-scoring jobs pending review."""
    if not jobs:
        return

    count = len(jobs)
    best = max(jobs, key=lambda j: j.get("llm_score", 0))

    title = f"{count} new job{'s' if count > 1 else ''} found"
    message = (
        f"{count} new jobs matching your profile — "
        f"highest score: {best.get('llm_score', 0)} "
        f"({best.get('company', '?')}, {best.get('title', '?')})"
    )

    notify(title, message)


def notify_application_result(job_title: str, company: str, status: str):
    """Notify about an application result."""
    if status == "applied":
        title = "Application submitted!"
        message = f"Successfully applied to {job_title} at {company}"
    elif status == "failed":
        title = "Application failed"
        message = f"Failed to apply to {job_title} at {company} — needs manual review"
    else:
        title = f"Application: {status}"
        message = f"{job_title} at {company}: {status}"

    notify(title, message)


def notify_skill_gap_summary(gaps: list[dict]):
    """Send weekly skill gap summary notification."""
    if not gaps:
        return

    top_5 = gaps[:5]
    skills = ", ".join(g["skill"] for g in top_5)
    title = "Weekly Skill Gap Report"
    message = f"Most common gaps: {skills} — check the dashboard for details"

    notify(title, message)
