"""
modules/ollama_client.py — Async client for the local Ollama API.

Handles both LLM chat completions (for scoring, parsing, tailoring)
and embedding generation (for first-pass similarity filtering).
All inference stays local — no cloud calls.
"""

import json
import logging
from typing import Any

import httpx
import numpy as np

from modules.config import ollama_cfg

logger = logging.getLogger(__name__)

# ── Timeouts ──────────────────────────────────────────────────────────
# LLM inference can take a while on local hardware
_GENERATE_TIMEOUT = 300.0   # 5 min for complex generation
_EMBED_TIMEOUT = 60.0       # 1 min for embeddings


class OllamaClient:
    """Async wrapper around the Ollama HTTP API."""

    def __init__(self):
        cfg = ollama_cfg()
        self.base_url = cfg.get("base_url", "http://localhost:11434")
        self.model = cfg.get("model", "mistral")
        self.embedding_model = cfg.get("embedding_model", "nomic-embed-text")
        self._client = httpx.AsyncClient(timeout=_GENERATE_TIMEOUT)

    # ── Chat / Generate ───────────────────────────────────────────────

    async def generate(self, prompt: str, system: str | None = None,
                       model: str | None = None) -> str:
        """
        Send a prompt to Ollama and return the full response text.
        Uses the /api/generate endpoint (single-turn, no history).
        """
        url = f"{self.base_url}/api/generate"
        payload: dict[str, Any] = {
            "model": model or self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.1,       # Low temp for structured output
                "num_predict": 4096,
            }
        }
        if system:
            payload["system"] = system

        logger.debug("Ollama generate → model=%s, prompt_len=%d",
                      payload["model"], len(prompt))

        resp = await self._client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        return data.get("response", "")

    async def generate_json(self, prompt: str, system: str | None = None,
                            model: str | None = None) -> dict[str, Any]:
        """
        Generate and parse a JSON response. Retries once on parse failure
        with a stricter prompt.
        """
        raw = await self.generate(prompt, system=system, model=model)
        raw = raw.strip()

        # Strip markdown fences if the model wraps output
        if raw.startswith("```"):
            lines = raw.split("\n")
            lines = [l for l in lines if not l.strip().startswith("```")]
            raw = "\n".join(lines)

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("JSON parse failed, retrying with stricter prompt")
            retry_prompt = (
                f"The following text was supposed to be valid JSON but is not.\n"
                f"Fix it and return ONLY the corrected JSON. No explanation.\n\n{raw}"
            )
            raw2 = await self.generate(retry_prompt, model=model)
            raw2 = raw2.strip()
            if raw2.startswith("```"):
                lines = raw2.split("\n")
                lines = [l for l in lines if not l.strip().startswith("```")]
                raw2 = "\n".join(lines)
            return json.loads(raw2)

    # ── Embeddings ────────────────────────────────────────────────────

    async def embed(self, text: str) -> np.ndarray:
        """
        Generate an embedding vector for the given text using nomic-embed-text.
        Returns a numpy array.
        """
        url = f"{self.base_url}/api/embed"
        payload = {
            "model": self.embedding_model,
            "input": text,
        }
        resp = await self._client.post(url, json=payload, timeout=_EMBED_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()

        # Ollama returns { "embeddings": [[...]] }
        embeddings = data.get("embeddings", [[]])
        return np.array(embeddings[0], dtype=np.float32)

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        """Embed multiple texts sequentially (Ollama doesn't batch natively)."""
        results = []
        for text in texts:
            vec = await self.embed(text)
            results.append(vec)
        return results

    # ── Utilities ─────────────────────────────────────────────────────

    @staticmethod
    def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        """Compute cosine similarity between two vectors."""
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.dot(a, b) / (norm_a * norm_b))

    async def health_check(self) -> bool:
        """Return True if Ollama is reachable."""
        try:
            resp = await self._client.get(f"{self.base_url}/api/tags", timeout=5.0)
            return resp.status_code == 200
        except Exception:
            return False

    async def close(self):
        await self._client.aclose()
