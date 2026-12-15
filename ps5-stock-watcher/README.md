# PS5 Stock Watcher (GitHub Actions)

Watch-and-alert only. A scheduled GitHub Actions workflow polls Walmart and Amazon for PS5 Digital Slim and Disc Slim listings, and **emails you** when **all** of these are true:

- Price ≤ configured target (default **$700**)
- Seller is **Walmart itself** or **Amazon itself** (marketplace / third-party offers are ignored)
- Item looks **in stock / addable to cart**

Never logs into retailer accounts, never adds to cart, never checks out.

## Amazon vs Walmart on GitHub Actions

| Retailer | From Actions | What “no alert” usually means |
|----------|--------------|-------------------------------|
| **Amazon** | Usually works | `marketplace_only` = Amazon itself is **not** selling that ASIN right now (only 3P sellers). That is intentional — we wait for Sold by Amazon / add-to-cart. |
| **Walmart** | Often **blocked** | GitHub’s cloud IPs are datacenter addresses. Walmart returns a soft block page. Fix: residential egress via **ScraperAPI** or an **HTTPS proxy** secret (below). |

## Run on GitHub Actions

Workflow: [`.github/workflows/ps5-stock-watcher.yml`](../.github/workflows/ps5-stock-watcher.yml)

- **Schedule:** every 5 minutes (`*/5 * * * *`) plus manual **Run workflow**
- **Alert channel:** email (SMTP)
- **State:** alert dedupe restored via Actions cache between runs

### 1. Create a Gmail App Password

1. Use a Google account with 2-Step Verification on  
2. Open https://myaccount.google.com/apppasswords  
3. Create an app password (e.g. “PS5 watcher”) and copy the 16-character password  

### 2. Add GitHub Actions secrets

Repo → **Settings → Secrets and variables → Actions → New repository secret**

| Secret name | Required | Example / notes |
|-------------|----------|-----------------|
| `SMTP_USERNAME` | **Yes** | Your Gmail address |
| `SMTP_PASSWORD` | **Yes** | Gmail App Password (not your normal password) |
| `EMAIL_FROM` | **Yes** | Usually the same as `SMTP_USERNAME` |
| `EMAIL_TO` | **Yes** | Where alerts go |
| `SMTP_HOST` | No | Defaults to `smtp.gmail.com` |
| `SMTP_PORT` | No | Defaults to `587` |
| `SCRAPERAPI_KEY` | **For Walmart** | [ScraperAPI](https://www.scraperapi.com/) key — routes Walmart fetches through residential IPs |
| `HTTPS_PROXY` | Alt. for Walmart | Full proxy URL, e.g. `http://user:pass@host:port` |

### 3. Enable the workflow

1. Merge to the **default branch**  
2. **Actions → PS5 Stock Watcher → Run workflow** once to verify  
3. When first-party stock ≤ $700 appears, you get an email  

## Local one-shot (optional)

Home / Pi IPs usually reach Walmart without ScraperAPI:

```bash
cd ps5-stock-watcher
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
export SMTP_USERNAME='you@gmail.com'
export SMTP_PASSWORD='your-app-password'
export EMAIL_FROM='you@gmail.com'
export EMAIL_TO='you@gmail.com'
# optional: export SCRAPERAPI_KEY='...'
python ps5_watcher.py --config config.json --once
```

## Config notes

| Key | Purpose |
|-----|---------|
| `alert_channel` | `email` (default) or `telegram` |
| `target_price` | Max alert price (USD) |
| `products[]` | Model, retailer, product URL |
| `email.*` | Optional fallbacks; prefer env / Actions secrets |
| `state_file` | Dedupes alerts until the listing is no longer alertable |

## Behavior

- **Deduping:** one email per restock cycle; re-arms when OOS / above target / not first-party  
- **Blocks:** exponential backoff on 403/captcha/`/blocked`  
- **Fixtures:** `python ps5_watcher.py --once --fixtures tests/fixture_map.json`
