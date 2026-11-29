r"""
Next Level PC scraper (Playwright).

Scrapes ALL pages and ALL products across configured categories on NextLevelPC.ma.

Usage examples:
    python src\collectors\next_level_pc_scraper.py                       # all categories, all pages
    python src\collectors\next_level_pc_scraper.py --categories 2 4      # laptops + components only
    python src\collectors\next_level_pc_scraper.py --max-pages 2         # quick test (2 pages per category)
    python src\collectors\next_level_pc_scraper.py --headed              # watch the browser
    python src\collectors\next_level_pc_scraper.py --bundled             # use Playwright's Chromium instead of Chrome
    python src\collectors\next_level_pc_scraper.py --overwrite           # replace the CSV instead of appending
"""
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urldefrag, urlencode, urljoin, urlparse, urlunparse

from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.collectors.base_scraper import (
    KNOWN_BRANDS,
    BaseScraper,
    compute_discount,
    detect_availability,
    extract_brand_and_model_basic,
    normalize_promo_badge,
    normalize_url,
    parse_price,
)
from src.config import CATEGORIES_CONFIG_NEXT_LEVEL_PC as CATEGORIES_CONFIG, HARD_PAGE_LIMIT

RETAILER_ID = 4
CARD_SELECTOR = "article.product-miniature, .js-product-miniature"

# --------------------------------------------------------------------------- #
# In-page JavaScript extraction
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();

  const cards = Array.from(document.querySelectorAll('article.product-miniature, .js-product-miniature'));
  const results = [];

  for (const card of cards) {
    const linkEl = card.querySelector('a.thumbnail, h2 a, h3 a, a[href*=".html"]');
    const rawHref = linkEl ? linkEl.getAttribute('href') : null;
    if (!rawHref) continue;

    const metaSku = card.querySelector('meta[itemprop="sku"]');
    const metaBrand = card.querySelector('meta[itemprop="brand"]');
    const metaName = card.querySelector('meta[itemprop="name"]');
    const metaPrice = card.querySelector('meta[itemprop="price"]');

    const titleEl = card.querySelector('h2, h3, .product-title a, .tvproduct-name-wrapper a');
    const nameText = metaName ? clean(metaName.getAttribute('content')) : (titleEl ? clean(titleEl.textContent) : '');

    const priceEl = card.querySelector('span.price, .current-price, .tvproduct-catalog-price .price');
    const regPriceEl = card.querySelector('span.regular-price, .has-discount .regular-price');
    const discountEl = card.querySelector('span.discount-amount, span.discount-percentage, .discount-product');

    const flagEls = Array.from(card.querySelectorAll('.product-flags li, .product-flags span, .badge, .product-availability'));
    const flagsText = flagEls.map(f => clean(f.textContent)).join(' ');
    const cardText = card.innerText || '';

    results.push({
      href: rawHref,
      productId: card.getAttribute('data-id-product') || '',
      metaSku: metaSku ? clean(metaSku.getAttribute('content')) : '',
      metaBrand: metaBrand ? clean(metaBrand.getAttribute('content')) : '',
      name: nameText,
      priceText: priceEl ? clean(priceEl.textContent) : '',
      regPriceText: regPriceEl ? clean(regPriceEl.textContent) : '',
      metaPrice: metaPrice ? clean(metaPrice.getAttribute('content')) : '',
      discountText: discountEl ? clean(discountEl.textContent) : '',
      flagsText: flagsText,
      fullText: cardText,
    });
  }

  return results;
}
"""

NEXT_URL_JS = r"""
() => {
  const nextEl = document.querySelector('a.next, a[rel="next"], ul.page-list a.next, .pagination a.next');
  return (nextEl && nextEl.getAttribute('href')) ? nextEl.getAttribute('href') : null;
}
"""

TOTAL_COUNT_JS = r"""
() => {
  const t = document.body.innerText || '';
  const m = t.match(/Il y a\s+\d[\d\s.,]*\s*(?:produits?|articles?)/i)
         || t.match(/Affichage[^\n]*?\bde\s+\d[\d\s.,]*\s*(?:produits?|articles?)/i);
  return m ? m[0] : '';
}
"""


def extract_sku(url: str, product_id: str = "", meta_sku: str = "") -> Optional[str]:
    """Extract SKU from data-id-product, meta tag, or PrestaShop URL."""
    if product_id and product_id.isdigit():
        return product_id
    if meta_sku:
        return meta_sku
    match = re.search(r"/(\d+)-[^/]+\.html", url)
    if match:
        return match.group(1)
    match_end = re.search(r"-(\d+)\.html", url)
    return match_end.group(1) if match_end else None


def same_listing_page(url_a: str, url_b: str) -> bool:
    """Compare two LISTING urls: keeps ?page=N, ignores only the #fragment."""
    return urldefrag(url_a)[0] == urldefrag(url_b)[0]


def build_next_page_url(base_url: str, page_num: int) -> str:
    """Construct a listing URL with ?page=N (PrestaShop pagination)."""
    p = urlparse(base_url)
    q = dict(parse_qsl(p.query, keep_blank_values=True))
    q["page"] = str(page_num)
    return urlunparse((p.scheme, p.netloc, p.path, "", urlencode(q), ""))


def parse_expected_total(text: str) -> Optional[int]:
    """'Il y a 54 produits' / 'Affichage 1-12 de 54 article(s)' -> 54."""
    match = re.search(r"(?:il y a|\bde)\s+(\d[\d\s.,]*?)\s*(?:produit|article)", text or "", re.IGNORECASE)
    if match:
        num_str = re.sub(r"\D", "", match.group(1))
        return int(num_str) if num_str else None
    return None


def parse_card_fields(raw: Dict) -> Dict:
    """Extract clean brand, model, prices, discount and availability."""
    name = re.sub(r"^[\s\-\–\—]+", "", raw.get("name", "").strip()).strip()
    brand, model = extract_brand_and_model_basic(name, meta_brand=raw.get("metaBrand", ""), known_brands=KNOWN_BRANDS)

    current_price = parse_price(raw.get("priceText"))
    if current_price is None and raw.get("metaPrice"):
        current_price = parse_price(raw.get("metaPrice"))

    regular_price = parse_price(raw.get("regPriceText"))
    if regular_price is None or regular_price < (current_price or 0):
        regular_price = current_price

    discount_percentage = compute_discount(current_price, regular_price, precision=1)
    flags_and_text = f"{raw.get('flagsText', '')} {raw.get('fullText', '')}".strip()
    promo_badge = normalize_promo_badge(badge_text=raw.get("flagsText", ""), context_text=raw.get("fullText", ""))
    availability = detect_availability(flags_and_text)

    return {
        "name": name,
        "brand": brand,
        "model": model,
        "current_price": current_price,
        "regular_price": regular_price,
        "discount_percentage": discount_percentage,
        "promo_badge": promo_badge,
        "availability": availability,
    }


class NextLevelPCScraper(BaseScraper):
    RETAILER_ID = RETAILER_ID
    RETAILER_DISPLAY_NAME = "Next Level PC"
    DEFAULT_CSV_FILENAME = "next_level_pc_products.csv"
    CATEGORIES_CONFIG = CATEGORIES_CONFIG
    CARD_SELECTOR = CARD_SELECTOR

    def _open(self, page, url: str, retries: int = 2) -> bool:
        return self._open_page(
            page,
            url,
            retries=retries,
            nav_timeout=45000,
            wait_until="domcontentloaded",
            selector_timeout=10000,
            check_404=True,
            hydrate_range=(800, 1500),
            retry_backoff_ms=1500,
        )

    def extract_products_from_page(
        self, page, category_id: int, category_name: str, seen_urls: set
    ) -> Tuple[List[Dict], set]:
        """Extract new valid products and all product URLs from the current listing page."""
        raw_items = page.evaluate(EXTRACT_JS)
        info = self.retailer_info
        base_url = self.base_url
        products: List[Dict] = []
        page_urls: set = set()

        for item in raw_items:
            href = item.get("href")
            if not href:
                continue

            product_url = normalize_url(urljoin(base_url, href))
            page_urls.add(product_url)

            parsed = parse_card_fields(item)
            if parsed["current_price"] is None or not parsed["name"]:
                continue

            if product_url in seen_urls:
                continue
            seen_urls.add(product_url)

            sku = extract_sku(product_url, item.get("productId", ""), item.get("metaSku", ""))
            products.append(
                self.build_record_dict(
                    retailer_info=info,
                    category_id=category_id,
                    category_name=category_name,
                    brand=parsed["brand"],
                    model=parsed["model"],
                    product_name=parsed["name"],
                    retailer_sku=sku,
                    product_url=product_url,
                    regular_price=parsed["regular_price"],
                    current_price=parsed["current_price"],
                    discount_percentage=parsed["discount_percentage"],
                    promo_badge=parsed["promo_badge"],
                    availability=parsed["availability"],
                )
            )
        return products, page_urls

    def scrape_category_url(
        self, page, category_id: int, category_name: str, category_url: str, seen_urls: set
    ) -> List[Dict]:
        """Scrape all pages under a category URL until the end of results."""
        collected: List[Dict] = []
        local_seen: set = set()
        current_url = category_url
        page_num = 1
        probing = False
        expected_total: Optional[int] = None
        limit = min(self.max_pages or HARD_PAGE_LIMIT, HARD_PAGE_LIMIT)

        logger.info(f"[{category_name}] Starting scrape at: {category_url}")

        while current_url and page_num <= limit:
            logger.info(f"[{category_name}] Page {page_num}: {current_url}")

            if not self._open(page, current_url, retries=1 if probing else 2):
                logger.info(f"[{category_name}] No product cards on page {page_num}. Ending category.")
                break

            if page_num == 1:
                total_text = page.evaluate(TOTAL_COUNT_JS)
                expected_total = parse_expected_total(total_text)
                if expected_total:
                    logger.info(f"[{category_name}] Site indicates ~{expected_total} products ({total_text})")
                else:
                    logger.info(f"[{category_name}] Total product count not found (paginating until the end)")

            prods, page_urls = self.extract_products_from_page(page, category_id, category_name, seen_urls)

            if not page_urls - local_seen:
                logger.info(f"[{category_name}] Page {page_num} has no new products -> last page reached.")
                break
            local_seen |= page_urls

            collected.extend(prods)
            logger.info(
                f"[{category_name}] Page {page_num}: {len(page_urls)} cards, +{len(prods)} new products "
                f"(running total: {len(collected)})"
            )

            if expected_total and len(local_seen) >= expected_total:
                break

            next_href = page.evaluate(NEXT_URL_JS)
            if next_href:
                next_url = urljoin(self.base_url, next_href)
                if same_listing_page(next_url, current_url):
                    logger.info(f"[{category_name}] Next link points to the current page. Reached the end.")
                    break
                probing = False
            else:
                next_url = build_next_page_url(category_url, page_num + 1)
                probing = True

            current_url = next_url
            page_num += 1
            self._polite_pause(page)

        if expected_total and len(local_seen) < expected_total:
            logger.warning(
                f"[{category_name}] collected {len(local_seen)} of ~{expected_total} announced products for {category_url}"
            )
        return collected


def main() -> None:
    NextLevelPCScraper.run_cli("Scrape Next Level PC products")


if __name__ == "__main__":
    main()