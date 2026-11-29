r"""
Jumia Morocco scraper (Playwright).

Scrapes ALL pages and ALL products across configured categories on Jumia.ma.

Usage examples:
    python src\collectors\jumia_scraper.py                       # all categories, all pages
    python src\collectors\jumia_scraper.py --categories 1 2      # smartphones + laptops only
    python src\collectors\jumia_scraper.py --max-pages 2         # quick test (2 pages per category)
    python src\collectors\jumia_scraper.py --headed              # watch the browser
    python src\collectors\jumia_scraper.py --bundled             # use Playwright's Chromium instead of Chrome
    python src\collectors\jumia_scraper.py --overwrite           # replace the CSV instead of appending
"""
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urldefrag, urlencode, urljoin, urlparse, urlunparse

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
    CATEGORIES_CONFIG_JUMIA as CATEGORIES_CONFIG,
    HARD_PAGE_LIMIT,
    USE_CHROME_CHANNEL,
    get_retailer_info,
)

RETAILER_ID = 2
CARD_SELECTOR = "article.prd, .c-prd"

# --------------------------------------------------------------------------- #
# In-page JavaScript extraction
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const txt = (root, sel) => { const el = root.querySelector(sel); return el ? clean(el.textContent) : ''; };

  const nodes = Array.from(document.querySelectorAll('article.prd, .c-prd'));

  return nodes.map(card => {
    const linkEl = card.querySelector('a.core') || card.querySelector('a[href]');
    const rawHref = linkEl ? linkEl.getAttribute('href') : null;
    const coreData = linkEl ? Object.assign({}, linkEl.dataset) : {};

    const prcEl = card.querySelector('.prc');
    const oldEl = card.querySelector('.old');
    const promoEl = card.querySelector('.tag, .bdg:not(._dsct), [class*="tag"], [class*="badge"]');
    const bdgEl = promoEl || card.querySelector('.bdg, .tag');
    const visibleText = card.innerText || '';

    return {
      href: rawHref,
      gtmBrand: coreData.gtmBrand || coreData.ga4Item_brand || '',
      gtmId: coreData.gtmId || coreData.ga4Item_id || '',
      gtmName: coreData.gtmName || coreData.ga4Item_name || '',
      name: txt(card, '.name') || txt(card, 'h3.name'),
      prcText: prcEl ? clean(prcEl.textContent) : '',
      oldText: oldEl ? clean(oldEl.textContent) : '',
      badge: bdgEl ? clean(bdgEl.textContent) : '',
      visibleText: clean(visibleText),
      outOfStock: !!card.querySelector('.out-of-stock, .unavailable')
        || /rupture|épuisé|indisponible/i.test(visibleText),
    };
  });
}
"""

NEXT_URL_JS = r"""
() => {
  const a = document.querySelector(
    'a[aria-label="Page suivante"], a[aria-label="Next Page"], a.pg[aria-label="Page suivante"]'
  );
  return a ? a.getAttribute('href') : null;
}
"""

TOTAL_COUNT_JS = r"""
() => {
  const m = (document.body.innerText || '').match(/\d[\d\s.,]*\s*produits?\s+trouv/i);
  return m ? m[0] : '';
}
"""


def extract_sku(url: str, gtm_id: str = "") -> Optional[str]:
    """Extract SKU from data attributes or URL."""
    if gtm_id:
        return gtm_id
    match = re.search(r"-([a-zA-Z0-9]+)\.html", url)
    return match.group(1) if match else None


def same_listing_page(url_a: str, url_b: str) -> bool:
    """Compare two LISTING pages ignoring only #fragment."""
    return urldefrag(url_a)[0] == urldefrag(url_b)[0]


def with_page_param(url: str, page_num: int) -> str:
    """Return url with ?page=<page_num>#catalog-listing (Jumia pagination)."""
    p = urlparse(url)
    query = dict(parse_qsl(p.query))
    query["page"] = str(page_num)
    return urlunparse(p._replace(query=urlencode(query), fragment="catalog-listing"))


def parse_expected_total(text: str) -> Optional[int]:
    """'483 produits trouvés' -> 483."""
    match = re.search(r"(\d[\d\s\.,]*)\s*produit", text or "", re.IGNORECASE)
    if match:
        num_str = re.sub(r"\D", "", match.group(1))
        return int(num_str) if num_str else None
    return None


class JumiaScraper(BaseScraper):
    RETAILER_ID = RETAILER_ID
    RETAILER_DISPLAY_NAME = "Jumia Morocco"
    DEFAULT_CSV_FILENAME = "jumia_products.csv"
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
            nav_timeout=35000,
            wait_until="domcontentloaded",
            selector_timeout=25000,
            check_404=False,
            hydrate_range=None,
            retry_backoff_ms=1500,
        )

    @staticmethod
    def _build_record(
        row: Dict, category_id: int, category_name: str, retailer_info: Optional[Dict] = None
    ) -> Optional[Dict]:
        info = retailer_info or get_retailer_info(RETAILER_ID)
        base_url = info["website_url"].rstrip("/")
        href = row.get("href")
        if not href:
            return None

        product_url = urljoin(base_url, href)
        if not product_url.startswith("http"):
            return None

        current_price = parse_price(row.get("prcText"))
        if current_price is None or current_price <= 0:
            return None

        old_price = parse_price(row.get("oldText"))
        regular_price = old_price if (old_price and old_price >= current_price) else current_price
        discount = compute_discount(current_price, regular_price, precision=2)

        brand = row.get("gtmBrand") or ""
        name = row.get("gtmName") or row.get("retailer_name") or row.get("name") or ""
        if not brand and name:
            brand = name.split()[0].upper()

        raw_badge = (row.get("badge") or "").strip()
        vis = f"{row.get('visibleText', '')} {row.get('name', '')}".strip()
        badge = normalize_promo_badge(badge_text=raw_badge, context_text=vis, strict_badge_for_promo=True)

        sku = extract_sku(product_url, row.get("gtmId", ""))

        return BaseScraper.build_record_dict(
            retailer_info=info,
            category_id=category_id,
            category_name=category_name,
            brand=brand,
            model=name,
            product_name=name,
            retailer_sku=sku,
            product_url=product_url,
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

            if expected_total is None:
                expected_total = parse_expected_total(page.evaluate(TOTAL_COUNT_JS))
                if expected_total:
                    logger.info(f"[{category_name}] site reports ~{expected_total} products")
                else:
                    logger.info(f"[{category_name}] total product count not found on page (will paginate until empty)")

            rows = page.evaluate(EXTRACT_JS)
            page_urls = {normalize_url(urljoin(self.base_url, r["href"])) for r in rows if r.get("href")}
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

            next_href = page.evaluate(NEXT_URL_JS)
            if next_href:
                next_url = urljoin(self.base_url, next_href)
                if same_listing_page(next_url, current_url):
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
    JumiaScraper.run_cli("Scrape Jumia Morocco products")


if __name__ == "__main__":
    main()
