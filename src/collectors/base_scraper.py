"""
Shared base scraper and common utilities for all Playwright retailer collectors.

Centralizes:
- Playwright browser/context launch, resource blocking, polite delays, and page loading retries
- Standard price parsing, URL normalization, promo badge normalization, and availability checks
- Shared canonical brand lookup backed by src/cleaning/rules.json
- Standardized CSV export and argparse CLI boilerplate
"""
import argparse
import csv
import random
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

from loguru import logger
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from src.cleaning.rules_loader import load_rules
from src.config import (
    DATA_DIR,
    DEFAULT_LOCALE,
    DEFAULT_TIMEZONE,
    DEFAULT_USER_AGENT,
    FIELDNAMES,
    USE_CHROME_CHANNEL,
    get_retailer_info,
    resolve_targets,
)

# Canonical brand list loaded from central rules.json (single source of truth)
KNOWN_BRANDS: List[str] = list(load_rules()["parser"]["brands"])

_NON_PROMO_BADGE_KEYWORDS = tuple(load_rules()["enricher"]["non_promo_keywords"])
_PROMO_BADGE_RULES = list(load_rules()["enricher"]["promo_badge_rules"])


# --------------------------------------------------------------------------- #
# Shared Parsing & URL Utilities
# --------------------------------------------------------------------------- #
def parse_price(price_str: Optional[str]) -> Optional[float]:
    """Parse Moroccan Dirham price strings like '3 599 DH', '1,849.00 Dhs', or '10 499,00 MAD'."""
    if not price_str:
        return None
    try:
        s = re.sub(r"[^\d,\.]", "", str(price_str))
        if not s:
            return None

        has_comma, has_dot = "," in s, "." in s
        if has_comma and has_dot:
            decimal_sep = "," if s.rfind(",") > s.rfind(".") else "."
            thousands_sep = "." if decimal_sep == "," else ","
            s = s.replace(thousands_sep, "").replace(decimal_sep, ".")
        elif has_comma or has_dot:
            sep = "," if has_comma else "."
            parts = s.split(sep)
            if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
                s = parts[0] + "." + parts[1]
            else:
                s = "".join(parts)
        return round(float(s), 2)
    except Exception as e:
        logger.debug(f"Could not parse price '{price_str}': {e}")
        return None


def normalize_url(url: str) -> str:
    """Strip query string and fragment for canonical product deduplication."""
    p = urlparse(url)
    return urlunparse((p.scheme, p.netloc, p.path.rstrip("/"), "", "", ""))


def compute_discount(
    current_price: Optional[float],
    regular_price: Optional[float],
    precision: int = 2,
) -> float:
    """Calculate discount percentage when regular_price > current_price."""
    if regular_price and current_price and regular_price > current_price:
        return round(((regular_price - current_price) / regular_price) * 100, precision)
    return 0.0


_STOCK_NOISE_KEYWORDS = ("rupture", "en rupture", "épuisé", "epuise", "indisponible", "hors stock")
_BOT_BLOCK_TITLE_MARKERS = ("just a moment", "attention required", "access denied", "verify you are human")


class BlockedByAntiBotError(RuntimeError):
    """Raised when a target URL responds with HTTP 403/429 or an anti-bot challenge page."""


class ScraperCancelledError(RuntimeError):
    """Raised when an active scrape job is cancelled."""


def is_anti_bot_block(status: Optional[int], title: str) -> bool:
    """Return True when HTTP status or page title indicates an anti-bot/security block."""
    title_low = (title or "").lower()
    if status in (403, 429):
        return True
    return any(marker in title_low for marker in _BOT_BLOCK_TITLE_MARKERS)


def normalize_promo_badge(
    badge_text: str = "",
    context_text: str = "",
    strict_badge_for_promo: bool = False,
) -> Optional[str]:
    """
    Preserve genuine promotional campaigns ('Black Friday', 'Vente Flash', 'En Solde',
    'Exclusivité Web', 'Promo') while rejecting fulfillment/stock/freshness noise.
    """
    badge_low = (badge_text or "").strip().lower()
    combined_low = f"{badge_text or ''} {context_text or ''}".lower()

    if badge_low and any(kw in badge_low for kw in _NON_PROMO_BADGE_KEYWORDS):
        return None
    if any(kw in combined_low for kw in _STOCK_NOISE_KEYWORDS):
        return None

    for rule in _PROMO_BADGE_RULES:
        kws = rule["keywords"]
        if rule["badge"] == "Promo" and strict_badge_for_promo:
            target_text = badge_low
        elif rule["badge"] in ("Black Friday", "Vente Flash", "En Solde", "Exclusivité Web"):
            target_text = combined_low if context_text else badge_low
        else:
            target_text = badge_low or combined_low
        if target_text and any(kw in target_text for kw in kws):
            return rule["badge"]
    return None


def detect_availability(text: str, out_of_stock_flag: bool = False) -> str:
    """Standardize availability label to 'Out of Stock' or 'In Stock'."""
    if out_of_stock_flag:
        return "Out of Stock"
    if re.search(r"(?:hors\s+stock|rupture|épuisé|epuise|indisponible|victime\s+de\s+son\s+succès)", text or "", re.IGNORECASE):
        return "Out of Stock"
    return "In Stock"


def extract_brand_and_model_basic(
    name: str,
    meta_brand: str = "",
    known_brands: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """Basic scraper-side brand/model extraction (refined downstream by product_parser)."""
    brands = known_brands or KNOWN_BRANDS
    brand = (meta_brand or "").strip()
    if not brand:
        for kb in brands:
            if re.search(r"\b" + re.escape(kb) + r"\b", name, re.IGNORECASE):
                brand = kb
                break
    if not brand and name:
        brand = name.split()[0].strip().upper() if len(name.split()[0]) <= 3 else name.split()[0].strip()

    model = name
    if brand and name.lower().startswith(brand.lower()):
        model = name[len(brand):].lstrip(" -–—:·").strip() or name
    return brand, model


# --------------------------------------------------------------------------- #
# Base Scraper
# --------------------------------------------------------------------------- #
class BaseScraper(ABC):
    """Abstract base class for Playwright retailer scrapers."""

    RETAILER_ID: int = 0
    RETAILER_DISPLAY_NAME: str = ""
    DEFAULT_CSV_FILENAME: str = "products.csv"
    CATEGORIES_CONFIG: List[Dict] = []
    CARD_SELECTOR: str = ""

    def __init__(
        self,
        headless: bool = True,
        max_pages_per_category: Optional[int] = None,
        delay_range: tuple = (1.0, 2.5),
        block_resources: bool = False,
        use_chrome_channel: bool = USE_CHROME_CHANNEL,
    ):
        self.headless = headless
        self.max_pages = max_pages_per_category
        self.delay_range = delay_range
        self.block_resources = block_resources
        self.use_chrome_channel = use_chrome_channel
        self.blocked_urls: List[str] = []
        self._cancel_event = None

    def _check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise ScraperCancelledError("Scrape cancelled by request")

    @property
    def retailer_info(self) -> Dict:
        return get_retailer_info(self.RETAILER_ID)

    @property
    def base_url(self) -> str:
        return self.retailer_info["website_url"].rstrip("/")

    def _polite_pause(self, page) -> None:
        self._check_cancelled()
        total_ms = int(random.uniform(*self.delay_range) * 1000)
        if self._cancel_event is None:
            page.wait_for_timeout(total_ms)
            return
        remaining = total_ms
        while remaining > 0:
            self._check_cancelled()
            step = min(250, remaining)
            page.wait_for_timeout(step)
            remaining -= step
        self._check_cancelled()

    def _open_page(
        self,
        page,
        url: str,
        retries: int = 2,
        nav_timeout: int = 45000,
        wait_until: str = "domcontentloaded",
        selector_timeout: int = 10000,
        check_404: bool = True,
        hydrate_range: Optional[Tuple[int, int]] = (800, 1500),
        retry_backoff_ms: int = 1500,
    ) -> bool:
        """Load a listing page and wait for product cards."""
        for attempt in range(1, retries + 1):
            self._check_cancelled()
            try:
                response = page.goto(url, timeout=nav_timeout, wait_until=wait_until)
            except PlaywrightTimeout:
                logger.warning(f"Timeout loading {url} (attempt {attempt}/{retries})")
                page.wait_for_timeout(retry_backoff_ms * attempt)
                continue
            except Exception as e:
                logger.warning(f"Error loading {url} (attempt {attempt}/{retries}): {e}")
                page.wait_for_timeout(retry_backoff_ms * attempt)
                continue

            status = getattr(response, "status", None)
            title = (page.title() or "").lower()

            if is_anti_bot_block(status, title):
                if url not in self.blocked_urls:
                    self.blocked_urls.append(url)
                raise BlockedByAntiBotError(
                    f"Blocked by anti-bot verification on {url} (HTTP {status or 'unknown'}, title={title!r})"
                )

            if check_404 and (status == 404 or "404" in title or "introuvable" in title):
                return False

            try:
                page.wait_for_selector(self.CARD_SELECTOR, timeout=selector_timeout)
                if hydrate_range:
                    page.wait_for_timeout(random.randint(*hydrate_range))
                return True
            except PlaywrightTimeout:
                if page.query_selector(self.CARD_SELECTOR) is None and attempt == retries:
                    return False
                logger.debug(f"No product cards on {url} (attempt {attempt}/{retries})")
        return False

    @staticmethod
    def build_record_dict(
        retailer_info: Dict,
        category_id: int,
        category_name: str,
        brand: str,
        model: str,
        product_name: str,
        retailer_sku: Optional[str],
        product_url: str,
        regular_price: Optional[float],
        current_price: Optional[float],
        discount_percentage: float,
        promo_badge: Optional[str],
        availability: str,
        scraped_at: Optional[str] = None,
    ) -> Dict:
        """Construct a standardized product record matching config.FIELDNAMES."""
        return {
            "retailer_id": retailer_info["id"],
            "retailer_name": retailer_info["retailer_name"],
            "category_id": category_id,
            "category_name": category_name,
            "brand": brand,
            "model": model,
            "product_name": product_name,
            "retailer_sku": retailer_sku,
            "product_url": product_url,
            "regular_price": regular_price,
            "current_price": current_price,
            "discount_percentage": discount_percentage,
            "promo_badge": promo_badge,
            "availability": availability,
            "currency": retailer_info["currency"],
            "scraped_at": scraped_at or datetime.now(timezone.utc).isoformat(),
        }

    @abstractmethod
    def scrape_category_url(
        self, page, category_id: int, category_name: str, category_url: str, seen_urls: set
    ) -> List[Dict]:
        """Scrape all pages/items under a single category URL."""

    def run(self, category_ids: Optional[List[int]] = None) -> List[Dict]:
        """Launch Playwright browser, iterate over configured targets, and return scraped items."""
        targets = resolve_targets(self.CATEGORIES_CONFIG, category_ids)
        if category_ids and not targets:
            logger.error(f"No configured categories match IDs: {category_ids}")
            return []

        all_products: List[Dict] = []
        self.blocked_urls = []

        with sync_playwright() as p:
            logger.info("Launching browser...")
            launch_kwargs = dict(
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ],
            )
            if self.use_chrome_channel:
                launch_kwargs["channel"] = "chrome"

            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(
                user_agent=DEFAULT_USER_AGENT,
                locale=DEFAULT_LOCALE,
                timezone_id=DEFAULT_TIMEZONE,
                viewport={"width": 1920, "height": 1080},
            )

            if self.block_resources:
                context.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in {"image", "font", "media"}
                    else route.continue_(),
                )

            page = context.new_page()
            seen_urls: set = set()

            try:
                for cat in targets:
                    for url in cat["urls"]:
                        self._check_cancelled()
                        try:
                            prods = self.scrape_category_url(
                                page, cat["category_id"], cat["category_name"], url, seen_urls
                            )
                        except ScraperCancelledError:
                            raise
                        except BlockedByAntiBotError as e:
                            logger.error(f"[{cat['category_name']}] blocked on {url}: {e}")
                            continue
                        except Exception as e:
                            logger.error(f"[{cat['category_name']}] failed on {url}: {e}")
                            continue
                        all_products.extend(prods)
                        logger.success(
                            f"[{cat['category_name']}] {len(prods)} products from {url} "
                            f"(running total: {len(all_products)})"
                        )
            except KeyboardInterrupt:
                logger.warning("Interrupted by user - returning what has been collected so far.")
            finally:
                browser.close()

        display = self.RETAILER_DISPLAY_NAME or self.retailer_info.get("retailer_name", "Retailer")
        logger.info(f"Total products scraped from {display}: {len(all_products)}")
        return all_products

    @staticmethod
    def _write_csv(path: Path, products: List[Dict], append: bool = False) -> None:
        """Write rows to CSV. In append mode the header is written only for a new/empty file."""
        append_to_existing = append and path.exists() and path.stat().st_size > 0
        with open(
            path,
            mode="a" if append_to_existing else "w",
            newline="",
            encoding="utf-8" if append_to_existing else "utf-8-sig",
        ) as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            if not append_to_existing:
                writer.writeheader()
            writer.writerows(products)

    def save_to_csv(
        self, products: List[Dict], filename: Optional[str] = None, append: bool = True
    ) -> Path:
        """Save scraped rows to DATA_DIR/<filename>."""
        filepath = DATA_DIR / (filename or self.DEFAULT_CSV_FILENAME)
        if not products:
            logger.warning("No products to save.")
            return filepath

        self._write_csv(filepath, products, append=append)
        action = "Appended" if append else "Saved"
        logger.success(f"{action} {len(products)} products to {filepath}")
        return filepath

    @classmethod
    def run_cli(
        cls,
        description: str,
        scroll_mode: bool = False,
        extra_args_fn: Optional[Callable[[argparse.ArgumentParser], None]] = None,
        extra_kwargs_fn: Optional[Callable[[argparse.Namespace], Dict]] = None,
    ) -> None:
        """Shared CLI entrypoint for standalone collector execution."""
        parser = argparse.ArgumentParser(description=description)
        parser.add_argument("--categories", type=int, nargs="*", help="category_ids to scrape (default: all)")
        if scroll_mode:
            parser.add_argument(
                "--max-scrolls",
                "--max-pages",
                type=int,
                default=0,
                dest="max_scrolls",
                help="max infinite scrolls per category URL (0 = scroll until bottom)",
            )
        else:
            parser.add_argument("--max-pages", type=int, default=0, help="max pages per URL (0 = all pages)")
        parser.add_argument("--headed", action="store_true", help="show the browser window")
        browser_group = parser.add_mutually_exclusive_group()
        browser_group.add_argument("--chrome", action="store_true", help="use local Google Chrome instead of Playwright's Chromium")
        browser_group.add_argument("--bundled", action="store_true", help="use Playwright's Chromium (default)")
        parser.add_argument("--block-resources", action="store_true", help="block images/fonts/media")
        parser.add_argument("--overwrite", action="store_true", help="replace the CSV instead of appending to it")
        if extra_args_fn:
            extra_args_fn(parser)

        args = parser.parse_args()
        use_chrome = True if args.chrome else (False if args.bundled else USE_CHROME_CHANNEL)
        kwargs: Dict = {
            "headless": not args.headed,
            "block_resources": args.block_resources,
            "use_chrome_channel": use_chrome,
        }
        if scroll_mode:
            kwargs["max_scrolls"] = args.max_scrolls or None
        else:
            kwargs["max_pages_per_category"] = args.max_pages or None
        if extra_kwargs_fn:
            kwargs.update(extra_kwargs_fn(args))

        scraper = cls(**kwargs)
        data = scraper.run(category_ids=args.categories or None)
        out = scraper.save_to_csv(data, append=not args.overwrite)
        print(f"\nDone! {len(data)} products saved to: {out}")
