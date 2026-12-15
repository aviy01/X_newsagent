"""Fetch and normalize recent news articles from RSS/Atom feeds."""

from __future__ import annotations

import calendar
import html
import logging
import re
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser

from x_news_agent.config import Category, FeedSource

logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,!?;:])")
_WHITESPACE_RE = re.compile(r"\s+")
_TRACKING_PARAM_PREFIXES = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref")
_USER_AGENT = "x-news-agent/0.1 (+https://github.com/)"


@dataclass(frozen=True)
class Article:
    """Normalized news article fetched from an RSS/Atom feed."""

    title: str
    summary: str
    link: str
    canonical_link: str
    source: str
    category: Category
    published_at: datetime | None
    guid: str


def clean_text(raw: str | None) -> str:
    """Strip HTML tags, decode entities, and collapse whitespace."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    collapsed = _WHITESPACE_RE.sub(" ", no_tags).strip()
    return _SPACE_BEFORE_PUNCT_RE.sub(r"\1", collapsed)


def canonicalize_url(url: str) -> str:
    """Normalize a URL by removing tracking query params and fragments."""
    parsed = urlparse(url.strip())
    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
    ]
    cleaned = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        query=urlencode(kept_params, doseq=True),
        fragment="",
    )
    return urlunparse(cleaned).rstrip("/")


def _parse_entry_datetime(entry: feedparser.FeedParserDict) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed"):
        struct_time = getattr(entry, attr, None)
        if struct_time is not None:
            timestamp = calendar.timegm(struct_time)
            return datetime.fromtimestamp(timestamp, tz=timezone.utc)
    return None


def fetch_feed(
    feed: FeedSource,
    *,
    timeout_seconds: int = 12,
) -> list[Article]:
    """Download and parse a single RSS/Atom feed into Article objects."""
    req = urllib.request.Request(feed.url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        payload = resp.read()

    parsed = feedparser.parse(payload)
    articles: list[Article] = []

    for entry in parsed.entries:
        title = clean_text(getattr(entry, "title", ""))
        link = str(getattr(entry, "link", "")).strip()
        if not title or not link:
            continue

        summary = clean_text(
            getattr(entry, "summary", None) or getattr(entry, "description", "")
        )
        guid = str(getattr(entry, "id", "") or link).strip()
        published_at = _parse_entry_datetime(entry)

        articles.append(
            Article(
                title=title,
                summary=summary[:800],
                link=link,
                canonical_link=canonicalize_url(link),
                source=feed.name,
                category=feed.category,
                published_at=published_at,
                guid=guid,
            )
        )

    return articles


def fetch_recent_articles(
    feeds: list[FeedSource],
    *,
    max_age_hours: int = 12,
    category_filter: Category | None = None,
    now: datetime | None = None,
) -> list[Article]:
    """Fetch, filter by recency, and deduplicate articles across feeds."""
    reference_now = now or datetime.now(timezone.utc)
    cutoff = reference_now - timedelta(hours=max_age_hours)

    collected: list[Article] = []
    seen_urls: set[str] = set()

    for feed in feeds:
        if category_filter and feed.category != category_filter:
            continue
        try:
            items = fetch_feed(feed)
        except Exception as exc:
            logger.warning("Failed to fetch feed %s (%s): %s", feed.name, feed.url, exc)
            continue

        for article in items:
            if article.published_at is not None and article.published_at < cutoff:
                continue
            if article.canonical_link in seen_urls:
                continue
            seen_urls.add(article.canonical_link)
            collected.append(article)

    collected.sort(
        key=lambda a: a.published_at or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return collected
