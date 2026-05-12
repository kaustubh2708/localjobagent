"""
modules/classifier.py — Role-Type Classifier.

Classifies a JD into a role type using Ollama, then maps it
to the user's role_notes section for targeted resume tailoring.
"""

import logging
from modules.ollama_client import OllamaClient

logger = logging.getLogger(__name__)

VALID_ROLE_TYPES = [
    "frontend", "backend", "fullstack", "ml-engineer", "data-engineer",
    "devops", "product", "mobile", "security", "founding-engineer", "other"
]

CLASSIFIER_PROMPT = """You are a job role classifier. Given the job description below,
classify it into EXACTLY ONE of these role types:
{role_types}

Return ONLY the role type string — nothing else. No explanation, no punctuation.

Job description:
{jd_text}"""


async def classify_role(jd_text: str) -> str:
    """
    Classify a JD into one of the predefined role types.

    Returns:
        Role type string (e.g. "backend", "ml-engineer", "fullstack")
    """
    prompt = CLASSIFIER_PROMPT.replace(
        "{role_types}", ", ".join(VALID_ROLE_TYPES)
    ).replace(
        "{jd_text}", jd_text[:3000]  # Truncate very long JDs
    )

    client = OllamaClient()
    try:
        response = await client.generate(prompt=prompt)
        role_type = response.strip().lower().strip('"\'., ')

        # Validate
        if role_type in VALID_ROLE_TYPES:
            logger.info("Classified role type: %s", role_type)
            return role_type

        # Fuzzy match — check if the response contains a valid type
        for valid in VALID_ROLE_TYPES:
            if valid in role_type:
                logger.info("Fuzzy-matched role type: %s (raw: %s)",
                            valid, role_type)
                return valid

        logger.warning("Unknown role type '%s' — defaulting to 'other'",
                        role_type)
        return "other"

    finally:
        await client.close()


def get_role_notes(profile_data: dict, role_type: str) -> tuple[list[str], list[str]]:
    """
    Extract emphasise/deemphasise notes from profile for the given role type.

    Returns:
        (emphasise_list, deemphasise_list)
    """
    role_notes = profile_data.get("role_notes", {})

    # Map role types to possible keys in the vault
    role_key_map = {
        "backend": ["backend", "back-end", "server"],
        "frontend": ["frontend", "front-end", "ui"],
        "fullstack": ["fullstack", "full-stack", "full stack"],
        "ml-engineer": ["ml", "machine-learning", "ai", "ml-engineer"],
        "data-engineer": ["data", "data-engineer", "data engineer"],
        "devops": ["devops", "infrastructure", "sre", "platform"],
        "product": ["product", "pm"],
        "mobile": ["mobile", "android", "ios"],
        "security": ["security", "appsec", "infosec"],
        "founding-engineer": ["founding", "founding-engineer", "startup"],
    }

    possible_keys = role_key_map.get(role_type, [role_type])

    for key in possible_keys:
        if key in role_notes:
            notes = role_notes[key]
            return (
                notes.get("emphasise", []),
                notes.get("deemphasise", [])
            )

    return [], []
