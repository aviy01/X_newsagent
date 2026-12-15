"""Send drafted news posts to Telegram with a one-tap 'Post on X' button."""

from __future__ import annotations

import html
import json
import urllib.error
import urllib.request
from urllib.parse import quote

from x_news_agent.config import ConfigError, Settings
from x_news_agent.gemini_drafter import DraftedPost, compute_x_weighted_length


def build_x_intent_url(text: str) -> str:
    """Build an official X Web Intent URL pre-filled with the drafted post."""
    return f"https://x.com/intent/tweet?text={quote(text, safe='')}"


def format_telegram_message(draft: DraftedPost) -> str:
    """Format a clean HTML message for Telegram."""
    category_label = (
        "🇮🇳 NATIONAL" if draft.article.category == "national" else "🌍 INTERNATIONAL"
    )
    weighted_len = compute_x_weighted_length(draft.text)
    source = html.escape(draft.article.source)
    reason = html.escape(draft.reason)
    post_text = html.escape(draft.text)

    return (
        f"<b>{category_label}</b> · {source} ({weighted_len}/280 chars)\n\n"
        f"{post_text}\n\n"
        f"<i>Why: {reason}</i>"
    )


class TelegramNotifier:
    """Sends drafted X posts to a Telegram chat via the Telegram Bot API."""

    def __init__(self, *, bot_token: str | None, chat_id: str | None) -> None:
        missing = [
            name
            for name, val in (
                ("TELEGRAM_BOT_TOKEN", bot_token),
                ("TELEGRAM_CHAT_ID", chat_id),
            )
            if not val
        ]
        if missing:
            raise ConfigError(
                f"Missing Telegram credentials: {', '.join(missing)}. "
                "Set them in .env or GitHub repository secrets."
            )

        self.bot_token = bot_token
        self.chat_id = chat_id

    @classmethod
    def from_settings(cls, settings: Settings) -> TelegramNotifier:
        """Create a TelegramNotifier from loaded runtime settings."""
        return cls(
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
        )

    def send_draft(self, draft: DraftedPost, *, timeout_seconds: int = 15) -> str:
        """Send a draft to Telegram with 'Post on X' and 'Read Source' buttons."""
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": format_telegram_message(draft),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": "Post on X", "url": build_x_intent_url(draft.text)},
                        {"text": "Read Source", "url": draft.article.link},
                    ]
                ]
            },
        }

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Telegram API error ({exc.code}): {err_body}"
            ) from exc

        if not body.get("ok"):
            raise RuntimeError(f"Telegram API returned failure: {body}")

        message_id = body.get("result", {}).get("message_id")
        return str(message_id) if message_id is not None else ""
