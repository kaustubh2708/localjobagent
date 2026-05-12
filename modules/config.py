"""
modules/config.py — YAML configuration loader.

Loads config.yaml from the project root and provides typed access
to all configuration sections.
"""

import os
import yaml
from typing import Any

_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config.yaml"
)

_config: dict[str, Any] | None = None


def load_config(path: str | None = None) -> dict[str, Any]:
    """Load and cache the YAML configuration."""
    global _config
    config_path = path or _CONFIG_PATH

    if not os.path.exists(config_path):
        raise FileNotFoundError(
            f"Config file not found: {config_path}\n"
            f"Copy config.example.yaml → config.yaml and customise it."
        )

    with open(config_path, "r") as f:
        _config = yaml.safe_load(f)

    return _config


def get_config() -> dict[str, Any]:
    """Return the cached config, loading it if necessary."""
    if _config is None:
        return load_config()
    return _config


# ── Convenience accessors ────────────────────────────────────────────

def ollama_cfg() -> dict[str, Any]:
    return get_config().get("ollama", {})


def search_cfg() -> dict[str, Any]:
    return get_config().get("search", {})


def scoring_cfg() -> dict[str, Any]:
    return get_config().get("scoring", {})


def schedule_cfg() -> dict[str, Any]:
    return get_config().get("schedule", {})


def apply_cfg() -> dict[str, Any]:
    return get_config().get("apply", {})


def salary_fallback_cfg() -> dict[str, Any]:
    return get_config().get("salary_fallback", {})


def notification_cfg() -> dict[str, Any]:
    return get_config().get("notifications", {})


def dashboard_cfg() -> dict[str, Any]:
    return get_config().get("dashboard", {})


def sessions_cfg() -> dict[str, Any]:
    return get_config().get("sessions", {})


def active_vault_path() -> str:
    """Return the path to the active resume vault .docx file."""
    vault = get_config().get("active_vault", "vault/resume_vault.docx")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isabs(vault):
        vault = os.path.join(root, vault)
    return vault
