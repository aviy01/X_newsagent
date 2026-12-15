# X News Agent (India + International) — \$0 Telegram One-Tap Edition

An automated agent that fetches recent **India national** and **international** news from RSS feeds, picks and summarizes the top stories with **Google Gemini**, prevents duplicate stories, and sends ready-to-post drafts to your **Telegram** with a one-tap **Post on X** button—completely **free** (no X API required).

## Features

- **\$0 stack**: Free RSS feeds + Gemini API free tier + Telegram Bot API + GitHub Actions.
- **Balanced coverage**: Alternates between `national` (The Hindu, The Indian Express, NDTV) and `international` (BBC News, The Hindu World, NPR World, Al Jazeera) feeds configured in `feeds.json`.
- **Fact-grounded drafting**: Uses Gemini structured JSON output (`DraftSelection`) to pick an article by index from verified feed items and summarize only the provided facts, appending the verified source link.
- **One-tap X posting**: Each Telegram message includes a **Post on X** button (`https://x.com/intent/tweet?text=...`) that opens X with the post pre-filled, plus a **Read Source** button.
- **X character-limit safe**: Accounts for X's 23-character `t.co` URL wrapping so drafts stay within 280 characters.
- **Deduplication**: Tracks sent URL hashes, normalized titles, and headline token similarity in `data/posted_articles.json`.

---

## 1. Create Your Free Credentials (2 Minutes)

1. **Gemini API Key (Free)**:
   - Get a key from [Google AI Studio](https://aistudio.google.com/).
2. **Telegram Bot Token & Chat ID (Free)**:
   - Open Telegram and message `@BotFather` → send `/newbot` → follow prompts to copy your **Bot Token** (`TELEGRAM_BOT_TOKEN`).
   - Open your new bot's chat in Telegram and click **Start** (or send `/start`) so it is allowed to message you.
   - Message `@userinfobot` (or visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` after messaging your bot) to get your numeric **Chat ID** (`TELEGRAM_CHAT_ID`).

---

## 2. Local Setup & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Add `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID` to `.env`, then test:

```bash
# 1. Offline smoke test (no API keys needed)
x-news-agent --dry-run --mock-llm

# 2. Dry run with real Gemini drafting (prints drafts + X links, does NOT send to Telegram)
x-news-agent --dry-run

# 3. Send drafts live to your Telegram
x-news-agent --live --max-posts 2
```

Run the test suite:

```bash
pytest
```

---

## 3. Deploy to GitHub Actions (Free Automated Schedule)

1. Create a GitHub repository and push this project.
2. Go to **Settings → Secrets and variables → Actions** and add these 3 **Repository secrets**:
   - `GEMINI_API_KEY`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
3. Go to **Settings → Actions → General → Workflow permissions**, select **Read and write permissions**, and save (required so the workflow can commit `data/posted_articles.json`).
4. Go to **Actions** → **Send National and International News Drafts to Telegram** → **Run workflow** to test immediately.

The workflow runs every 4 hours (`0 */4 * * *`) and sends up to 2 drafts per run (1 India national + 1 international).

---

## 4. Customizing Feeds

Edit `feeds.json` to add, remove, or reorder RSS/Atom feeds under `"national"` or `"international"`.
