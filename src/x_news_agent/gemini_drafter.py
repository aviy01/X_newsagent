"""Select top news stories and draft grounded X posts using Gemini."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from x_news_agent.config import Category, ConfigError
from x_news_agent.news_fetcher import Article

logger = logging.getLogger(__name__)

X_MAX_WEIGHTED_CHARS = 280
X_TCO_URL_LENGTH = 23
_URL_RE = re.compile(r"https?://\S+")

_SYSTEM_INSTRUCTION = """You are a crisp, factual news editor running an automated news account on X.
Given a numbered list of recent news articles, choose the single most important, high-impact story and draft an X post body.

Strict rules:
1. Grounding: Use ONLY facts explicitly stated in the article's title and summary. Never invent numbers, quotes, causes, or outcomes.
2. Neutral tone: Informative, concise, journalistic. No clickbait, no ALL-CAPS hype, at most 1 subtle emoji if appropriate (or none).
3. Format: End the post body with source attribution (e.g. "via The Hindu") and 1-2 relevant hashtags (e.g. #IndiaNews, #WorldNews).
4. Do NOT include any URL or link in post_body; the system appends the verified link automatically.
5. Length: Keep post_body under 230 characters so the final post with the link fits comfortably within X's 280-character limit.
"""


class DraftSelection(BaseModel):
    """Structured output schema returned by Gemini."""

    selected_index: int = Field(
        ...,
        description="1-based index of the chosen article from the candidate list.",
    )
    post_body: str = Field(
        ...,
        description="Concise, grounded X post text without any URL.",
    )
    reason: str = Field(
        ...,
        description="Brief 1-sentence reason why this story was selected.",
    )


@dataclass(frozen=True)
class DraftedPost:
    """Final validated post ready for X or dry-run output."""

    article: Article
    text: str
    reason: str


def compute_x_weighted_length(text: str) -> int:
    """Estimate X post length counting each URL as 23 characters (t.co wrapping)."""
    def _replace_url(match: re.Match[str]) -> str:
        return "x" * X_TCO_URL_LENGTH

    normalized = _URL_RE.sub(_replace_url, text)
    return len(normalized)


def format_final_post(post_body: str, url: str) -> str:
    """Combine post_body and source URL while guaranteeing X's 280-char limit."""
    cleaned_body = _URL_RE.sub("", post_body).strip()
    cleaned_body = re.sub(r"\s+", " ", cleaned_body)

    # Reserve 1 space + 23 chars for the t.co-wrapped URL.
    max_body_chars = X_MAX_WEIGHTED_CHARS - 1 - X_TCO_URL_LENGTH
    if len(cleaned_body) > max_body_chars:
        truncated = cleaned_body[: max_body_chars - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
        cleaned_body = f"{truncated}..."

    return f"{cleaned_body} {url}".strip()


class GeminiDrafter:
    """Uses Google Gemini API to pick and summarize top news stories."""

    def __init__(self, api_key: str | None, model: str = "gemini-flash-latest") -> None:
        if not api_key:
            raise ConfigError(
                "GEMINI_API_KEY is required. Set it in .env or environment variables."
            )
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(api_version="v1beta"),
        )
        self.model = model

    def select_and_draft(
        self,
        candidates: list[Article],
        *,
        category: Category,
        max_candidates: int = 8,
    ) -> DraftedPost | None:
        """Select the best candidate article and return a formatted X post."""
        if not candidates:
            return None

        shortlist = candidates[:max_candidates]
        lines: list[str] = [
            f"Category: {category.upper()} NEWS",
            "Choose the single most significant recent story and write the X post body.",
            "",
        ]
        for idx, article in enumerate(shortlist, start=1):
            pub = (
                article.published_at.strftime("%Y-%m-%d %H:%M UTC")
                if article.published_at
                else "recent"
            )
            snippet = article.summary[:250] if article.summary else "(no summary)"
            lines.append(
                f"[{idx}] Source: {article.source} | Published: {pub}\n"
                f"Title: {article.title}\n"
                f"Summary: {snippet}\n"
            )

        prompt = "\n".join(lines)
        logger.info(
            "Requesting %s draft from %s (%d candidates)...",
            category,
            self.model,
            len(shortlist),
        )

        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=_SYSTEM_INSTRUCTION,
                temperature=0.3,
                response_mime_type="application/json",
                response_schema=DraftSelection,
            ),
        )

        selection = DraftSelection.model_validate_json(response.text)
        chosen_idx = selection.selected_index
        if chosen_idx < 1 or chosen_idx > len(shortlist):
            raise ValueError(
                f"Gemini returned out-of-range index {chosen_idx} for {len(shortlist)} candidates"
            )

        article = shortlist[chosen_idx - 1]
        final_text = format_final_post(selection.post_body, article.link)
        return DraftedPost(article=article, text=final_text, reason=selection.reason)
