# news-digest

A stateless news digest. Every 30 minutes a free external timer starts the app on GitHub Actions, which works out which topics are due in IST, fetches the last 5 hours of news for each, filters and verifies it with LLMs, and sends **one Telegram message per topic**. Nothing is stored: no database, no cache, no files written at runtime.

```
Currents (GNews fallback) → 5h window → trusted domains → dedupe → cap 20
  → Groq relevance (Mistral fallback) → Gemini verification (Mistral fallback)
  → 150-word summary → Telegram
```

## Setup

1. Create a GitHub repo and push this folder as the repo root.
2. Get free API keys: [Currents](https://currentsapi.services), [Groq](https://console.groq.com), [Google AI Studio](https://aistudio.google.com) (Gemini), [Mistral](https://console.mistral.ai). A [GNews](https://gnews.io) key is optional.
3. Create the Telegram bot and add the secrets (below).
4. Edit `config/topics.json`, commit, push.
5. In the **Actions** tab, run **news-digest** once with *Run workflow* and `topic` set to your topic id to confirm delivery.

### Telegram bot and chat ID

1. In Telegram, open **@BotFather** → `/newbot` → follow the prompts → copy the token (this is `TELEGRAM_TOKEN`).
2. Open your new bot and press **Start** (or send it any message). A bot can't message you until you do.
3. Visit `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and find `"chat":{"id":123456789,...}`. That number is `TELEGRAM_CHAT_ID`. For a group or channel: add the bot (as admin for channels), post a message, and use the id from `getUpdates` (groups/channels are negative, e.g. `-100123…`).

### GitHub secrets

Repo → **Settings → Secrets and variables → Actions → New repository secret**. Add:
`CURRENTS_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, and optionally `GNEWS_API_KEY`.

Missing optional keys simply disable that provider. Never commit a real `.env`.

## Changing topics and times

Edit `config/topics.json`:

```json
{
  "id": "markets",            // unique, letters/digits/_/-
  "name": "Stock Markets",    // shown in the message and used in the empty-result text
  "description": "Indian market moves, RBI and earnings. Ignore stock tips.", // optional; guides the relevance filter
  "query": "stock market",    // short search keywords; sent as ONE request per run
  "words": 150,               // digest length, 30-400
  "window_hours": 12,         // optional: look back this far (max 48); default is the file-level value
  "times": ["09:00", "18:00"],// HH:MM, Asia/Kolkata
  "max_stories": 5,           // 1-10
  "min_relevance": 8          // 0-10, inclusive threshold for the Groq score
}
```

(Remove the `//` comments in the real file; JSON has none.) The same file holds `timezone` and `window_hours`. Trusted outlets live in `config/trusted_domains.json` as `"domain": "Display Name"`; subdomains match automatically.

Each topic runs through the pipeline on its own and gets its own message; topics are never merged.

## Scheduling

GitHub's own cron is often late or skipped, so the workflow has no `schedule:` trigger. A free external timer starts it every 30 minutes, and the app sends each topic whose time fell in the last 30 minutes (`0 ≤ now − time < 30 min`). A 07:16 topic is sent at about 07:30; times on the hour or half hour are sent on time.

1. Make a fine-grained token limited to this repo with only **Actions: read and write**.
2. Sign up at [cron-job.org](https://cron-job.org) and create a cronjob:

| Setting | Value |
|---|---|
| URL | `https://api.github.com/repos/<you>/<repo>/actions/workflows/digest.yml/dispatches` |
| Schedule | every 30 minutes (minutes 0 and 30), timezone Asia/Kolkata |
| Request method | `POST` |
| Header `Authorization` | `Bearer <token>` |
| Header `Accept` | `application/vnd.github+json` |
| Request body | `{"ref":"main"}` |

3. Use **Test run**: HTTP `204` means success, and a new run appears in the Actions tab. Turn on failure notifications, so you hear about an expired token.

Keep the interval and `SLOT_MINUTES` in `app/main.py` equal, or digests will be duplicated or missed. Running the workflow by hand with every box empty shortly after a scheduled time sends that digest a second time.

## Control panel (optional web page)

`docs/index.html` is a single static page, with no server and no build step. It edits `config/topics.json`, triggers a run for one topic, and lists recent workflow runs, all through the GitHub API directly from your browser.

**Enable it:** repo → *Settings → Pages* → Source: *Deploy from a branch* → branch `main`, folder `/docs`. It is then served at `https://<you>.github.io/<repo>/`. (You can also just open `docs/index.html` locally.)

**Token:** create a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) limited to this one repository with **Contents: read & write** and **Actions: read & write**. Paste it into the page. It is stored in the tab's sessionStorage (or localStorage if you tick "Remember") and is only ever sent to `api.github.com`. Don't use the panel on a shared computer, and prefer a short expiry.

**Use:** Connect → for each topic enter a name, a description of what you want, the times, and the digest length in words (search keywords, ID, max stories and relevance sit under *Advanced* and default sensibly) → *Save to GitHub* (creates a commit; the page validates with the same rules as the app) → *Run now* on a topic to send its digest immediately. "Run now" uses the last *saved* config. A public Pages site is visible to anyone, but it holds no secrets; without your token it can do nothing.

## Run any topic on demand

In **Actions → news-digest → Run workflow**, type any topic (e.g. `Tesla earnings`) and optionally a word count and how many hours back to look. The panel has the same box ("Run any topic now"). Nothing is saved. Add a topic to `config/topics.json` only if you want it on a schedule.

## Local testing

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest                                   # no network access needed; all APIs are mocked

# .env is loaded automatically by the app
python -m app.main --topic ai --dry-run  # run a topic now, print instead of sending
python -m app.main                       # normal scheduled behaviour
```

`--topic TEXT` (repeatable) bypasses the schedule: a saved topic's id or name uses its settings, and any other text runs as a one-off topic (e.g. `--topic "Tesla earnings" --words 100 --hours 12`); `--dry-run` skips Telegram (so the Telegram variables aren't needed). Set `LOG_LEVEL=DEBUG` to see rejected domains.

## Behaviour details

- **Time window**: an article exactly 5 h old is kept, older is rejected; missing/unparseable timestamps are rejected; timestamps more than 5 min in the future are rejected.
- **Dedupe**: exact URLs (tracking params ignored) and titles with `SequenceMatcher` ratio ≥ 0.85; earliest wins. Near-duplicates from *other* publishers aren't thrown away silently: they are attached to the kept article as "similar coverage" so Gemini can still see cross-source corroboration (and is told to treat syndicated copies as one source).
- **Relevance**: Groq scores all candidates in one request. Transient failures/429 are retried twice with backoff, malformed output is re-asked once, then Mistral is used. If both fail you get a failure alert, never an unfiltered digest.
- **Verification**: the app doesn't trust the model blindly. Event sources must be URLs from the filtered batch, publishers/times come from article data, `VERIFIED` is downgraded to `DEVELOPING` unless ≥ 2 distinct publishers remain, and `UNCONFIRMED` is dropped.
- **Digest length**: each topic has its own `words` (default 150). The model is asked for exactly that many, corrected once, then trimmed deterministically. If the model undershoots, the body is rebuilt from the verified one-sentence summaries; if even that is under 150 words, it is sent as-is with a warning rather than padded with invented text.
- **Failures**: a topic that fails sends a short alert and the run exits 1 after the other topics finish. A Telegram error logs the response body and exits 1. Secrets are never logged (HTTP client logs are silenced and every log line is scrubbed of key values).
- **Models**: defaults are `openai/gpt-oss-120b` (Groq), `gemini-2.5-flash`, `mistral-small-latest`; override with `GROQ_MODEL`, `GEMINI_MODEL`, `MISTRAL_MODEL` if they are retired or renamed.

## Known limitations of the free tier

- **Currents** (~600 requests/day on the free plan): each run makes **one request per topic** using `query` as-is. Currents has no `OR` operator and treats several words as AND, so keep the query to one short phrase or a few broad words (e.g. `artificial intelligence`, not `OpenAI OR Anthropic`). Results can lag publication by a while and skew towards smaller outlets, so after the trusted-domain filter many runs legitimately yield "No significant … news". Currents gives no publisher field; the domain is used, which is why an allowlist is required.
- **GNews** free tier: 100 requests/day, 10 articles per request, and articles are delayed (~12 h on the free plan), so it mainly helps when Currents errors. It is used only when Currents fails or returns nothing eligible.
- **LLM free tiers** (Groq, Gemini, Mistral) have per-minute and per-day limits that change; a burst of topics at the same slot can hit 429s. Topics run sequentially and fall back across providers, but a day-quota exhaustion on every provider produces failure alerts.
- **Timer**: if cron-job.org or GitHub is down at a slot, that digest is skipped, not sent late. A private repo uses about 1,440 of the 2,000 free Actions minutes a month (assuming ~1 min per run).
- **Verification quality** depends on the LLM's ability to spot syndicated copies; it cannot be perfect. `VERIFIED` means "two trusted publishers reported it", not that the claim is true.
- Five slots a day are 5 h apart except for a 4 h gap (20:00 → 00:00); articles near a boundary can appear in adjacent digests because nothing is remembered between runs.
