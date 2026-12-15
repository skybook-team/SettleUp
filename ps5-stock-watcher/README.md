# PS5 Stock Watcher (GitHub Actions)

Watch-and-alert only. A scheduled GitHub Actions workflow polls Walmart and Amazon for PS5 Digital Slim and Disc Slim listings, and **emails you** when **all** of these are true:

- Price ≤ configured target (default **$599**)
- Seller is **Walmart itself** or **Amazon itself** (marketplace / third-party offers are ignored)
- Item looks **in stock / addable to cart**

Never logs into retailer accounts, never adds to cart, never checks out.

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
| `SMTP_USERNAME` | **Yes** | Your Gmail address, e.g. `kevinmistry11@gmail.com` |
| `SMTP_PASSWORD` | **Yes** | Gmail App Password (not your normal password) |
| `EMAIL_FROM` | **Yes** | Usually the same as `SMTP_USERNAME` |
| `EMAIL_TO` | **Yes** | Where alerts go, e.g. `kevinmistry11@gmail.com` |
| `SMTP_HOST` | No | Defaults to `smtp.gmail.com` if omitted |
| `SMTP_PORT` | No | Defaults to `587` if omitted |

### 3. Enable the workflow

1. Merge this PR (scheduled workflows only run from the **default branch**)  
2. **Actions → PS5 Stock Watcher → Run workflow** once to verify  
3. When first-party stock ≤ $599 appears, you get an email  

## Local one-shot (optional)

```bash
cd ps5-stock-watcher
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
export SMTP_USERNAME='you@gmail.com'
export SMTP_PASSWORD='your-app-password'
export EMAIL_FROM='you@gmail.com'
export EMAIL_TO='you@gmail.com'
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
