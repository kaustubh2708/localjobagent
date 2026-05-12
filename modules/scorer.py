"""
modules/scorer.py — Two-Stage Match Scorer.

Stage 1: Fast embedding similarity using nomic-embed-text via Ollama.
Stage 2: Deep LLM scoring (mistral/llama3) for jobs passing the similarity threshold.
Includes confidence flagging for uncertain scores.
"""

import json
import logging
from datetime import datetime

from sqlalchemy import select

from db.models import Job, Score
from db.session import get_session
from modules.ollama_client import OllamaClient
from modules.config import scoring_cfg
from modules.parser import get_active_profile, get_profile_text

logger = logging.getLogger(__name__)

# ── LLM Prompt (verbatim from spec) ──────────────────────────────────
SCORER_PROMPT = """You are a job-fit evaluator. Score this job for the candidate below.
Return ONLY a valid JSON object. No preamble, no explanation, no markdown.
Output schema:
{
  "score": <integer 0-100>,
  "matched_skills": [<strings>],
  "gaps": [<strings>],
  "role_type_detected": <string>,
  "seniority_match": "good" | "stretch" | "overqualified",
  "reasoning": <1-2 sentence string>,
  "confidence": "high" | "medium" | "low"
}

Candidate profile:
{profile_json}

Job description:
{jd_text}"""


async def _get_unscored_jobs() -> list[Job]:
    """Fetch jobs that haven't been scored yet."""
    async with get_session() as session:
        result = await session.execute(
            select(Job)
            .outerjoin(Score, Job.id == Score.job_id)
            .where(Score.id.is_(None))
            .order_by(Job.scraped_at.desc())
        )
        return list(result.scalars().all())


async def score_jobs() -> list[dict]:
    """
    Run the two-stage scoring pipeline on all unscored jobs.

    Stage 1: Embedding cosine similarity (fast filter)
    Stage 2: LLM deep scoring (only for jobs passing threshold)

    Returns list of score results for jobs passing both stages.
    """
    cfg = scoring_cfg()
    embed_threshold = cfg.get("embedding_similarity_threshold", 0.45)
    llm_threshold = cfg.get("llm_score_threshold", 70)

    # Get active profile
    profile_result = await get_active_profile()
    if not profile_result:
        logger.error("No active profile found — parse your vault first")
        return []

    profile_id, profile_data = profile_result
    profile_text = get_profile_text(profile_data)

    # Get unscored jobs
    unscored = await _get_unscored_jobs()
    if not unscored:
        logger.info("No unscored jobs to process")
        return []

    logger.info("Scoring %d unscored jobs", len(unscored))

    client = OllamaClient()
    results: list[dict] = []

    try:
        # Pre-compute profile embedding (cached for the batch)
        profile_embedding = await client.embed(profile_text)

        for job in unscored:
            job_id = job.id
            jd_text = job.jd_text or ""

            if not jd_text.strip():
                logger.debug("Skipping job %d — empty JD", job_id)
                continue

            # ── Stage 1: Embedding similarity ─────────────────────────
            try:
                jd_embedding = await client.embed(jd_text[:2000])  # Truncate long JDs
                similarity = OllamaClient.cosine_similarity(
                    profile_embedding, jd_embedding
                )
            except Exception as e:
                logger.warning("Embedding failed for job %d: %s", job_id, e)
                similarity = 0.0

            if similarity < embed_threshold:
                # Record as filtered out
                async with get_session() as session:
                    score_record = Score(
                        job_id=job_id,
                        embedding_similarity=similarity,
                        llm_score=0,
                        matched_skills="[]",
                        gaps="[]",
                        role_type_detected="filtered",
                        seniority_match="",
                        reasoning=f"Filtered out at Stage 1 (similarity={similarity:.3f} < {embed_threshold})",
                        confidence="n/a",
                        needs_human_review=False,
                        scored_at=datetime.utcnow(),
                    )
                    session.add(score_record)

                logger.debug(
                    "Job %d filtered at Stage 1 (sim=%.3f < %.2f)",
                    job_id, similarity, embed_threshold
                )
                continue

            logger.info(
                "Job %d passed Stage 1 (sim=%.3f) — proceeding to LLM scoring",
                job_id, similarity
            )

            # ── Stage 2: LLM deep scoring ────────────────────────────
            try:
                prompt = SCORER_PROMPT.replace(
                    "{profile_json}", json.dumps(profile_data, indent=2)
                ).replace(
                    "{jd_text}", jd_text[:4000]  # Truncate very long JDs
                )

                score_data = await client.generate_json(prompt=prompt)

                llm_score = int(score_data.get("score", 0))
                matched_skills = score_data.get("matched_skills", [])
                gaps = score_data.get("gaps", [])
                role_type = score_data.get("role_type_detected", "other")
                seniority = score_data.get("seniority_match", "")
                reasoning = score_data.get("reasoning", "")
                confidence = score_data.get("confidence", "medium")

            except Exception as e:
                logger.warning("LLM scoring failed for job %d: %s", job_id, e)
                llm_score = 0
                matched_skills = []
                gaps = []
                role_type = "error"
                seniority = ""
                reasoning = f"LLM scoring failed: {e}"
                confidence = "low"

            needs_review = confidence == "low"

            # Store score record
            async with get_session() as session:
                score_record = Score(
                    job_id=job_id,
                    embedding_similarity=similarity,
                    llm_score=llm_score,
                    matched_skills=json.dumps(matched_skills),
                    gaps=json.dumps(gaps),
                    role_type_detected=role_type,
                    seniority_match=seniority,
                    reasoning=reasoning,
                    confidence=confidence,
                    needs_human_review=needs_review,
                    scored_at=datetime.utcnow(),
                )
                session.add(score_record)

            result = {
                "job_id": job_id,
                "title": job.title,
                "company": job.company,
                "embedding_similarity": similarity,
                "llm_score": llm_score,
                "matched_skills": matched_skills,
                "gaps": gaps,
                "role_type": role_type,
                "seniority": seniority,
                "reasoning": reasoning,
                "confidence": confidence,
                "needs_review": needs_review,
                "above_threshold": llm_score >= llm_threshold,
            }
            results.append(result)

            if llm_score >= llm_threshold:
                logger.info(
                    "✓ Job %d scored %d — %s at %s [%s confidence]",
                    job_id, llm_score, job.title, job.company, confidence
                )
            else:
                logger.info(
                    "✗ Job %d scored %d (below threshold %d) — %s at %s",
                    job_id, llm_score, llm_threshold, job.title, job.company
                )

    finally:
        await client.close()

    above = [r for r in results if r["above_threshold"]]
    logger.info(
        "Scoring complete: %d jobs scored, %d above threshold (%d)",
        len(results), len(above), llm_threshold
    )
    return results


async def get_pending_jobs(min_score: int | None = None) -> list[dict]:
    """
    Fetch scored jobs that haven't been decided on yet (no decision record).
    Returns them sorted by LLM score descending.
    """
    if min_score is None:
        min_score = scoring_cfg().get("llm_score_threshold", 70)

    async with get_session() as session:
        from db.models import Decision
        result = await session.execute(
            select(Job, Score)
            .join(Score, Job.id == Score.job_id)
            .outerjoin(Decision, Job.id == Decision.job_id)
            .where(Decision.id.is_(None))
            .where(Score.llm_score >= min_score)
            .order_by(Score.llm_score.desc())
        )
        rows = result.all()

    pending = []
    for job, score in rows:
        pending.append({
            "job_id": job.id,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "platform": job.platform,
            "url": job.url,
            "jd_text": job.jd_text,
            "llm_score": score.llm_score,
            "embedding_similarity": score.embedding_similarity,
            "matched_skills": json.loads(score.matched_skills or "[]"),
            "gaps": json.loads(score.gaps or "[]"),
            "role_type": score.role_type_detected,
            "seniority": score.seniority_match,
            "reasoning": score.reasoning,
            "confidence": score.confidence,
            "needs_review": score.needs_human_review,
        })

    return pending
