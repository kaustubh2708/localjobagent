"""
tests/test_deduplicator.py — Unit tests for the deduplication module.
"""

import pytest
from modules.deduplicator import normalise_jd, hash_jd


class TestNormaliseJD:
    def test_strips_html(self):
        raw = "<p>Hello <b>World</b></p>"
        result = normalise_jd(raw)
        assert "<" not in result
        assert ">" not in result

    def test_lowercases(self):
        result = normalise_jd("HELLO World")
        assert result == "helloworld"

    def test_strips_whitespace(self):
        result = normalise_jd("  hello   world  \n  foo  ")
        assert result == "helloworldfoo"

    def test_consistent_output(self):
        text1 = "  Backend  Engineer  at  Company  "
        text2 = "backend engineer at company"
        assert normalise_jd(text1) == normalise_jd(text2)

    def test_html_tags_stripped(self):
        text = '<div class="job-desc"><p>Looking for a <strong>Python</strong> developer</p></div>'
        result = normalise_jd(text)
        assert "div" not in result
        assert "python" in result


class TestHashJD:
    def test_same_content_same_hash(self):
        text = "We are looking for a backend engineer with Python experience"
        h1 = hash_jd(text)
        h2 = hash_jd(text)
        assert h1 == h2

    def test_whitespace_invariant(self):
        text1 = "Looking for   an   engineer"
        text2 = "Looking for an engineer"
        assert hash_jd(text1) == hash_jd(text2)

    def test_case_invariant(self):
        text1 = "Backend Engineer Python"
        text2 = "backend engineer python"
        assert hash_jd(text1) == hash_jd(text2)

    def test_different_content_different_hash(self):
        h1 = hash_jd("Backend Engineer")
        h2 = hash_jd("Frontend Engineer")
        assert h1 != h2

    def test_returns_hex_string(self):
        result = hash_jd("test")
        assert isinstance(result, str)
        assert len(result) == 64  # SHA-256 hex digest length
