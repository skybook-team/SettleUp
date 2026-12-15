# PS5 Stock Watcher (GitHub Actions)

Watch-and-alert only. A scheduled GitHub Actions workflow polls Walmart and Amazon for PS5 Digital Slim and Disc Slim listings, and sends a **Telegram** message when **all** of these are true:

- Price ≤ configured target (default **$599**)
- Seller is **Walmart itself** or **Amazon itself** (marketplace / third-party offers are ignored)
- Item looks **in stock / addable to cart**

Never logs into retailer accounts, never adds to cart, never checks out.

## Run on GitHub Actions (recommended)

Workflow file: [`.github/workflows/ps5-stock-watcher.yml`](../.github/workflows/ps5-stock-watcher.yml)

- **Schedule:** every 5 minutes (`*/5 * * * *`) plus manual **Run workflow**
- **Alert channel:** Telegram
- **State:** alert dedupe state is restored via Actions cache between runs

### 1. Create a Telegram bot and get your chat ID

1. Open Telegram and message [@BotFather](https://t.me/BotFather)
2. Send `/newbot` and follow the prompts
3. Copy the **bot token** (looks like `123456:ABC-DEF...`)
4. Start a chat with your new bot (press Start / send any message)
5. Open this URL in a browser (paste your token):

   `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates`

6. Find `"chat":{"id": ...}` — that number is your **chat ID**  
   (For a group, add the bot to the group and use the group chat id, often negative)

### 2. Add GitHub Actions secrets

In the GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**

Add exactly these two secrets:

| Secret name | Value |
|-------------|--------|
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather |
| `TELEGRAM_CHAT_ID` | Your numeric chat id from `getUpdates` |

### 3. Enable the workflow

1. Merge this PR (or push the workflow to the default branch — scheduled workflows only run from the default branch)
2. Open **Actions → PS5 Stock Watcher → Run workflow** once to verify
3. Confirm you get no false alerts while listings are marketplace-only; when first-party stock ≤ $599 appears, you should get a Telegram message

## Local one-shot (optional)

```bash
cd ps5-stock-watcher
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
export TELEGRAM_BOT_TOKEN='...'
export TELEGRAM_CHAT_ID='...'
python ps5_watcher.py --config config.json --once
```

## Config notes

| Key | Purpose |
|-----|---------|
| `alert_channel` | `telegram` (default) or `email` |
| `target_price` | Max alert price (USD) |
| `products[]` | Model, retailer, product URL |
| `telegram.*` | Optional fallbacks; prefer env / Actions secrets |
| `state_file` | Dedupes alerts until the listing is no longer alertable |

## Behavior

- **Deduping:** one Telegram alert per restock cycle; re-arms when OOS / above target / not first-party  
- **Blocks:** exponential backoff on 403/captcha/`/blocked`  
- **Fixtures:** `python ps5_watcher.py --once --fixtures tests/fixture_map.json`
