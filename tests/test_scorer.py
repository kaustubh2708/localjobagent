"""
tests/test_scorer.py — Unit tests for the scorer module.
"""

import numpy as np
import pytest
from modules.ollama_client import OllamaClient


class TestCosineSimilarity:
    def test_identical_vectors(self):
        vec = np.array([1.0, 2.0, 3.0])
        sim = OllamaClient.cosine_similarity(vec, vec)
        assert abs(sim - 1.0) < 1e-6

    def test_orthogonal_vectors(self):
        a = np.array([1.0, 0.0, 0.0])
        b = np.array([0.0, 1.0, 0.0])
        sim = OllamaClient.cosine_similarity(a, b)
        assert abs(sim) < 1e-6

    def test_opposite_vectors(self):
        a = np.array([1.0, 0.0])
        b = np.array([-1.0, 0.0])
        sim = OllamaClient.cosine_similarity(a, b)
        assert abs(sim - (-1.0)) < 1e-6

    def test_zero_vector(self):
        a = np.array([0.0, 0.0, 0.0])
        b = np.array([1.0, 2.0, 3.0])
        sim = OllamaClient.cosine_similarity(a, b)
        assert sim == 0.0

    def test_similar_vectors(self):
        a = np.array([1.0, 2.0, 3.0])
        b = np.array([1.1, 2.1, 3.1])
        sim = OllamaClient.cosine_similarity(a, b)
        assert sim > 0.99

    def test_returns_float(self):
        a = np.array([1.0, 0.0])
        b = np.array([0.0, 1.0])
        result = OllamaClient.cosine_similarity(a, b)
        assert isinstance(result, float)
