r"""
Electroplanet.ma scraper (Playwright).

Scrapes ALL pages and ALL products of each configured category.

Usage examples:
    python src\collectors\electroplanet_scraper.py                       # all categories, all pages
    python src\collectors\electroplanet_scraper.py --categories 1 2      # smartphones + laptops only
    python src\collectors\electroplanet_scraper.py --max-pages 2         # quick test (2 pages per URL)
    python src\collectors\electroplanet_scraper.py --headed              # watch the browser
    python src\collectors\electroplanet_scraper.py --bundled             # use Playwright's Chromium instead of Chrome
"""
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.collectors.base_scraper import (
    BaseScraper,
    compute_discount,
    normalize_promo_badge,
    normalize_url,
    parse_price,
)
from src.config import (
    CATEGORIES_CONFIG_ELECTROPLANET as CATEGORIES_CONFIG,
    HARD_PAGE_LIMIT,
    USE_CHROME_CHANNEL,
    get_retailer_info,
)

RETAILER_ID = 1
CARD_SELECTOR = "li.product-item, .products .product-item"

# --------------------------------------------------------------------------- #
# In-page JavaScript (one round-trip per page instead of hundreds)
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const txt = (root, sel) => { const el = root.querySelector(sel); return el ? clean(el.textContent) : ''; };
  const priceOf = el => {
    if (!el) return null;
    const holder = el.matches('[data-price-amount]')
      ? el
      : (el.closest('[data-price-amount]') || el.querySelector('[data-price-amount]'));
    return { amount: holder ? holder.getAttribute('data-price-amount') : null, text: clean(el.textContent) };
  };

  let nodes = Array.from(document.querySelectorAll('li.product-item'));
  if (!nodes.length) nodes = Array.from(document.querySelectorAll('.product-item'));

  return nodes.map(card => {
    const linkEl = card.querySelector('a.product-item-link')
      || card.querySelector('a.product-item-photo')
      || card.querySelector("a[href*='.html']");

    const prices = Array.from(card.querySelectorAll('.price')).filter(p => !p.closest('.old-price'));
    const badgeEl = card.querySelector('.badge-wrapper, .badge, .product-label, .discount-percent');
    const visibleText = card.innerText || '';

    return {
      url: linkEl ? linkEl.href : null,
      name: txt(card, '.product-item-link') || txt(card, '.product-name'),
      brand: txt(card, '.brand'),
      ref: txt(card, '.ref'),
      old: priceOf(card.querySelector('.old-price .price')),
      special: priceOf(card.querySelector('.special-price .price')),
      normal: priceOf(prices[0]),
      badge: badgeEl ? clean(badgeEl.textContent) : '',
      outOfStock: !!card.querySelector('.stock.unavailable, .out-of-stock, .unavailable')
        || /rupture|indisponible|épuisé/i.test(visibleText),
    };
  });
}
"""

NEXT_URL_JS = r"""
() => {
  const a = document.querySelector('li.pages-item-next a, a.action.next');
  return a ? a.href : null;
}
"""

TOTAL_COUNT_JS = r"""
() => {
  const el = document.querySelector('.toolbar-amount');
  return el ? el.innerText : '';
}
"""

LOAD_MORE_JS = r"""
() => {
  const btn = document.querySelector(
    'button.load-more, a.load-more, .load-more button, .action.more, button[class*="load-more"], button[class*="show-more"]'
  );
  if (btn && btn.offsetParent !== null) { btn.click(); return true; }
  return false;
}
"""


def pick_price(node: Optional[Dict]) -> Optional[float]:
    """Prefer the machine-readable data-price-amount attribute, fall back to text."""
    if not node:
        return None
    amount = node.get("amount")
    if amount:
        try:
            return round(float(amount), 2)
        except ValueError:
            pass
    return parse_price(node.get("text"))


def extract_sku(url: str) -> Optional[str]:
    """Extract retailer SKU from URL (e.g. p3136086 from /p3136086-smart-a6...)."""
    match = re.search(r"/(p\d+)-", url)
    return match.group(1) if match else None


def with_page_param(url: str, page_num: int) -> str:
    """Return url with ?p=<page_num> (Magento-style pagination)."""
    p = urlparse(url)
    query = dict(parse_qsl(p.query))
    query["p"] = str(page_num)
    return urlunparse(p._replace(query=urlencode(query)))


def parse_expected_total(toolbar_text: str) -> Optional[int]:
    """'1-12 de 125 articles' / '125 Articles' -> 125."""
    nums = [int(n) for n in re.findall(r"\d+", toolbar_text or "")]
    return max(nums) if nums else None


class ElectroplanetScraper(BaseScraper):
    RETAILER_ID = RETAILER_ID
    RETAILER_DISPLAY_NAME = "Electroplanet"
    DEFAULT_CSV_FILENAME = "electroplanet_products.csv"
    CATEGORIES_CONFIG = CATEGORIES_CONFIG
    CARD_SELECTOR = CARD_SELECTOR

    def __init__(
        self,
        headless: bool = True,
        max_pages_per_category: Optional[int] = None,
        delay_range: tuple = (1.0, 2.5),
        block_resources: bool = False,
        use_chrome_channel: bool = USE_CHROME_CHANNEL,
    ):
        super().__init__(
            headless=headless,
            max_pages_per_category=max_pages_per_category or HARD_PAGE_LIMIT,
            delay_range=delay_range,
            block_resources=block_resources,
            use_chrome_channel=use_chrome_channel,
        )

    def _open(self, page, url: str, retries: int = 3) -> bool:
        return self._open_page(
            page,
            url,
            retries=retries,
            nav_timeout=45000,
            wait_until="commit",
            selector_timeout=40000,
            check_404=False,
            hydrate_range=None,
            retry_backoff_ms=2000,
        )

    def _load_all_cards(self, page, max_rounds: int = 25) -> None:
        """Scroll and click any 'load more' button until card count stabilizes."""
        stable_rounds = 0
        last_count = 0
        for _ in range(max_rounds):
            count = len(page.query_selector_all(CARD_SELECTOR))
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            clicked = page.evaluate(LOAD_MORE_JS)
            page.wait_for_timeout(900 if clicked else 500)
            new_count = len(page.query_selector_all(CARD_SELECTOR))
            if new_count == count == last_count and not clicked:
                stable_rounds += 1
                if stable_rounds >= 2:
                    break
            else:
                stable_rounds = 0
            last_count = new_count
        page.evaluate("window.scrollTo(0, 0)")

    @staticmethod
    def _build_record(
        row: Dict, category_id: int, category_name: str, retailer_info: Optional[Dict] = None
    ) -> Optional[Dict]:
        url = row.get("url")
        if not url or not url.startswith("http"):
            return None

        special = pick_price(row.get("special"))
        old = pick_price(row.get("old"))
        normal = pick_price(row.get("normal"))

        current_price = special if special else normal
        if current_price is None or current_price <= 0:
            return None

        regular_price = old if (old and old >= current_price) else current_price
        discount = compute_discount(current_price, regular_price, precision=2)

        brand = row.get("brand") or ""
        ref = row.get("ref") or ""
        name = row.get("retailer_name") or row.get("name") or f"{brand} {ref}".strip()
        if not brand and name:
            brand = name.split()[0].upper()

        badge = normalize_promo_badge(badge_text=(row.get("badge") or "").strip(), strict_badge_for_promo=True)
        info = retailer_info or get_retailer_info(RETAILER_ID)

        return BaseScraper.build_record_dict(
            retailer_info=info,
            category_id=category_id,
            category_name=category_name,
            brand=brand,
            model=ref or name,
            product_name=name,
            retailer_sku=extract_sku(url),
            product_url=url,
            regular_price=regular_price,
            current_price=current_price,
            discount_percentage=discount,
            promo_badge=badge,
            availability="Out of Stock" if row.get("outOfStock") else "In Stock",
        )

    def scrape_category_url(
        self, page, category_id: int, category_name: str, base_url: str, seen_urls: set
    ) -> List[Dict]:
        products: List[Dict] = []
        local_seen: set = set()
        current_url = base_url
        page_num = 1
        expected_total: Optional[int] = None

        while current_url and page_num <= self.max_pages:
            logger.info(f"[{category_name}] page {page_num}: {current_url}")

            if not self._open(page, current_url):
                logger.info(f"[{category_name}] no product cards on page {page_num}, stopping.")
                break

            self._load_all_cards(page)

            if expected_total is None:
                expected_total = parse_expected_total(page.evaluate(TOTAL_COUNT_JS))
                if expected_total:
                    logger.info(f"[{category_name}] site reports ~{expected_total} products for this URL")

            rows = page.evaluate(EXTRACT_JS)
            page_urls = {normalize_url(r["url"]) for r in rows if r.get("url")}
            if not page_urls - local_seen:
                logger.info(f"[{category_name}] page {page_num} has no new products -> last page reached.")
                break
            local_seen |= page_urls

            added = 0
            info = self.retailer_info
            for row in rows:
                record = self._build_record(row, category_id, category_name, retailer_info=info)
                if not record:
                    continue
                key = normalize_url(record["product_url"])
                if key in seen_urls:
                    continue
                seen_urls.add(key)
                products.append(record)
                added += 1
            logger.info(f"[{category_name}] page {page_num}: {len(rows)} cards, {added} new products")

            if expected_total and len(local_seen) >= expected_total:
                break

            next_url = page.evaluate(NEXT_URL_JS)
            if next_url:
                if normalize_url(next_url) == normalize_url(current_url) and next_url == current_url:
                    break
            else:
                next_url = with_page_param(base_url, page_num + 1)

            current_url = next_url
            page_num += 1
            self._polite_pause(page)

        if expected_total and len(local_seen) < expected_total:
            logger.warning(
                f"[{category_name}] collected {len(local_seen)} of ~{expected_total} announced products for {base_url}"
            )
        return products


def main() -> None:
    ElectroplanetScraper.run_cli("Scrape Electroplanet.ma products")


if __name__ == "__main__":
    main()
