# SettleUp

Includes a **PS5 stock watcher** under [`ps5-stock-watcher/`](ps5-stock-watcher/), scheduled via GitHub Actions with email alerts.

See [`ps5-stock-watcher/README.md`](ps5-stock-watcher/README.md).

Required Actions secrets: `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`, `EMAIL_TO`.  
For Walmart from Actions (datacenter IPs are blocked): also add `SCRAPERAPI_KEY` or `HTTPS_PROXY`.
