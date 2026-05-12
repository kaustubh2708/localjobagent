"""
ui/tui.py — Textual TUI for job approval gate.

Provides a terminal interface for quick job approvals:
- Table of pending jobs with scores, companies, salary estimates
- Detail view with matched skills, gaps, reasoning, JD excerpt
- Key bindings: [A] Approve, [S] Skip, [B] Bookmark, [J] View full JD
- Batch approve above a score cutoff
"""

import asyncio
import json
import logging
from datetime import datetime

from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical, ScrollableContainer
from textual.widgets import (
    Header, Footer, DataTable, Static, Button, Label,
    TextArea, RichLog
)
from textual.binding import Binding
from textual.screen import ModalScreen
from textual import on

from sqlalchemy import select
from db.models import Job, Score, Decision, SalaryEstimate
from db.session import get_session, init_db

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# Job Detail Modal
# ═══════════════════════════════════════════════════════════════════════

class JobDetailScreen(ModalScreen):
    """Modal screen showing full job details."""

    BINDINGS = [
        Binding("a", "approve", "Approve"),
        Binding("s", "skip", "Skip"),
        Binding("b", "bookmark", "Bookmark"),
        Binding("escape", "dismiss", "Close"),
    ]

    def __init__(self, job_data: dict):
        super().__init__()
        self.job_data = job_data

    def compose(self) -> ComposeResult:
        d = self.job_data
        with ScrollableContainer(id="detail-container"):
            yield Label(f"[bold]{d.get('title', '')}[/bold]", id="detail-title")
            yield Label(f"🏢 {d.get('company', '')}  |  📍 {d.get('location', '')}")
            yield Label(f"🏷 {d.get('platform', '')}  |  Score: {d.get('llm_score', 0)}/100")
            yield Label(f"Seniority: {d.get('seniority', '')}  |  Confidence: {d.get('confidence', '')}")
            yield Label("")

            if d.get("matched_skills"):
                yield Label(f"[green]✓ Matched Skills:[/green] {', '.join(d['matched_skills'])}")
            if d.get("gaps"):
                yield Label(f"[yellow]⚠ Gaps:[/yellow] {', '.join(d['gaps'])}")
            if d.get("reasoning"):
                yield Label(f"\n[italic]{d['reasoning']}[/italic]")

            salary_low = d.get("salary_low")
            salary_high = d.get("salary_high")
            if salary_low and salary_high:
                yield Label(f"\n💰 Salary: ₹{salary_low:,} – ₹{salary_high:,} ({d.get('salary_source', '')})")

            yield Label("\n─── Job Description ───", id="jd-header")
            jd_text = d.get("jd_text", "No JD available")
            yield TextArea(jd_text[:3000], read_only=True, id="jd-text")

            with Horizontal(id="action-buttons"):
                yield Button("✓ Approve [A]", variant="success", id="btn-approve")
                yield Button("✗ Skip [S]", variant="error", id="btn-skip")
                yield Button("★ Bookmark [B]", variant="warning", id="btn-bookmark")

    async def _make_decision(self, decision: str):
        job_id = self.job_data.get("job_id")
        async with get_session() as session:
            existing = await session.execute(
                select(Decision).where(Decision.job_id == job_id)
            )
            if existing.scalar_one_or_none():
                return  # Already decided
            session.add(Decision(
                job_id=job_id,
                decision=decision,
                decided_at=datetime.utcnow(),
            ))
        self.dismiss(decision)

    async def action_approve(self):
        await self._make_decision("approved")

    async def action_skip(self):
        await self._make_decision("skipped")

    async def action_bookmark(self):
        await self._make_decision("bookmarked")

    @on(Button.Pressed, "#btn-approve")
    async def on_approve(self):
        await self.action_approve()

    @on(Button.Pressed, "#btn-skip")
    async def on_skip(self):
        await self.action_skip()

    @on(Button.Pressed, "#btn-bookmark")
    async def on_bookmark(self):
        await self.action_bookmark()


# ═══════════════════════════════════════════════════════════════════════
# Main TUI App
# ═══════════════════════════════════════════════════════════════════════

class LocalJobAgentTUI(App):
    """Terminal UI for LocalJobAgent — approval gate."""

    CSS = """
    Screen {
        background: $surface;
    }
    #main-container {
        height: 100%;
    }
    #stats-bar {
        height: 3;
        padding: 0 2;
        background: $accent;
        color: $text;
    }
    DataTable {
        height: 1fr;
    }
    #detail-container {
        background: $surface;
        border: thick $accent;
        padding: 2;
        margin: 2 4;
        max-height: 80%;
        max-width: 90%;
    }
    #jd-text {
        height: 20;
        margin-top: 1;
    }
    #action-buttons {
        margin-top: 2;
        height: 3;
    }
    Button {
        margin: 0 1;
    }
    """

    TITLE = "LocalJobAgent"
    SUB_TITLE = "Job Approval Gate"

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("enter", "view_detail", "View Details"),
    ]

    def __init__(self):
        super().__init__()
        self.jobs_data: list[dict] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="main-container"):
            yield Static("Loading...", id="stats-bar")
            yield DataTable(id="jobs-table")
        yield Footer()

    async def on_mount(self):
        await init_db()
        table = self.query_one("#jobs-table", DataTable)
        table.add_columns(
            "ID", "Company", "Title", "Score", "Seniority",
            "Salary", "Platform", "Confidence"
        )
        table.cursor_type = "row"
        await self._load_jobs()

    async def _load_jobs(self):
        """Load pending jobs from DB."""
        async with get_session() as session:
            result = await session.execute(
                select(Job, Score)
                .join(Score, Job.id == Score.job_id)
                .outerjoin(Decision, Job.id == Decision.job_id)
                .where(Decision.id.is_(None))
                .where(Score.llm_score >= 50)  # Show more in TUI
                .order_by(Score.llm_score.desc())
            )
            rows = result.all()

        self.jobs_data = []
        for job, score in rows:
            # Get salary
            async with get_session() as session:
                sal_result = await session.execute(
                    select(SalaryEstimate).where(SalaryEstimate.job_id == job.id)
                )
                salary = sal_result.scalar_one_or_none()

            salary_str = "N/A"
            salary_low = None
            salary_high = None
            salary_source = ""
            if salary and salary.estimate_low and salary.estimate_high:
                salary_str = f"₹{salary.estimate_low // 100000}L–{salary.estimate_high // 100000}L"
                salary_low = salary.estimate_low
                salary_high = salary.estimate_high
                salary_source = salary.source or ""

            confidence_indicator = {
                "high": "🟢",
                "medium": "🟡",
                "low": "🔴"
            }.get(score.confidence, "⚪")

            self.jobs_data.append({
                "job_id": job.id,
                "title": job.title,
                "company": job.company,
                "location": job.location or "",
                "platform": job.platform,
                "url": job.url or "",
                "jd_text": job.jd_text or "",
                "llm_score": score.llm_score,
                "embedding_similarity": score.embedding_similarity,
                "matched_skills": json.loads(score.matched_skills or "[]"),
                "gaps": json.loads(score.gaps or "[]"),
                "seniority": score.seniority_match or "",
                "reasoning": score.reasoning or "",
                "confidence": score.confidence or "",
                "needs_review": score.needs_human_review,
                "salary_str": salary_str,
                "salary_low": salary_low,
                "salary_high": salary_high,
                "salary_source": salary_source,
            })

        # Update table
        table = self.query_one("#jobs-table", DataTable)
        table.clear()
        for d in self.jobs_data:
            confidence_icon = {"high": "🟢", "medium": "🟡", "low": "🔴"}.get(
                d["confidence"], "⚪"
            )
            review_flag = " ⚠" if d["needs_review"] else ""
            table.add_row(
                str(d["job_id"]),
                d["company"][:25],
                d["title"][:30],
                str(d["llm_score"]),
                d["seniority"],
                d["salary_str"],
                d["platform"],
                f"{confidence_icon}{review_flag}",
            )

        # Update stats
        stats = self.query_one("#stats-bar", Static)
        stats.update(
            f" 📋 {len(self.jobs_data)} pending jobs  |  "
            f"Press [Enter] to view details  |  "
            f"[R] Refresh  |  [Q] Quit"
        )

    async def action_refresh(self):
        await self._load_jobs()

    async def action_view_detail(self):
        table = self.query_one("#jobs-table", DataTable)
        row_idx = table.cursor_row
        if row_idx is not None and 0 <= row_idx < len(self.jobs_data):
            job_data = self.jobs_data[row_idx]
            result = await self.push_screen_wait(JobDetailScreen(job_data))
            if result:
                await self._load_jobs()  # Refresh after decision


def run_tui():
    """Launch the Textual TUI."""
    app = LocalJobAgentTUI()
    app.run()
