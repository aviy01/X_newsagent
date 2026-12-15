"""Unit and integration tests for x_news_agent."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from x_news_agent.config import ConfigError, FeedSource, Settings, load_feeds
from x_news_agent.gemini_drafter import (
    X_MAX_WEIGHTED_CHARS,
    DraftedPost,
    GeminiDrafter,
    compute_x_weighted_length,
    format_final_post,
)
from x_news_agent.main import run_pipeline
from x_news_agent.news_fetcher import Article, canonicalize_url, clean_text
from x_news_agent.state import StateStore
from x_news_agent.telegram_notifier import (
    TelegramNotifier,
    build_x_intent_url,
    format_telegram_message,
)


def _make_article(
    *,
    title: str = "India launches new coastal weather radar network",
    link: str = "https://example.com/news/india-radar?utm_source=rss",
    source: str = "The Hindu",
    category: str = "national",
    summary: str = "The meteorology department installed 12 new Doppler radars.",
) -> Article:
    return Article(
        title=title,
        summary=summary,
        link=link,
        canonical_link=canonicalize_url(link),
        source=source,
        category=category,  # type: ignore[arg-type]
        published_at=datetime.now(timezone.utc),
        guid=link,
    )


def test_clean_text_and_canonicalize_url() -> None:
    assert clean_text("<p>Hello &amp; <b>world</b>!</p>\n") == "Hello & world!"
    assert (
        canonicalize_url("https://Example.com/story/?utm_source=x&id=42&fbclid=abc#top")
        == "https://example.com/story/?id=42"
    )


def test_format_final_post_enforces_280_weighted_limit() -> None:
    long_body = (
        "Breaking update: " + ("word " * 80) + "https://spam.example.com/ignored #IndiaNews"
    )
    long_url = "https://www.thehindu.com/news/national/" + ("very-long-slug-" * 6) + ".ece"

    post = format_final_post(long_body, long_url)
    assert post.endswith(long_url)
    assert "https://spam.example.com" not in post
    assert compute_x_weighted_length(post) <= X_MAX_WEIGHTED_CHARS


def test_state_store_deduplicates_url_and_similar_headlines(tmp_path: Path) -> None:
    state_file = tmp_path / "posted.json"
    store = StateStore(state_file, max_records=3)

    a1 = _make_article(
        title="Parliament passes coastal shipping reform bill in winter session",
        link="https://news.example.com/a1?utm_medium=feed",
    )
    assert not store.is_duplicate(a1)
    store.mark_posted(a1, "12345")
    store.save()

    reloaded = StateStore(state_file, max_records=3)
    a1_same_url = _make_article(
        title="Different headline",
        link="https://news.example.com/a1?ref=homepage",
    )
    assert reloaded.is_duplicate(a1_same_url)

    a1_similar = _make_article(
        title="Parliament passes coastal shipping reform bill during winter session",
        link="https://other.example.com/story-99",
        source="NDTV",
    )
    assert reloaded.is_duplicate(a1_similar)

    a2 = _make_article(
        title="Global central banks hold interest rates steady amid inflation data",
        link="https://bbc.example.com/world-1",
        category="international",
    )
    assert not reloaded.is_duplicate(a2)


def test_gemini_drafter_selects_and_formats_post() -> None:
    mock_payload = json.dumps(
        {
            "selected_index": 2,
            "post_body": "RBI keeps benchmark repo rate unchanged citing steady growth via The Hindu #IndiaNews",
            "reason": "Major national economic policy decision.",
        }
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(text=mock_payload)

    with patch("x_news_agent.gemini_drafter.genai.Client", return_value=mock_client):
        drafter = GeminiDrafter(api_key="test-key")
        candidates = [
            _make_article(title="Local weather update", link="https://example.com/1"),
            _make_article(title="RBI holds repo rate steady", link="https://example.com/2"),
        ]
        draft = drafter.select_and_draft(candidates, category="national")

    assert draft is not None
    assert draft.article.link == "https://example.com/2"
    assert draft.text.endswith("https://example.com/2")
    assert compute_x_weighted_length(draft.text) <= X_MAX_WEIGHTED_CHARS


def test_gemini_drafter_rejects_out_of_range_index() -> None:
    mock_payload = json.dumps(
        {
            "selected_index": 9,
            "post_body": "Something happened #News",
            "reason": "Out of bounds.",
        }
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(text=mock_payload)

    with patch("x_news_agent.gemini_drafter.genai.Client", return_value=mock_client):
        drafter = GeminiDrafter(api_key="test-key")
        with pytest.raises(ValueError, match="out-of-range"):
            drafter.select_and_draft([_make_article()], category="national")


def test_telegram_notifier_builds_intent_button_and_escapes_html() -> None:
    article = _make_article(source="News & <Co>")
    draft = DraftedPost(
        article=article,
        text="India <update> & radar test https://example.com/1",
        reason="Test <reason>",
    )
    intent_url = build_x_intent_url(draft.text)
    assert intent_url.startswith("https://x.com/intent/tweet?text=")
    assert "India%20%3Cupdate%3E" in intent_url

    msg = format_telegram_message(draft)
    assert "News &amp; &lt;Co&gt;" in msg
    assert "India &lt;update&gt; &amp; radar test" in msg

    fake_resp = MagicMock()
    fake_resp.read.return_value = json.dumps(
        {"ok": True, "result": {"message_id": 987}}
    ).encode("utf-8")
    fake_resp.__enter__.return_value = fake_resp

    with patch("x_news_agent.telegram_notifier.urllib.request.urlopen", return_value=fake_resp) as mock_open:
        notifier = TelegramNotifier(bot_token="bot-tok", chat_id="12345")
        msg_id = notifier.send_draft(draft)

    assert msg_id == "987"
    req_arg = mock_open.call_args.args[0]
    sent_payload = json.loads(req_arg.data.decode("utf-8"))
    buttons = sent_payload["reply_markup"]["inline_keyboard"][0]
    assert buttons[0]["text"] == "Post on X"
    assert buttons[0]["url"] == intent_url
    assert buttons[1]["url"] == article.link


def test_run_pipeline_live_balances_national_and_international(tmp_path: Path) -> None:
    feeds_file = tmp_path / "feeds.json"
    feeds_file.write_text(
        json.dumps(
            {
                "national": [{"name": "The Hindu", "url": "https://example.com/nat.rss"}],
                "international": [{"name": "BBC News", "url": "https://example.com/intl.rss"}],
            }
        ),
        encoding="utf-8",
    )
    state_file = tmp_path / "posted.json"
    state_file.write_text('{"posted": []}', encoding="utf-8")

    nat_article = _make_article(
        title="India announces new clean energy corridor",
        link="https://example.com/nat-1",
        source="The Hindu",
        category="national",
    )
    intl_article = _make_article(
        title="UN climate talks reach interim financing agreement",
        link="https://example.com/intl-1",
        source="BBC News",
        category="international",
    )

    mock_notifier = MagicMock()
    mock_notifier.send_draft.side_effect = ["msg-101", "msg-102"]

    settings = Settings(
        gemini_api_key="dummy",
        gemini_model="gemini-flash-latest",
        telegram_bot_token="bot-token",
        telegram_chat_id="chat-1",
        max_posts_per_run=2,
        max_article_age_hours=12,
        dry_run=False,
        feeds_path=feeds_file,
        state_path=state_file,
    )

    with (
        patch("x_news_agent.main.fetch_recent_articles", return_value=[nat_article, intl_article]),
        patch("x_news_agent.main.TelegramNotifier.from_settings", return_value=mock_notifier),
    ):
        exit_code = run_pipeline(settings, category="all", mock_llm=True)

    assert exit_code == 0
    assert mock_notifier.send_draft.call_count == 2
    saved = json.loads(state_file.read_text(encoding="utf-8"))["posted"]
    assert len(saved) == 2
    assert {item["category"] for item in saved} == {"national", "international"}
    assert [item["telegram_message_id"] for item in saved] == ["msg-101", "msg-102"]


def test_load_feeds_validates_project_feeds_json() -> None:
    project_feeds = Path(__file__).resolve().parents[1] / "feeds.json"
    feeds = load_feeds(project_feeds)
    categories = {f.category for f in feeds}
    assert categories == {"national", "international"}
    assert all(isinstance(f, FeedSource) for f in feeds)


def test_missing_keys_raise_config_error() -> None:
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        GeminiDrafter(api_key=None)
    with pytest.raises(ConfigError, match="TELEGRAM_BOT_TOKEN"):
        TelegramNotifier(bot_token=None, chat_id="123")
