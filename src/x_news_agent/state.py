"""Persistent deduplication state for posted news articles."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from x_news_agent.news_fetcher import Article

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_STOPWORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "by",
    "for",
    "from",
    "in",
    "into",
    "is",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}


def _url_hash(canonical_url: str) -> str:
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:16]


def _normalize_title_tokens(title: str) -> set[str]:
    cleaned = _NON_ALNUM_RE.sub(" ", title.lower())
    return {tok for tok in cleaned.split() if tok and tok not in _STOPWORDS}


def _title_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return intersection / union


class StateStore:
    """JSON-backed store of previously posted articles."""

    def __init__(self, path: Path, max_records: int = 500) -> None:
        self.path = path
        self.max_records = max_records
        self.records: list[dict[str, str]] = []
        self._seen_hashes: set[str] = set()
        self._seen_titles: set[str] = set()
        self._recent_token_sets: list[set[str]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        records = data.get("posted", [])
        if isinstance(records, list):
            self.records = records
            for rec in records:
                if rec.get("url_hash"):
                    self._seen_hashes.add(rec["url_hash"])
                if rec.get("title"):
                    normalized = rec["title"].strip().lower()
                    self._seen_titles.add(normalized)
            for rec in records[-75:]:
                if rec.get("title"):
                    self._recent_token_sets.append(_normalize_title_tokens(rec["title"]))

    def is_duplicate(self, article: Article, similarity_threshold: float = 0.7) -> bool:
        """Return True if the article URL or a very similar headline was posted."""
        if _url_hash(article.canonical_link) in self._seen_hashes:
            return True
        if article.title.strip().lower() in self._seen_titles:
            return True

        candidate_tokens = _normalize_title_tokens(article.title)
        for existing_tokens in self._recent_token_sets:
            if _title_similarity(candidate_tokens, existing_tokens) >= similarity_threshold:
                return True
        return False

    def mark_posted(self, article: Article, message_id: str | None) -> None:
        """Record a sent/published article in memory."""
        url_hash = _url_hash(article.canonical_link)
        record = {
            "url": article.canonical_link,
            "url_hash": url_hash,
            "title": article.title,
            "source": article.source,
            "category": article.category,
            "telegram_message_id": message_id or "",
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
        self.records.append(record)
        self._seen_hashes.add(url_hash)
        self._seen_titles.add(article.title.strip().lower())
        self._recent_token_sets.append(_normalize_title_tokens(article.title))

        if len(self.records) > self.max_records:
            self.records = self.records[-self.max_records :]

    def save(self) -> None:
        """Persist state records to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"posted": self.records}
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
