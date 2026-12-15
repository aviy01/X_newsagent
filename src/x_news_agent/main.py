"""CLI entrypoint for the X national & international news agent."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from x_news_agent.config import Category, ConfigError, Settings, load_feeds
from x_news_agent.gemini_drafter import (
    DraftedPost,
    GeminiDrafter,
    compute_x_weighted_length,
    format_final_post,
)
from x_news_agent.news_fetcher import Article, fetch_recent_articles
from x_news_agent.state import StateStore
from x_news_agent.telegram_notifier import TelegramNotifier, build_x_intent_url

logger = logging.getLogger("x_news_agent")


class TemplateMockDrafter:
    """Offline fallback drafter for local pipeline smoke tests without an API key."""

    def select_and_draft(
        self,
        candidates: list[Article],
        *,
        category: Category,
        max_candidates: int = 15,
    ) -> DraftedPost | None:
        if not candidates:
            return None
        article = candidates[0]
        tag = "#IndiaNews" if category == "national" else "#WorldNews"
        body = f"{article.title} (via {article.source}) {tag}"
        return DraftedPost(
            article=article,
            text=format_final_post(body, article.link),
            reason="Mock mode selected the most recent candidate article.",
        )


def _category_slots(category_arg: str, max_posts: int) -> list[Category]:
    if category_arg in ("national", "international"):
        return [category_arg] * max_posts  # type: ignore[list-item]
    order: list[Category] = ["national", "international"]
    return [order[i % 2] for i in range(max_posts)]


def run_pipeline(
    settings: Settings,
    *,
    category: str = "all",
    mock_llm: bool = False,
) -> int:
    """Execute one news fetch -> select -> draft -> Telegram delivery cycle."""
    feeds = load_feeds(settings.feeds_path)
    state = StateStore(settings.state_path)

    category_filter: Category | None = (
        category if category in ("national", "international") else None  # type: ignore[assignment]
    )
    articles = fetch_recent_articles(
        feeds,
        max_age_hours=settings.max_article_age_hours,
        category_filter=category_filter,
    )
    logger.info("Fetched %d recent unique articles.", len(articles))

    fresh_by_category: dict[Category, list[Article]] = {
        "national": [],
        "international": [],
    }
    for article in articles:
        if state.is_duplicate(article):
            continue
        fresh_by_category[article.category].append(article)

    logger.info(
        "Fresh unseen candidates — national: %d, international: %d",
        len(fresh_by_category["national"]),
        len(fresh_by_category["international"]),
    )

    if not fresh_by_category["national"] and not fresh_by_category["international"]:
        logger.info("No new articles right now.")
        return 0

    drafter: GeminiDrafter | TemplateMockDrafter = (
        TemplateMockDrafter()
        if mock_llm
        else GeminiDrafter(settings.gemini_api_key, model=settings.gemini_model)
    )
    notifier = None if settings.dry_run else TelegramNotifier.from_settings(settings)

    slots = _category_slots(category, settings.max_posts_per_run)
    picked_urls: set[str] = set()
    delivered_count = 0

    for slot_category in slots:
        candidates = [
            a
            for a in fresh_by_category[slot_category]
            if a.canonical_link not in picked_urls and not state.is_duplicate(a)
        ]
        if not candidates:
            logger.info("No remaining candidates for category '%s'.", slot_category)
            continue

        draft = drafter.select_and_draft(candidates, category=slot_category)
        if draft is None:
            continue

        picked_urls.add(draft.article.canonical_link)
        weighted_len = compute_x_weighted_length(draft.text)

        if settings.dry_run:
            print(
                f"\n[DRY RUN | {slot_category.upper()} | {draft.article.source} | {weighted_len}/280 chars]\n"
                f"Reason: {draft.reason}\n"
                f"Post:\n{draft.text}\n"
                f"One-Tap X Link:\n{build_x_intent_url(draft.text)}\n"
            )
            delivered_count += 1
            continue

        assert notifier is not None
        message_id = notifier.send_draft(draft)
        state.mark_posted(draft.article, message_id)
        state.save()
        delivered_count += 1
        logger.info(
            "Sent %s draft to Telegram (message_id=%s, %d/280 chars): %s",
            slot_category,
            message_id,
            weighted_len,
            draft.article.title,
        )

    logger.info(
        "Completed run (%s): %d draft(s) %s.",
        "DRY RUN" if settings.dry_run else "LIVE",
        delivered_count,
        "previewed" if settings.dry_run else "sent to Telegram",
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="x-news-agent",
        description=(
            "Fetch recent national (India) and international news, draft via Gemini, "
            "and send to Telegram with one-tap 'Post on X' buttons."
        ),
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview drafted posts in console without sending to Telegram or updating state.",
    )
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="Send drafted posts to Telegram (overrides DRY_RUN=true in .env).",
    )
    parser.add_argument(
        "--mock-llm",
        action="store_true",
        help="Use a local template formatter instead of calling Gemini API (for offline smoke testing).",
    )
    parser.add_argument(
        "--max-posts",
        type=int,
        default=None,
        help="Maximum drafts to generate per run (default from MAX_POSTS_PER_RUN or 2).",
    )
    parser.add_argument(
        "--max-age-hours",
        type=int,
        default=None,
        help="Ignore articles older than this many hours (default from MAX_ARTICLE_AGE_HOURS or 12).",
    )
    parser.add_argument(
        "--category",
        choices=("all", "national", "international"),
        default="all",
        help="Which news category to process (default: all).",
    )
    parser.add_argument(
        "--feeds-path",
        type=Path,
        default=None,
        help="Path to feeds.json configuration file.",
    )
    parser.add_argument(
        "--state-path",
        type=Path,
        default=None,
        help="Path to posted_articles.json deduplication store.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)

    dry_run_override: bool | None = None
    if args.dry_run:
        dry_run_override = True
    elif args.live:
        dry_run_override = False

    try:
        settings = Settings.from_env(
            feeds_path=args.feeds_path,
            state_path=args.state_path,
            dry_run_override=dry_run_override,
            max_posts_override=args.max_posts,
            max_age_override=args.max_age_hours,
        )
        return run_pipeline(
            settings,
            category=args.category,
            mock_llm=args.mock_llm,
        )
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
