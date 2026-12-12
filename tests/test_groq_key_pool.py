"""
Unit tests for the Groq API key pool (app/groq_key_pool.py).
"""

import pytest
from app.groq_key_pool import GroqKeyPool, GroqPoolExhaustedError

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def clean_groq_env(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)


def test_single_key_from_groq_api_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "key-single")
    pool = GroqKeyPool()
    assert pool.size == 1
    assert pool.next_key() == "key-single"
    assert pool.next_key() == "key-single"


def test_multiple_keys_round_robin(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "key1, key2, key3")
    pool = GroqKeyPool()
    assert pool.size == 3
    assert [pool.next_key(), pool.next_key(), pool.next_key(), pool.next_key()] == [
        "key1", "key2", "key3", "key1"
    ]


def test_pool_combines_and_deduplicates(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "key1")
    monkeypatch.setenv("GROQ_API_KEYS", "key1, key2, key3")
    pool = GroqKeyPool()
    assert pool.size == 3
    keys = [pool.next_key() for _ in range(3)]
    assert set(keys) == {"key1", "key2", "key3"}


def test_mark_exhausted_skips_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "key1, key2")
    pool = GroqKeyPool()
    pool.mark_exhausted("key1")
    assert pool.available == 1
    assert pool.next_key() == "key2"
    assert pool.next_key() == "key2"


def test_all_keys_exhausted_raises(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "key1, key2")
    pool = GroqKeyPool()
    pool.mark_exhausted("key1")
    pool.mark_exhausted("key2")
    assert pool.available == 0
    with pytest.raises(GroqPoolExhaustedError, match="All 2 Groq API key"):
        pool.next_key()


def test_no_keys_configured_raises():
    pool = GroqKeyPool()
    assert pool.size == 0
    with pytest.raises(GroqPoolExhaustedError, match="No Groq API keys configured"):
        pool.next_key()
