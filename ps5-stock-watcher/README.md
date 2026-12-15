# PS5 Stock Watcher (Raspberry Pi)

Watch-and-alert only. Polls Walmart and Amazon for PS5 Digital Slim and Disc Slim listings, and sends a **Telegram** alert when **all** of these are true:

- Price ≤ configured target (default **$599**)
- Seller is **Walmart itself** or **Amazon itself** (marketplace / third-party offers are ignored)
- Item looks **in stock / addable to cart**

This tool never logs into your accounts, never adds to cart, and never attempts checkout.

## Alert channel: Telegram

I chose **Telegram** (simpler on a Pi than SMTP, no app-password gymnastics).

**Credentials you need to put in `config.json`:**

1. **`telegram.bot_token`** — create a bot with [@BotFather](https://t.me/BotFather), copy the token  
2. **`telegram.chat_id`** — message your bot, then open  
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`  
   and copy the `chat.id` value (for a group, use the group id)

## Install (Raspberry Pi OS)

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git

# Example location
cd ~
git clone <this-repo-url> SettleUp   # or copy the ps5-stock-watcher folder
cd SettleUp/ps5-stock-watcher       # adjust if you placed the folder elsewhere

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp config.example.json config.json
nano config.json   # set bot_token + chat_id; tweak URLs/price if needed

mkdir -p logs state
```

### Smoke-test once (recommended)

```bash
source .venv/bin/activate
python ps5_watcher.py --config config.json --once
tail -n 50 logs/ps5-watcher.log
```

You should see `CHECK` lines per product. Marketplace-only / third-party sellers must show `first_party=False` and `alertable=False`.

### Install as a systemd service

Edit `systemd/ps5-stock-watcher.service` if your username/path is not `/home/pi/ps5-stock-watcher`.

```bash
sudo cp systemd/ps5-stock-watcher.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ps5-stock-watcher
sudo systemctl status ps5-stock-watcher
journalctl -u ps5-stock-watcher -f
```

## Config

| Key | Purpose |
|-----|---------|
| `target_price` | Max price that may alert (USD) |
| `poll_interval_seconds.min/max` | Random jitter between polls (default 60–90s) |
| `products[]` | Model label, retailer (`walmart` / `amazon`), product URL |
| `telegram.*` | Bot token, chat id, enable flag |
| `log.*` | Rotating log path/size |
| `state_file` | Remembers “already alerted” until stock/price/seller clears |
| `backoff.*` | Exponential backoff when blocked (403/captcha/etc.) |

Update product URLs in config if Walmart/Amazon change item IDs.

## Behavior notes

- **Deduping:** after an alert fires for a product id, further alerts are suppressed until that listing is no longer alertable (OOS, above target, or not first-party). Then it re-arms for the next restock.
- **Blocks:** 403 / captcha / `/blocked` pages trigger logged exponential backoff per retailer instead of hammering.
- **Logs:** every check is appended to the rotating log (`timestamp`, seller, price, `lowest_first_party_price` when Walmart itself is selling).
- **Offline fixtures:** `python ps5_watcher.py --config config.json --once --fixtures tests/fixture_map.json` parses saved third-party pages without hitting the network.

## Layout

```
ps5-stock-watcher/
  ps5_watcher.py
  config.example.json
  requirements.txt
  systemd/ps5-stock-watcher.service
  tests/fixtures/…
  README.md
```
