"""
tests/test_tailorer.py — Unit tests for the resume tailorer module.
"""

import pytest
from modules.tailorer import _validate_tailored_content


class TestValidateTailoredContent:
    """Test the post-generation validation that checks tailored content
    traces back to vault content."""

    def setup_method(self):
        self.profile = {
            "experience": [
                {
                    "title": "Backend Engineer",
                    "company": "TechCorp",
                    "bullets": [
                        "Built a distributed caching layer using Redis, reducing API latency by 40%",
                        "Designed and implemented microservices architecture serving 10M+ RPD",
                        "Led migration from monolith to event-driven architecture using Kafka",
                    ],
                    "tags": ["backend"]
                }
            ],
            "projects": [
                {
                    "name": "ML Pipeline",
                    "highlights": [
                        "End-to-end ML pipeline processing 500GB daily data",
                        "Automated model retraining with CI/CD integration",
                    ],
                    "tags": ["ml"]
                }
            ],
        }

    def test_exact_match_passes(self):
        """Bullets that exactly match vault content should not be flagged."""
        tailored = {
            "selected_experience": [
                {
                    "company": "TechCorp",
                    "title": "Backend Engineer",
                    "bullets": [
                        "Built a distributed caching layer using Redis, reducing API latency by 40%",
                    ]
                }
            ],
            "selected_projects": [],
        }
        flags = _validate_tailored_content(tailored, self.profile)
        assert len(flags) == 0

    def test_paraphrase_passes(self):
        """Rephrased bullets with enough word overlap should pass."""
        tailored = {
            "selected_experience": [
                {
                    "company": "TechCorp",
                    "title": "Backend Engineer",
                    "bullets": [
                        "Built distributed caching using Redis to reduce API latency by 40%",
                    ]
                }
            ],
            "selected_projects": [],
        }
        flags = _validate_tailored_content(tailored, self.profile)
        assert len(flags) == 0

    def test_invented_content_flagged(self):
        """Completely invented bullets should be flagged."""
        tailored = {
            "selected_experience": [
                {
                    "company": "TechCorp",
                    "title": "Backend Engineer",
                    "bullets": [
                        "Developed quantum computing algorithms for financial modeling",
                    ]
                }
            ],
            "selected_projects": [],
        }
        flags = _validate_tailored_content(tailored, self.profile)
        assert len(flags) > 0
        assert "Untraced bullet" in flags[0]

    def test_empty_tailored_passes(self):
        """Empty tailored content should not raise errors."""
        tailored = {
            "selected_experience": [],
            "selected_projects": [],
        }
        flags = _validate_tailored_content(tailored, self.profile)
        assert len(flags) == 0

    def test_project_highlights_validated(self):
        """Project highlights should also be traced back to vault."""
        tailored = {
            "selected_experience": [],
            "selected_projects": [
                {
                    "name": "ML Pipeline",
                    "highlights": [
                        "End-to-end ML pipeline processing 500GB daily data",
                    ]
                }
            ],
        }
        flags = _validate_tailored_content(tailored, self.profile)
        assert len(flags) == 0


class TestSalaryExtraction:
    """Test salary extraction from JD text."""

    def test_inr_lpa_format(self):
        from modules.salary import _extract_salary_from_jd
        jd = "CTC: 18-35 LPA"
        result = _extract_salary_from_jd(jd)
        assert result is not None
        low, high, currency = result
        assert low == 1800000
        assert high == 3500000
        assert currency == "INR"

    def test_inr_range_format(self):
        from modules.salary import _extract_salary_from_jd
        jd = "Salary range: ₹18,00,000 - ₹35,00,000 per annum"
        result = _extract_salary_from_jd(jd)
        assert result is not None

    def test_no_salary_returns_none(self):
        from modules.salary import _extract_salary_from_jd
        jd = "We are looking for a Python developer with 5+ years experience"
        result = _extract_salary_from_jd(jd)
        assert result is None
