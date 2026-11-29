r"""
MicroMagma scraper (Playwright).

Scrapes ALL pages and ALL products across configured categories on MicroMagma.ma.

Usage examples:
    python src\collectors\micro_magma_scraper.py                       # all categories, all pages
    python src\collectors\micro_magma_scraper.py --categories 1 2      # smartphones + laptops only
    python src\collectors\micro_magma_scraper.py --max-pages 2         # quick test (2 pages per category)
    python src\collectors\micro_magma_scraper.py --headed              # watch the browser
    python src\collectors\micro_magma_scraper.py --bundled             # use Playwright's Chromium instead of Chrome
    python src\collectors\micro_magma_scraper.py --overwrite           # replace the CSV instead of appending
"""
import random
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from loguru import logger
from playwright.sync_api import TimeoutError as PlaywrightTimeout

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
from src.config import CATEGORIES_CONFIG_MICROMAGMA as CATEGORIES_CONFIG, HARD_PAGE_LIMIT

RETAILER_ID = 5
CARD_SELECTOR = 'a[href*="/item/"]'

# --------------------------------------------------------------------------- #
# In-page JavaScript extraction
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();

  const links = Array.from(document.querySelectorAll('a[href*="/item/"]'));
  const seenHrefs = new Set();
  const items = [];

  for (const a of links) {
    const rawHref = a.getAttribute('href');
    if (!rawHref) continue;

    const normHref = rawHref.split('?')[0].split('#')[0];
    if (seenHrefs.has(normHref)) continue;
    seenHrefs.add(normHref);

    const img = a.querySelector('img[alt]');
    const imgAlt = img ? clean(img.getAttribute('alt')) : '';
    const cardText = a.innerText || '';
    const textNodes = Array.from(a.querySelectorAll('p, span, div, h2, h3, h4'))
      .map(el => clean(el.textContent))
      .filter(t => t.length > 0);

    items.push({
      href: rawHref,
      imgAlt: imgAlt,
      cardText: cardText,
      textNodes: textNodes,
    });
  }

  return items;
}
"""

TOTAL_COUNT_JS = r"""
() => {
  const m = (document.body.innerText || '').match(/\d[\d\s.,]*\s*produits?\s+trouv/i);
  return m ? m[0] : '';
}
"""


def extract_sku(url: str) -> Optional[str]:
    """Extract SKU from MicroMagma URL (e.g. /smartphones/item/88832-... -> 88832)."""
    match = re.search(r"/item/(\d+)-", url)
    if match:
        return match.group(1)
    match_fallback = re.search(r"[-/](\d+)[-/]", url)
    return match_fallback.group(1) if match_fallback else None


def same_listing_page(url_a: str, url_b: str) -> bool:
    """Compare two listing URLs ignoring fragments and brand filters."""
    p_a, p_b = urlparse(url_a), urlparse(url_b)
    q_a, q_b = dict(parse_qsl(p_a.query)), dict(parse_qsl(p_b.query))
    return p_a.path == p_b.path and q_a.get("page", "1") == q_b.get("page", "1")


def build_next_page_url(current_url: str, page_num: int) -> str:
    """Construct next page URL with ?page=N."""
    p = urlparse(current_url)
    q = dict(parse_qsl(p.query, keep_blank_values=True))
    q["page"] = str(page_num)
    return urlunparse((p.scheme, p.netloc, p.path, "", urlencode(q), ""))


def parse_card_fields(raw: Dict) -> Dict:
    """Extract clean title, brand, model, prices, discount and availability."""
    card_text = raw.get("cardText", "")
    img_alt = raw.get("imgAlt", "").strip()

    name = ""
    if img_alt and len(img_alt) > 5:
        name = img_alt
    else:
        for line in (ln.strip() for ln in card_text.splitlines() if ln.strip()):
            if len(line) >= 4 and not any(w in line.lower() for w in ["dhs", "dh", "panier", "prix", "%"]):
                name = line
                break

    if not name:
        slug = raw.get("href", "").split("/item/")[-1]
        name = re.sub(r"^\d+-", "", slug).replace("-", " ")

    name = re.sub(r"[\s\–\-]+Prix.*$", "", name, flags=re.IGNORECASE).strip()
    name = re.sub(r"^[\s\-\–\—]+", "", name).strip()

    brand, model = extract_brand_and_model_basic(name, known_brands=KNOWN_BRANDS)

    price_matches = re.findall(r"(\d[\d\s.,]*)\s*DHs?", card_text, re.IGNORECASE)
    parsed_prices = [val for pm in price_matches if (val := parse_price(pm)) is not None and val > 0]

    current_price: Optional[float] = None
    regular_price: Optional[float] = None
    if len(parsed_prices) >= 2:
        current_price, regular_price = parsed_prices[0], parsed_prices[1]
    elif len(parsed_prices) == 1:
        current_price = regular_price = parsed_prices[0]

    if regular_price is None or regular_price < (current_price or 0):
        regular_price = current_price

    discount_percentage = compute_discount(current_price, regular_price, precision=1)
    combined = f"{card_text} {' '.join(raw.get('textNodes', []))}".strip()
    promo_badge = normalize_promo_badge(context_text=combined)
    availability = detect_availability(card_text)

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


class MicroMagmaScraper(BaseScraper):
    RETAILER_ID = RETAILER_ID
    RETAILER_DISPLAY_NAME = "MicroMagma"
    DEFAULT_CSV_FILENAME = "micro_magma_products.csv"
    CATEGORIES_CONFIG = CATEGORIES_CONFIG
    CARD_SELECTOR = CARD_SELECTOR

    def extract_products_from_page(
        self, page, category_id: int, category_name: str, seen_urls: set
    ) -> List[Dict]:
        """Extract all valid product cards from the current listing page."""
        raw_items = page.evaluate(EXTRACT_JS)
        info = self.retailer_info
        base_url = self.base_url
        products = []

        for item in raw_items:
            href = item.get("href")
            if not href:
                continue

            product_url = normalize_url(urljoin(base_url, href))
            sku = extract_sku(product_url)
            parsed = parse_card_fields(item)

            if parsed["current_price"] is None or not parsed["name"]:
                continue

            if product_url in seen_urls:
                continue
            seen_urls.add(product_url)

            cat_id, cat_name = category_id, category_name
            u = product_url.lower()
            if "consommables-imprimantes" in u or "/imprimante" in u:
                cat_id, cat_name = 9, "Printers"
            elif "autres-accessoires" in u or "casque-vr" in u:
                cat_id, cat_name = 10, "Computer Accessories"

            products.append(
                self.build_record_dict(
                    retailer_info=info,
                    category_id=cat_id,
                    category_name=cat_name,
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
        return products

    def scrape_category_url(
        self, page, category_id: int, category_name: str, category_url: str, seen_urls: set
    ) -> List[Dict]:
        """Scrape all pages under a category URL until the end of results."""
        collected: List[Dict] = []
        current_url = category_url
        page_num = 1
        consecutive_empty_pages = 0

        logger.info(f"[{category_name}] Starting scrape at: {category_url}")

        while current_url and page_num <= HARD_PAGE_LIMIT:
            if self.max_pages and page_num > self.max_pages:
                logger.info(f"[{category_name}] Hit max pages limit ({self.max_pages}).")
                break

            logger.info(f"[{category_name}] Page {page_num}: {current_url}")

            try:
                page.goto(current_url, timeout=35000, wait_until="domcontentloaded")
                try:
                    page.wait_for_selector(CARD_SELECTOR, timeout=8000)
                except Exception:
                    pass
                page.wait_for_timeout(random.randint(1500, 2500))
            except PlaywrightTimeout:
                logger.warning(f"[{category_name}] Timeout loading {current_url}, retrying once...")
                try:
                    page.goto(current_url, timeout=45000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2000)
                except Exception as e:
                    logger.error(f"[{category_name}] Retried and failed: {e}")
                    break
            except Exception as e:
                logger.error(f"[{category_name}] Failed to load {current_url}: {e}")
                break

            page_title = page.title()
            if "404" in page_title or "introuvable" in page_title.lower():
                logger.warning(f"[{category_name}] Page returned 404/Introuvable ({current_url}). Ending category.")
                break

            if page_num == 1:
                total_text = page.evaluate(TOTAL_COUNT_JS)
                if total_text:
                    logger.info(f"[{category_name}] Site indicates: {total_text}")

            prods = self.extract_products_from_page(page, category_id, category_name, seen_urls)
            collected.extend(prods)
            logger.info(f"[{category_name}] Page {page_num}: +{len(prods)} products (running total: {len(collected)})")

            if not prods:
                consecutive_empty_pages += 1
                if consecutive_empty_pages >= 2:
                    logger.info(f"[{category_name}] Two consecutive pages yielded no new products. Ending pagination.")
                    break
            else:
                consecutive_empty_pages = 0

            page_num += 1
            next_url = build_next_page_url(category_url, page_num)
            if same_listing_page(next_url, current_url):
                break
            current_url = next_url

        return collected


def main() -> None:
    MicroMagmaScraper.run_cli("Scrape MicroMagma.ma products")


if __name__ == "__main__":
    main()
