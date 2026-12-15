# PS5 Stock Watcher (Raspberry Pi)

Watch-and-alert only. Polls Walmart and Amazon for PS5 Digital Slim and Disc Slim listings, and emails you when **all** of these are true:

- Price ≤ configured target (default **$599**)
- Seller is **Walmart itself** or **Amazon itself** (marketplace / third-party offers are ignored)
- Item looks **in stock / addable to cart**

Never logs into retailer accounts, never adds to cart, never checks out.

## Zero-friction start (recommended)

On the Pi, from this folder:

```bash
chmod +x install.sh
PS5_WATCHER_EMAIL_PASSWORD='your-gmail-app-password' ./install.sh
```

That single command:

1. Creates a Python venv and installs dependencies  
2. Writes `config.json` (pre-filled to `kevinmistry11@gmail.com`)  
3. Stores the SMTP password in a mode-`600` `.env` file (not in git)  
4. Installs a systemd unit, enables it on boot, and starts it now  

Create a Gmail App Password at https://myaccount.google.com/apppasswords (2FA required).  
Override recipient with `PS5_WATCHER_TO=other@email.com` if needed.

If you omit the password env var and run interactively, `install.sh` will prompt once.

### Useful commands

```bash
sudo systemctl status ps5-stock-watcher
journalctl -u ps5-stock-watcher -f
tail -f logs/ps5-watcher.log
```

## Alert channel: Email (SMTP)

| Field / env | Purpose |
|-------------|---------|
| `email.to_addresses` | Where alerts go (pre-filled) |
| `email.username` / `from_address` | SMTP login / From |
| `PS5_WATCHER_EMAIL_PASSWORD` or `.env` | Gmail App Password (preferred; kept out of `config.json`) |
| `email.smtp_host` / `smtp_port` | Default Gmail `smtp.gmail.com:587` |

`email.backend` can be `smtp` (default on Pi) or `file` (queues JSON lines for an external mailer).

## Manual install (if you skip install.sh)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
# edit config + set PS5_WATCHER_EMAIL_PASSWORD
mkdir -p logs state
python ps5_watcher.py --once
# then install systemd unit from systemd/ps5-stock-watcher.service
```

## Config keys

| Key | Purpose |
|-----|---------|
| `target_price` | Max alert price (USD) |
| `poll_interval_seconds.min/max` | Random jitter (default 60–90s) |
| `products[]` | Model, retailer, URL |
| `email.*` | SMTP / queue settings |
| `log.*` / `state_file` / `backoff.*` | Logging, dedupe state, block backoff |

## Behavior

- **Deduping:** one alert per restock cycle; re-arms when listing is no longer alertable  
- **Blocks:** exponential backoff on 403/captcha/`/blocked`  
- **Fixtures:** `python ps5_watcher.py --once --fixtures tests/fixture_map.json`
