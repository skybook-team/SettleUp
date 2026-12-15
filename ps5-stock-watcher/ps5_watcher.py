#!/usr/bin/env python3
"""
PS5 stock watcher — Walmart + Amazon, watch-and-alert only.

Polls configured product URLs, alerts via email (or optional Telegram) when:
  - price <= target_price
  - seller is the retailer itself (Walmart.com / Amazon.com)
  - item appears in stock / addable to cart

Designed to run on a schedule (e.g. GitHub Actions) with --once.
Does NOT log into retailer accounts, add to cart, or attempt checkout.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import smtplib
import ssl
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlparse

import requests
from bs4 import BeautifulSoup

USER_AGENTS = [
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
]

WALMART_FIRST_PARTY = re.compile(
    r"^\s*(walmart(\.com)?|wal-?mart)\s*$", re.IGNORECASE
)
AMAZON_FIRST_PARTY = re.compile(
    r"^\s*(amazon\.com|amazon)\s*$", re.IGNORECASE
)
AMAZON_SELLER_ID_FIRST_PARTY = {"ATVPDKIKX0DER"}

PRICE_RE = re.compile(r"\$?\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{2})?|[0-9]+(?:\.[0-9]{2})?)")


@dataclass
class CheckResult:
    product_id: str
    model: str
    retailer: str
    url: str
    timestamp: str
    ok: bool
    blocked: bool = False
    http_status: Optional[int] = None
    seller: Optional[str] = None
    price: Optional[float] = None
    in_stock: bool = False
    first_party: bool = False
    alertable: bool = False
    detail: str = ""
    lowest_first_party_price: Optional[float] = None


@dataclass
class BackoffState:
    seconds: float = 0.0
    until: float = 0.0


@dataclass
class Watcher:
    config: dict[str, Any]
    base_dir: Path
    session: requests.Session = field(default_factory=requests.Session)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("ps5_watcher"))
    alert_state: dict[str, Any] = field(default_factory=dict)
    backoff: dict[str, BackoffState] = field(default_factory=dict)
    ua_index: int = 0

    # --- setup -----------------------------------------------------------------

    @classmethod
    def from_config(cls, config_path: Path) -> "Watcher":
        config = json.loads(config_path.read_text(encoding="utf-8"))
        base_dir = config_path.resolve().parent
        w = cls(config=config, base_dir=base_dir)
        w._setup_logging()
        w._configure_egress()
        w.alert_state = w._load_state()
        return w

    def _configure_egress(self) -> None:
        """Optional residential/proxy egress (GitHub Actions IPs get blocked by Walmart)."""
        proxy = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("PS5_WATCHER_PROXY_URL")
            or (self.config.get("proxy_url") or "")
        ).strip()
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})
            self.logger.info("Using HTTP(S) proxy for retailer fetches")

        scraper_key = (
            os.environ.get("SCRAPERAPI_KEY")
            or os.environ.get("PS5_WATCHER_SCRAPERAPI_KEY")
            or ""
        ).strip()
        # Prefer env; allow config fallback for local runs only
        if not scraper_key:
            scraper_key = str(
                (self.config.get("scraperapi_key") or "")
            ).strip()
        self._scraperapi_key = scraper_key
        if scraper_key:
            self.logger.info(
                "ScraperAPI enabled for blocked retailers (Walmart)"
            )

    def _proxied_url(self, url: str, retailer: str) -> str:
        """Route Walmart through ScraperAPI when a key is configured."""
        key = getattr(self, "_scraperapi_key", "") or ""
        if not key:
            return url
        # Amazon usually works from Actions; only wrap retailers that need it
        use_for = {
            r.strip().lower()
            for r in (
                os.environ.get("SCRAPERAPI_RETAILERS")
                or "walmart"
            ).split(",")
            if r.strip()
        }
        if retailer.lower() not in use_for:
            return url
        return (
            "https://api.scraperapi.com/"
            f"?api_key={quote(key, safe='')}"
            f"&url={quote(url, safe='')}"
            "&country_code=us"
        )

    def _resolve(self, path_str: str) -> Path:
        p = Path(path_str)
        return p if p.is_absolute() else self.base_dir / p

    def _setup_logging(self) -> None:
        log_cfg = self.config.get("log", {})
        log_path = self._resolve(log_cfg.get("file", "logs/ps5-watcher.log"))
        log_path.parent.mkdir(parents=True, exist_ok=True)

        logger = logging.getLogger("ps5_watcher")
        logger.setLevel(logging.INFO)
        logger.handlers.clear()

        fmt = logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )
        # Use UTC-ish local machine time; asctime uses local. Force ISO via converter.
        logging.Formatter.converter = time.gmtime

        rh = RotatingFileHandler(
            log_path,
            maxBytes=int(log_cfg.get("max_bytes", 1_048_576)),
            backupCount=int(log_cfg.get("backup_count", 5)),
            encoding="utf-8",
        )
        rh.setFormatter(fmt)
        logger.addHandler(rh)

        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
        self.logger = logger

    def _state_path(self) -> Path:
        return self._resolve(self.config.get("state_file", "state/alert_state.json"))

    def _load_state(self) -> dict[str, Any]:
        path = self._state_path()
        if not path.exists():
            return {"products": {}}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {"products": {}}

    def _save_state(self) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.alert_state, indent=2), encoding="utf-8")

    # --- HTTP ------------------------------------------------------------------

    def _headers(self, url: str) -> dict[str, str]:
        ua = USER_AGENTS[self.ua_index % len(USER_AGENTS)]
        self.ua_index += 1
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        return {
            "User-Agent": ua,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;"
                "q=0.9,image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Ch-Ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Referer": origin + "/",
        }

    def _is_blocked_response(self, resp: requests.Response) -> bool:
        if resp.status_code in (403, 429, 503):
            return True
        if resp.status_code == 418:
            return True
        final = (resp.url or "").lower()
        if "/blocked" in final or "captcha" in final or "checkpoint" in final:
            return True
        text_head = resp.text[:4000].lower() if resp.text else ""
        block_markers = (
            "robot or human",
            "access denied",
            "automated access",
            "to discuss automated access",
            "api-services-support@amazon.com",
            "validateCaptcha",
            "/blocked?",
        )
        return any(m.lower() in text_head for m in block_markers)

    def _apply_backoff(self, key: str, reason: str) -> None:
        cfg = self.config.get("backoff", {})
        initial = float(cfg.get("initial_seconds", 60))
        maximum = float(cfg.get("max_seconds", 1800))
        multiplier = float(cfg.get("multiplier", 2.0))
        state = self.backoff.get(key) or BackoffState()
        if state.seconds <= 0:
            state.seconds = initial
        else:
            state.seconds = min(maximum, state.seconds * multiplier)
        state.until = time.time() + state.seconds
        self.backoff[key] = state
        self.logger.warning(
            "BLOCKED/backoff retailer=%s reason=%s sleep_s=%.0f until_epoch=%.0f",
            key,
            reason,
            state.seconds,
            state.until,
        )

    def _clear_backoff(self, key: str) -> None:
        if key in self.backoff and self.backoff[key].seconds > 0:
            self.logger.info("Backoff cleared for retailer=%s", key)
        self.backoff[key] = BackoffState()

    def _in_backoff(self, key: str) -> bool:
        state = self.backoff.get(key)
        return bool(state and time.time() < state.until)

    def fetch(self, url: str, retailer: str) -> tuple[Optional[requests.Response], Optional[str]]:
        if self._in_backoff(retailer):
            remaining = max(0, self.backoff[retailer].until - time.time())
            return None, f"in_backoff remaining_s={remaining:.0f}"

        # Warm homepage occasionally to look less bot-like (skip when using
        # ScraperAPI — each call costs a credit and the API already fetches HTML).
        using_scraper = bool(getattr(self, "_scraperapi_key", "") and
                             self._proxied_url(url, retailer) != url)
        if not using_scraper:
            try:
                home = f"https://www.{retailer}.com/"
                self.session.get(
                    home,
                    headers=self._headers(home),
                    timeout=self.config.get("request_timeout_seconds", 25),
                )
            except requests.RequestException as exc:
                self.logger.info(
                    "Homepage warm-up failed retailer=%s err=%s", retailer, exc
                )

        fetch_url = self._proxied_url(url, retailer)
        timeout = int(self.config.get("request_timeout_seconds", 25))
        if using_scraper:
            timeout = max(timeout, 45)
        try:
            resp = self.session.get(
                fetch_url,
                headers=self._headers(url),
                timeout=timeout,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            self._apply_backoff(retailer, f"request_error:{exc.__class__.__name__}")
            return None, f"request_error:{exc}"

        if self._is_blocked_response(resp):
            self._apply_backoff(
                retailer, f"http_{resp.status_code}_or_block_page"
            )
            if retailer == "walmart" and not getattr(self, "_scraperapi_key", ""):
                self.logger.warning(
                    "Walmart blocked datacenter IP. Add SCRAPERAPI_KEY "
                    "(or HTTPS_PROXY) Actions secret for residential egress."
                )
            return resp, "blocked"

        self._clear_backoff(retailer)
        return resp, None

    # --- parsers ---------------------------------------------------------------

    @staticmethod
    def _parse_price(value: Any) -> Optional[float]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip()
        m = PRICE_RE.search(text.replace("\xa0", " "))
        if not m:
            return None
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            return None

    def parse_walmart(self, html: str, product: dict[str, Any]) -> CheckResult:
        now = _utc_now()
        result = CheckResult(
            product_id=product["id"],
            model=product["model"],
            retailer="walmart",
            url=product["url"],
            timestamp=now,
            ok=True,
        )
        soup = BeautifulSoup(html, "lxml")
        product_json = self._walmart_product_json(soup, html)

        seller = None
        price = None
        in_stock = False
        catalog_seller_id = None

        if product_json:
            seller = (
                product_json.get("sellerDisplayName")
                or product_json.get("sellerName")
                or product_json.get("sellerId")
            )
            catalog_seller_id = product_json.get("catalogSellerId")
            price_info = product_json.get("priceInfo") or {}
            current = price_info.get("currentPrice") or {}
            price = self._parse_price(current.get("price"))
            status = (product_json.get("availabilityStatus") or "").upper()
            in_stock = status in {"IN_STOCK", "AVAILABLE", "LIMITED_STOCK"}
            if product_json.get("name"):
                # Keep configured model label; detail can carry page name
                result.detail = str(product_json.get("name"))[:120]

        # HTML fallbacks
        if seller is None:
            m = re.search(
                r"Sold and shipped by\s+([^<\n]+)",
                html,
                re.IGNORECASE,
            )
            if m:
                seller = BeautifulSoup(m.group(1), "lxml").get_text(" ", strip=True)

        if price is None:
            # Prefer visible current price near buy box if present
            for node in soup.select(
                '[data-automation-id="product-price"] '
                ".price-characteristic, "
                '[itemprop="price"], '
                'span[data-testid="price-wrap"]'
            ):
                price = self._parse_price(
                    node.get("content") or node.get_text(" ", strip=True)
                )
                if price is not None:
                    break

        if not in_stock:
            text_l = soup.get_text(" ", strip=True).lower()
            if "out of stock" in text_l:
                in_stock = False
            elif re.search(r"\badd to cart\b", text_l):
                # Only treat as stock signal if we also have a seller/price
                in_stock = seller is not None and price is not None

        first_party = self._is_walmart_first_party(seller, catalog_seller_id)
        result.seller = seller or "unknown"
        result.price = price
        result.in_stock = in_stock
        result.first_party = first_party
        if first_party and price is not None:
            result.lowest_first_party_price = price
        result.alertable = bool(
            first_party
            and in_stock
            and price is not None
            and price <= float(self.config["target_price"])
        )
        if not first_party:
            result.detail = (
                f"third_party_or_unknown seller={result.seller!r}; "
                f"price={price}; in_stock={in_stock}"
            ).strip()
        elif not in_stock:
            result.detail = f"first_party_oos price={price}"
        elif price is None:
            result.detail = "first_party_missing_price"
        elif price > float(self.config["target_price"]):
            result.detail = f"first_party_above_target price={price}"
        else:
            result.detail = "ALERTABLE first_party in_stock at/under target"
        return result

    def _walmart_product_json(
        self, soup: BeautifulSoup, html: str
    ) -> Optional[dict[str, Any]]:
        script = soup.find("script", id="__NEXT_DATA__")
        raw = script.string if script and script.string else None
        if not raw:
            m = re.search(
                r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>',
                html,
                re.DOTALL,
            )
            raw = m.group(1) if m else None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None

        # Common Next.js PDP paths
        candidates = [
            ["props", "pageProps", "initialData", "data", "product"],
            ["props", "pageProps", "initialData", "data", "idml", "product"],
            ["props", "pageProps", "product"],
        ]
        for path in candidates:
            node: Any = data
            ok = True
            for key in path:
                if not isinstance(node, dict) or key not in node:
                    ok = False
                    break
                node = node[key]
            if ok and isinstance(node, dict) and (
                "sellerName" in node
                or "priceInfo" in node
                or "availabilityStatus" in node
            ):
                return node

        # Deep search as a last resort
        found: list[dict[str, Any]] = []

        def walk(obj: Any) -> None:
            if isinstance(obj, dict):
                if (
                    "availabilityStatus" in obj
                    and ("sellerName" in obj or "sellerDisplayName" in obj)
                    and "priceInfo" in obj
                ):
                    found.append(obj)
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)

        walk(data)
        return found[0] if found else None

    @staticmethod
    def _is_walmart_first_party(
        seller: Optional[str], catalog_seller_id: Any
    ) -> bool:
        if catalog_seller_id is not None:
            try:
                if int(catalog_seller_id) == 0:
                    return True
            except (TypeError, ValueError):
                if str(catalog_seller_id).strip() in {"0", "walmart"}:
                    return True
        if not seller:
            return False
        cleaned = seller.strip()
        if WALMART_FIRST_PARTY.match(cleaned):
            return True
        # Reject obvious marketplace phrasing
        if re.search(r"sold and shipped by\s+(?!walmart)", cleaned, re.I):
            return False
        return False

    def parse_amazon(self, html: str, product: dict[str, Any]) -> CheckResult:
        now = _utc_now()
        result = CheckResult(
            product_id=product["id"],
            model=product["model"],
            retailer="amazon",
            url=product["url"],
            timestamp=now,
            ok=True,
        )
        soup = BeautifulSoup(html, "lxml")

        # Buy-box seller signals
        seller = None
        merchant_info = soup.select_one("#merchant-info")
        if merchant_info:
            text = " ".join(merchant_info.get_text(" ", strip=True).split())
            m = re.search(
                r"(?:sold by|Ships from and sold by)\s+([^.(]+)",
                text,
                re.IGNORECASE,
            )
            if m:
                seller = m.group(1).strip()
            elif "amazon" in text.lower():
                seller = "Amazon.com"

        seller_link = soup.select_one("#sellerProfileTriggerId")
        if seller_link and not seller:
            seller = seller_link.get_text(" ", strip=True)

        # Tabular buybox (Ships from / Sold by)
        tabular = " ".join(
            el.get_text(" ", strip=True)
            for el in soup.select("#tabular-buybox, .tabular-buybox-text")
        )
        if tabular and not seller:
            m = re.search(r"Sold by\s+([^\n]+)", tabular, re.IGNORECASE)
            if m:
                seller = m.group(1).strip()

        # Merchant id in page data
        merchant_ids = set(re.findall(r'"merchantId"\s*:\s*"([^"]+)"', html))
        smid = re.search(r"[?&]smid=([A-Z0-9]+)", html)
        if smid:
            merchant_ids.add(smid.group(1))

        add_to_cart = soup.select_one("#add-to-cart-button") is not None
        see_all_only = (
            soup.select_one("#buybox-see-all-buying-choices-announce") is not None
            or soup.select_one("#buybox-see-all-buying-choices") is not None
        ) and not add_to_cart

        avail_el = soup.select_one("#availability")
        avail_text = (
            " ".join(avail_el.get_text(" ", strip=True).split()).lower()
            if avail_el
            else ""
        )
        unavailable = any(
            x in avail_text
            for x in ("currently unavailable", "out of stock", "not available")
        )
        in_stock_text = bool(re.search(r"\bin stock\b", avail_text))

        # Price from buy box only (avoid related-product carousels)
        price = None
        for sel in (
            "#corePrice_feature_div .a-price .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen",
            "#priceblock_ourprice",
            "#priceblock_dealprice",
            "#apex_desktop .a-price .a-offscreen",
        ):
            el = soup.select_one(sel)
            if el:
                price = self._parse_price(el.get_text(" ", strip=True))
                if price is not None:
                    break

        first_party = False
        if seller and AMAZON_FIRST_PARTY.match(seller.strip()):
            first_party = True
        if merchant_ids & AMAZON_SELLER_ID_FIRST_PARTY:
            first_party = True
            seller = seller or "Amazon.com"
        # Ships from and sold by Amazon.com classic phrase
        if re.search(
            r"ships from and sold by\s+amazon\.com", html, re.IGNORECASE
        ):
            first_party = True
            seller = seller or "Amazon.com"

        # Marketplace-only buy box: "See All Buying Options" without ATC
        if see_all_only:
            first_party = False
            seller = seller or "marketplace_only"
            in_stock = False
        else:
            in_stock = add_to_cart and not unavailable and (
                in_stock_text or add_to_cart
            )

        result.seller = seller or ("marketplace_only" if see_all_only else "unknown")
        result.price = price
        result.in_stock = bool(in_stock)
        result.first_party = first_party
        if first_party and price is not None:
            result.lowest_first_party_price = price
        result.alertable = bool(
            first_party
            and result.in_stock
            and price is not None
            and price <= float(self.config["target_price"])
        )

        if see_all_only:
            result.detail = (
                "marketplace_only (See All Buying Options; no Amazon add-to-cart)"
            )
        elif not first_party:
            result.detail = (
                f"third_party_or_unknown seller={result.seller!r}; "
                f"price={price}; in_stock={result.in_stock}"
            )
        elif not result.in_stock:
            result.detail = f"first_party_oos price={price}"
        elif price is None:
            result.detail = "first_party_missing_price"
        elif price > float(self.config["target_price"]):
            result.detail = f"first_party_above_target price={price}"
        else:
            result.detail = "ALERTABLE first_party in_stock at/under target"
        return result

    def parse_html(self, html: str, product: dict[str, Any]) -> CheckResult:
        retailer = product["retailer"].lower()
        if retailer == "walmart":
            return self.parse_walmart(html, product)
        if retailer == "amazon":
            return self.parse_amazon(html, product)
        raise ValueError(f"Unsupported retailer: {retailer}")

    # --- alerts / state --------------------------------------------------------

    def _product_state(self, product_id: str) -> dict[str, Any]:
        products = self.alert_state.setdefault("products", {})
        return products.setdefault(
            product_id,
            {"alert_armed": True, "last_alert_at": None, "last_status": None},
        )

    def update_alert_arming(self, result: CheckResult) -> None:
        """
        Once per restock event: after alerting, disarm until the listing is
        no longer alertable (OOS, above target, or not first-party).
        """
        st = self._product_state(result.product_id)
        if result.alertable:
            # stay disarmed until condition clears if we already alerted
            pass
        else:
            if not st.get("alert_armed", True):
                self.logger.info(
                    "Re-arming alerts for %s (condition cleared: %s)",
                    result.product_id,
                    result.detail,
                )
            st["alert_armed"] = True
        st["last_status"] = {
            "timestamp": result.timestamp,
            "alertable": result.alertable,
            "first_party": result.first_party,
            "in_stock": result.in_stock,
            "price": result.price,
            "seller": result.seller,
            "detail": result.detail,
        }
        self._save_state()

    def maybe_alert(self, result: CheckResult) -> bool:
        st = self._product_state(result.product_id)
        self.update_alert_arming(result)
        if not result.alertable:
            return False
        if not st.get("alert_armed", True):
            self.logger.info(
                "Suppressing duplicate alert for %s (waiting for restock cycle)",
                result.product_id,
            )
            return False

        sent = self.send_alert(result)
        if sent:
            st["alert_armed"] = False
            st["last_alert_at"] = result.timestamp
            self._save_state()
            self.logger.info("Alert sent and disarmed for %s", result.product_id)
        return sent

    def send_alert(self, result: CheckResult) -> bool:
        channel = (self.config.get("alert_channel") or "email").strip().lower()
        if channel == "telegram":
            return self.send_telegram(result)
        if channel == "email":
            return self.send_email(result)
        self.logger.error("Unknown alert_channel=%r (use telegram or email)", channel)
        return False

    def _alert_body(self, result: CheckResult) -> tuple[str, str]:
        subject = f"PS5 in stock: {result.model} @ ${result.price:.2f}"
        body = (
            "PS5 STOCK ALERT\n\n"
            f"Model: {result.model}\n"
            f"Price: ${result.price:.2f}\n"
            f"Seller: {result.seller}\n"
            f"Link: {result.url}\n"
            f"Time (UTC): {result.timestamp}\n\n"
            "Source: watch-and-alert only (no auto-buy)"
        )
        return subject, body

    def send_telegram(self, result: CheckResult) -> bool:
        tg = self.config.get("telegram") or {}
        if not tg.get("enabled", True):
            self.logger.info("Telegram disabled; skipping send for %s", result.product_id)
            return False

        token = (
            os.environ.get("TELEGRAM_BOT_TOKEN")
            or os.environ.get("PS5_WATCHER_TELEGRAM_BOT_TOKEN")
            or (tg.get("bot_token") or "")
        ).strip()
        chat_id = str(
            os.environ.get("TELEGRAM_CHAT_ID")
            or os.environ.get("PS5_WATCHER_TELEGRAM_CHAT_ID")
            or (tg.get("chat_id") or "")
        ).strip()

        if (
            not token
            or token.startswith("REPLACE_")
            or not chat_id
            or chat_id.startswith("REPLACE_")
        ):
            self.logger.error(
                "Telegram credentials missing — set TELEGRAM_BOT_TOKEN and "
                "TELEGRAM_CHAT_ID (GitHub Actions secrets) or telegram.* in config"
            )
            return False

        _, body = self._alert_body(result)
        api = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            resp = self.session.post(
                api,
                json={
                    "chat_id": chat_id,
                    "text": body,
                    "disable_web_page_preview": False,
                },
                timeout=20,
            )
            if resp.status_code != 200:
                self.logger.error(
                    "Telegram send failed status=%s body=%s",
                    resp.status_code,
                    resp.text[:300],
                )
                return False
            return True
        except requests.RequestException as exc:
            self.logger.error("Telegram send error: %s", exc)
            return False

    def send_email(self, result: CheckResult) -> bool:
        mail = self.config.get("email") or {}
        if not mail.get("enabled", True):
            self.logger.info("Email disabled; skipping send for %s", result.product_id)
            return False

        backend = (mail.get("backend") or "smtp").strip().lower()
        if backend == "file":
            return self._queue_email_alert(result, mail)

        host = (
            os.environ.get("SMTP_HOST")
            or os.environ.get("PS5_WATCHER_SMTP_HOST")
            or (mail.get("smtp_host") or "")
        ).strip() or "smtp.gmail.com"
        port = int(
            os.environ.get("SMTP_PORT")
            or os.environ.get("PS5_WATCHER_SMTP_PORT")
            or mail.get("smtp_port")
            or 587
        )
        username = (
            os.environ.get("SMTP_USERNAME")
            or os.environ.get("PS5_WATCHER_SMTP_USERNAME")
            or (mail.get("username") or "")
        ).strip()
        # Prefer env var so secrets stay out of config.json
        password = (
            os.environ.get("SMTP_PASSWORD")
            or os.environ.get("PS5_WATCHER_EMAIL_PASSWORD")
            or (mail.get("password") or "")
        ).strip()
        from_addr = (
            os.environ.get("EMAIL_FROM")
            or os.environ.get("PS5_WATCHER_EMAIL_FROM")
            or (mail.get("from_address") or "")
            or username
        ).strip()
        to_raw = (
            os.environ.get("EMAIL_TO")
            or os.environ.get("PS5_WATCHER_EMAIL_TO")
            or ""
        ).strip()
        if to_raw:
            to_addrs = [a.strip() for a in to_raw.split(",") if a.strip()]
        else:
            to_addrs = mail.get("to_addresses") or []
            if isinstance(to_addrs, str):
                to_addrs = [to_addrs]
            to_addrs = [a.strip() for a in to_addrs if str(a).strip()]
        use_tls = bool(mail.get("use_tls", True))
        use_ssl = bool(mail.get("use_ssl", False))

        missing = []
        if not host or host.startswith("REPLACE_"):
            missing.append("SMTP_HOST / smtp_host")
        if not username or username.startswith("REPLACE_"):
            missing.append("SMTP_USERNAME")
        if not password or password.startswith("REPLACE_"):
            missing.append("SMTP_PASSWORD (Gmail App Password)")
        if not from_addr or from_addr.startswith("REPLACE_"):
            missing.append("EMAIL_FROM")
        if not to_addrs or any(a.startswith("REPLACE_") for a in to_addrs):
            missing.append("EMAIL_TO")
        if missing:
            self.logger.error(
                "Email credentials missing/placeholder (%s) — cannot send alert. "
                "Set GitHub Actions secrets SMTP_USERNAME, SMTP_PASSWORD, "
                "EMAIL_FROM, EMAIL_TO (and optional SMTP_HOST)",
                ", ".join(missing),
            )
            return False

        subject, body = self._alert_body(result)
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = ", ".join(to_addrs)
        msg.set_content(body)

        try:
            if use_ssl:
                context = ssl.create_default_context()
                with smtplib.SMTP_SSL(host, port, timeout=30, context=context) as smtp:
                    smtp.login(username, password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=30) as smtp:
                    if use_tls:
                        context = ssl.create_default_context()
                        smtp.starttls(context=context)
                    smtp.login(username, password)
                    smtp.send_message(msg)
            return True
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            self.logger.error("Email send error: %s", exc)
            return False

    def _queue_email_alert(self, result: CheckResult, mail: dict[str, Any]) -> bool:
        """Queue alert for an external mailer (e.g. connected Gmail) to deliver."""
        path = self._resolve(
            mail.get("queue_file") or "state/pending_email_alerts.jsonl"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        subject, body = self._alert_body(result)
        to_addrs = mail.get("to_addresses") or []
        if isinstance(to_addrs, str):
            to_addrs = [to_addrs]
        record = {
            "queued_at": _utc_now(),
            "product_id": result.product_id,
            "model": result.model,
            "price": result.price,
            "seller": result.seller,
            "url": result.url,
            "timestamp": result.timestamp,
            "to_addresses": [a.strip() for a in to_addrs if str(a).strip()],
            "subject": subject,
            "body": body,
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        self.logger.info("Queued email alert for %s at %s", result.product_id, path)
        return True

    # --- check loop ------------------------------------------------------------

    def check_product(
        self, product: dict[str, Any], html_override: Optional[str] = None
    ) -> CheckResult:
        retailer = product["retailer"].lower()
        now = _utc_now()

        if html_override is not None:
            result = self.parse_html(html_override, product)
            self._log_result(result)
            self.maybe_alert(result)
            return result

        resp, err = self.fetch(product["url"], retailer)
        if err == "blocked":
            result = CheckResult(
                product_id=product["id"],
                model=product["model"],
                retailer=retailer,
                url=product["url"],
                timestamp=now,
                ok=False,
                blocked=True,
                http_status=resp.status_code if resp is not None else None,
                detail="blocked_or_challenged",
            )
            self._log_result(result)
            return result
        if resp is None:
            in_backoff = bool(err and err.startswith("in_backoff"))
            result = CheckResult(
                product_id=product["id"],
                model=product["model"],
                retailer=retailer,
                url=product["url"],
                timestamp=now,
                ok=False,
                blocked=in_backoff,
                detail=err or "fetch_failed",
            )
            self._log_result(result)
            return result

        if resp.status_code >= 400:
            result = CheckResult(
                product_id=product["id"],
                model=product["model"],
                retailer=retailer,
                url=product["url"],
                timestamp=now,
                ok=False,
                http_status=resp.status_code,
                detail=f"http_error_{resp.status_code}",
            )
            self._log_result(result)
            return result

        result = self.parse_html(resp.text, product)
        result.http_status = resp.status_code
        self._log_result(result)
        self.maybe_alert(result)
        return result

    def _log_result(self, result: CheckResult) -> None:
        # Required: every check logs timestamp + lowest Walmart-sold (first-party) price
        self.logger.info(
            "CHECK id=%s model=%s retailer=%s ok=%s blocked=%s status=%s "
            "seller=%r price=%s first_party=%s in_stock=%s alertable=%s "
            "lowest_first_party_price=%s detail=%s",
            result.product_id,
            result.model,
            result.retailer,
            result.ok,
            result.blocked,
            result.http_status,
            result.seller,
            result.price,
            result.first_party,
            result.in_stock,
            result.alertable,
            result.lowest_first_party_price,
            result.detail,
        )

    def run_once(
        self, fixture_map: Optional[dict[str, Path]] = None
    ) -> list[CheckResult]:
        results: list[CheckResult] = []
        walmart_fp_prices: list[float] = []
        for product in self.config.get("products", []):
            html = None
            if fixture_map and product["id"] in fixture_map:
                html = fixture_map[product["id"]].read_text(
                    encoding="utf-8", errors="replace"
                )
            result = self.check_product(product, html_override=html)
            results.append(result)
            if (
                result.retailer == "walmart"
                and result.lowest_first_party_price is not None
            ):
                walmart_fp_prices.append(result.lowest_first_party_price)
            # small polite gap between product fetches
            if html is None:
                time.sleep(random.uniform(1.5, 4.0))

        lowest = min(walmart_fp_prices) if walmart_fp_prices else None
        self.logger.info(
            "SUMMARY timestamp=%s lowest_walmart_first_party_price=%s "
            "alerts=%s blocked=%s",
            _utc_now(),
            lowest,
            sum(1 for r in results if r.alertable),
            sum(1 for r in results if r.blocked),
        )
        return results

    def run_forever(self) -> None:
        poll = self.config.get("poll_interval_seconds", {})
        lo = float(poll.get("min", 60))
        hi = float(poll.get("max", 90))
        if hi < lo:
            lo, hi = hi, lo
        self.logger.info(
            "Starting PS5 watcher target_price=%s poll=%s-%ss products=%d",
            self.config.get("target_price"),
            lo,
            hi,
            len(self.config.get("products", [])),
        )
        while True:
            try:
                self.run_once()
            except Exception:
                self.logger.exception("Unhandled error during poll cycle")
            delay = random.uniform(lo, hi)
            self.logger.info("Sleeping %.1fs until next poll", delay)
            time.sleep(delay)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PS5 stock watcher (watch-and-alert only)")
    parser.add_argument(
        "--config",
        default="config.json",
        help="Path to config.json (default: ./config.json)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single poll cycle and exit",
    )
    parser.add_argument(
        "--fixtures",
        default=None,
        help=(
            "Optional JSON map of product_id -> HTML fixture path, "
            "for offline/parser verification"
        ),
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Write one JSON summary of a --once run to this path",
    )
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    if not config_path.exists():
        print(
            f"Config not found: {config_path}\n"
            "Run ./install.sh (recommended) or copy config.example.json to config.json.",
            file=sys.stderr,
        )
        return 2

    watcher = Watcher.from_config(config_path)
    fixture_map = None
    if args.fixtures:
        raw = json.loads(Path(args.fixtures).read_text(encoding="utf-8"))
        fixture_map = {}
        for k, v in raw.items():
            p = Path(v)
            if not p.is_absolute():
                p = watcher.base_dir / p
            fixture_map[k] = p

    if args.once or fixture_map is not None:
        results = watcher.run_once(fixture_map=fixture_map)
        if args.json_out:
            payload = {
                "timestamp": _utc_now(),
                "results": [asdict(r) for r in results],
                "alertable_count": sum(1 for r in results if r.alertable),
            }
            out = Path(args.json_out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        # Non-zero only on total failure of every check
        if results and all(not r.ok and r.blocked for r in results):
            return 1
        return 0

    watcher.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
