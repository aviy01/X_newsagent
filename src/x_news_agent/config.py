"""Configuration loading for the X news agent."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

Category = Literal["national", "international"]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FEEDS_PATH = PROJECT_ROOT / "feeds.json"
DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "posted_articles.json"


class ConfigError(ValueError):
    """Raised when required configuration or credentials are missing."""


@dataclass(frozen=True)
class FeedSource:
    """Single RSS/Atom feed source definition."""

    name: str
    url: str
    category: Category


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    gemini_api_key: str | None
    gemini_model: str
    telegram_bot_token: str | None
    telegram_chat_id: str | None
    max_posts_per_run: int
    max_article_age_hours: int
    dry_run: bool
    feeds_path: Path
    state_path: Path

    @classmethod
    def from_env(
        cls,
        *,
        feeds_path: Path | None = None,
        state_path: Path | None = None,
        dry_run_override: bool | None = None,
        max_posts_override: int | None = None,
        max_age_override: int | None = None,
    ) -> Settings:
        """Load settings from `.env` and process environment variables."""
        load_dotenv()

        dry_run_env = os.getenv("DRY_RUN", "false").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        return cls(
            gemini_api_key=_clean_env("GEMINI_API_KEY"),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-flash-latest").strip()
            or "gemini-flash-latest",
            telegram_bot_token=_clean_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_clean_env("TELEGRAM_CHAT_ID"),
            max_posts_per_run=(
                max_posts_override
                if max_posts_override is not None
                else int(os.getenv("MAX_POSTS_PER_RUN", "2"))
            ),
            max_article_age_hours=(
                max_age_override
                if max_age_override is not None
                else int(os.getenv("MAX_ARTICLE_AGE_HOURS", "12"))
            ),
            dry_run=dry_run_override if dry_run_override is not None else dry_run_env,
            feeds_path=feeds_path or DEFAULT_FEEDS_PATH,
            state_path=state_path or DEFAULT_STATE_PATH,
        )


def _clean_env(name: str) -> str | None:
    value = os.getenv(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def load_feeds(feeds_path: Path) -> list[FeedSource]:
    """Load and validate RSS feed definitions from a JSON file."""
    if not feeds_path.exists():
        raise ConfigError(f"Feeds file not found: {feeds_path}")

    raw = json.loads(feeds_path.read_text(encoding="utf-8"))
    sources: list[FeedSource] = []

    for category in ("national", "international"):
        entries = raw.get(category, [])
        if not isinstance(entries, list):
            raise ConfigError(f"Expected list for '{category}' in {feeds_path}")
        for item in entries:
            name = str(item["name"]).strip()
            url = str(item["url"]).strip()
            if not name or not url:
                raise ConfigError(f"Invalid feed entry under '{category}': {item}")
            sources.append(FeedSource(name=name, url=url, category=category))

    if not sources:
        raise ConfigError(f"No feeds configured in {feeds_path}")
    return sources
