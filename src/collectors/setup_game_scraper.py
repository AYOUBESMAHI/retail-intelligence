r"""
Setup Game scraper (Playwright).

Scrapes ALL pages and ALL products across configured categories on SetupGame.ma.

Usage examples:
    python src\collectors\setup_game_scraper.py                       # all categories, all pages
    python src\collectors\setup_game_scraper.py --categories 2 3      # laptops + desktops only
    python src\collectors\setup_game_scraper.py --max-pages 2         # quick test (2 pages per category)
    python src\collectors\setup_game_scraper.py --headed              # watch the browser
    python src\collectors\setup_game_scraper.py --bundled             # use Playwright's Chromium instead of Chrome
    python src\collectors\setup_game_scraper.py --overwrite           # replace the CSV instead of appending
"""
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urldefrag, urljoin

from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.collectors.base_scraper import (
    KNOWN_BRANDS,
    BaseScraper,
    BlockedByAntiBotError,
    compute_discount,
    detect_availability,
    normalize_promo_badge,
    normalize_url,
    parse_price,
)
from src.config import CATEGORIES_CONFIG_SETUP_GAME as CATEGORIES_CONFIG, HARD_PAGE_LIMIT

RETAILER_ID = 6
CARD_SELECTOR = ".products-grid .product-query, .product-query, [class*='product-query']"

# --------------------------------------------------------------------------- #
# In-page JavaScript extraction
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();

  const cards = Array.from(document.querySelectorAll(
    '.products-grid .product-query, .product-query, [class*="product-query"]'
  )).filter(c => !c.closest('header, nav, .site-header, .sgmm-cascade-details'));

  const results = [];

  for (const card of cards) {
    const linkEl = card.querySelector('a[href*="/produit/"]');
    const rawHref = linkEl ? linkEl.getAttribute('href') : null;
    if (!rawHref) continue;

    let nameText = '';
    const nameEl = card.querySelector('.products__name, [class*="products__name"]');
    if (nameEl) {
      nameText = clean(nameEl.textContent);
    }

    if (!nameText || nameText.toLowerCase() === 'setup game') {
      const anchors = Array.from(card.querySelectorAll('a[href*="/produit/"]'));
      for (const a of anchors) {
        if (a.classList.contains('products__image') || a.classList.contains('sg-unified-view')) continue;
        const txt = clean(a.textContent);
        if (txt && txt.toLowerCase() !== 'setup game' && !txt.match(/^(?:voir|acheter|ajouter|en stock)/i)) {
          nameText = txt;
          break;
        }
      }
    }

    if (!nameText || nameText.toLowerCase() === 'setup game') {
      const headings = Array.from(card.querySelectorAll('h1, h2, h3, h4'));
      for (const h of headings) {
        if (h.classList.contains('products__tag') ||
            h.classList.contains('products__regular-price') ||
            h.classList.contains('products__sale-price')) {
          continue;
        }
        const txt = clean(h.textContent);
        if (txt && txt.toLowerCase() !== 'setup game') {
          nameText = txt;
          break;
        }
      }
    }

    const regPriceEl = card.querySelector('.products__regular-price, del');
    const salePriceEl = card.querySelector('.products__sale-price, ins');
    const priceBlock = card.querySelector('.products__price-block, .price, .woocommerce-Price-amount');

    const discountAttr = card.getAttribute('data-sgbfb-discount-label') || '';
    const productIdAttr = card.getAttribute('data-sgbfb-product') || '';
    const badgeEl = card.querySelector('.products__badge-status, .sgbfb-discount-amount, .badge:not(.products__tag)');
    const badgeText = badgeEl ? clean(badgeEl.textContent) : '';

    results.push({
      href: rawHref,
      productId: productIdAttr,
      name: nameText,
      delText: regPriceEl ? clean(regPriceEl.textContent) : '',
      insText: salePriceEl ? clean(salePriceEl.textContent) : '',
      priceBlockText: priceBlock ? clean(priceBlock.textContent) : '',
      discountAttr: discountAttr,
      badgeText: badgeText,
      fullText: card.innerText || '',
    });
  }

  return results;
}
"""

NEXT_URL_JS = r"""
() => {
  const nextEl = document.querySelector(
    '.jet-filters-pagination__link.next, .woocommerce-pagination a.next, a.next.page-numbers'
  );
  return (nextEl && nextEl.getAttribute('href')) ? nextEl.getAttribute('href') : null;
}
"""

TOTAL_COUNT_JS = r"""
() => {
  const t = document.body.innerText || '';
  const m = t.match(/(?:Affichage de|Résultats)\s+[\d\s.,]+\s+(?:sur|de)\s+[\d\s.,]+\s*(?:produits?|articles?)/i)
         || t.match(/[\d\s.,]+\s*produits?\s+trouv/i);
  return m ? m[0] : '';
}
"""

_PREFIX_DESCRIPTOR_RE = (
    r"(?:PC\s+PORTABLE(?:\s+PRO)?|ECRAN(?:\s+GAMER)?|CARTE\s+GRAPHIQUE|CASQUE(?:\s+GAMING|\s+GAMER)?|"
    r"SOURIS(?:\s+GAMING|\s+GAMER)?|CLAVIER(?:\s+GAMING|\s+GAMER)?|PROCESSEUR|BOITIER(?:\s+GAMER)?|"
    r"ALIMENTATION(?:\s+PC)?|DISQUE\s+SSD|MEMOIRE\s+RAM|WATERCOOLING|CHAISE\s+GAMER)"
)


def extract_sku(url: str, product_id: str = "") -> Optional[str]:
    """Extract SKU from data-sgbfb-product or URL slug."""
    if product_id and product_id.isdigit():
        return product_id
    match = re.search(r"/produit/([^/]+)/?", url)
    return match.group(1) if match else None


def same_listing_page(url_a: str, url_b: str) -> bool:
    """Compare two listing URLs ignoring fragments."""
    return urldefrag(url_a)[0].rstrip("/") == urldefrag(url_b)[0].rstrip("/")


def build_next_page_url(base_url: str, page_num: int) -> str:
    """Construct WordPress /page/N/ listing URL."""
    clean_base = re.sub(r"/page/\d+/?$", "", base_url.split("?")[0].rstrip("/"))
    if page_num == 1:
        return f"{clean_base}/"
    return f"{clean_base}/page/{page_num}/"


def parse_card_fields(raw: Dict) -> Dict:
    """Extract clean brand, model, prices, discount and availability."""
    name = raw.get("name", "").strip()
    full_text = raw.get("fullText", "")

    if name.lower() in ("setup game", "setup", "game"):
        name = ""

    if not name:
        for line in (ln.strip() for ln in full_text.splitlines() if ln.strip()):
            if len(line) >= 6 and not any(w in line.lower() for w in ["mad", "dh", "stock", "sélection", "prix", "livraison", "voir", "setup game"]):
                name = line
                break

    if not name or name.lower() in ("setup game", "setup", "game"):
        slug = raw.get("href", "").split("/produit/")[-1].strip("/")
        name = slug.replace("-", " ").title()

    name = re.sub(r"^SÉLECTION GAMING\s*", "", name, flags=re.IGNORECASE).strip()
    name = re.sub(r"^[\s\-\–\—]+", "", name).strip()

    chip_brands = {"AMD", "Intel", "Nvidia", "GeForce", "Radeon"}
    matches = []
    for kb in KNOWN_BRANDS:
        m = re.search(r"\b" + re.escape(kb) + r"\b", name, re.IGNORECASE)
        if m:
            matches.append((m.start(), kb))

    brand = None
    if matches:
        matches.sort(key=lambda x: x[0])
        _, earliest_brand = matches[0]
        if earliest_brand in chip_brands and len(matches) > 1:
            for pos, b in matches[1:]:
                if b not in chip_brands and pos < 60:
                    earliest_brand = b
                    break
        brand = earliest_brand

    if not brand and name:
        clean_name = re.sub(rf"^{_PREFIX_DESCRIPTOR_RE}\s*[:\-–—]?\s*", "", name, flags=re.IGNORECASE).strip()
        first_word = clean_name.split()[0].strip() if clean_name else ""
        brand = first_word if (first_word and first_word.lower() not in ("setup", "game")) else name.split()[0].strip()

    model = name
    if brand:
        if name.lower().startswith(brand.lower()):
            model = name[len(brand):].lstrip(" -–—").strip() or name
        else:
            brand_match = re.search(
                rf"^(?:{_PREFIX_DESCRIPTOR_RE})?\s*{re.escape(brand)}\s*",
                name,
                flags=re.IGNORECASE,
            )
            if brand_match and brand_match.end() > 0:
                remainder = name[brand_match.end():].lstrip(" -–—").strip()
                if remainder:
                    model = remainder

    current_price = parse_price(raw.get("insText")) if raw.get("insText") else None
    regular_price = parse_price(raw.get("delText")) if raw.get("delText") else None

    if current_price is None or regular_price is None:
        target_text = f"{raw.get('priceBlockText', '')} {full_text}"
        found_prices = [
            val for match in re.finditer(r"(\d[\d\s.,]*?)\s*(?:MAD|\.00MAD|DH\b)", target_text, re.IGNORECASE)
            if (val := parse_price(match.group(1))) is not None and val > 50
        ]
        if len(found_prices) >= 2:
            regular_price = max(found_prices[0], found_prices[1])
            current_price = min(found_prices[0], found_prices[1])
        elif len(found_prices) == 1:
            current_price = regular_price = found_prices[0]

    if regular_price is None or regular_price < (current_price or 0):
        regular_price = current_price

    discount_percentage = compute_discount(current_price, regular_price, precision=1)
    promo_badge = normalize_promo_badge(badge_text=raw.get("badgeText", ""), context_text=full_text)
    availability = detect_availability(full_text)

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


class SetupGameScraper(BaseScraper):
    RETAILER_ID = RETAILER_ID
    RETAILER_DISPLAY_NAME = "Setup Game"
    DEFAULT_CSV_FILENAME = "setup_game_products.csv"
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
        """Extract new valid products from the current listing page."""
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

            sku = extract_sku(product_url, item.get("productId", ""))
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
        limit = min(self.max_pages or HARD_PAGE_LIMIT, HARD_PAGE_LIMIT)

        logger.info(f"[{category_name}] Starting scrape at: {category_url}")

        while current_url and page_num <= limit:
            logger.info(f"[{category_name}] Page {page_num}: {current_url}")

            try:
                opened = self._open(page, current_url)
            except BlockedByAntiBotError as e:
                logger.error(f"[{category_name}] {e}")
                break

            if not opened:
                logger.info(f"[{category_name}] No product cards on page {page_num}. Ending category.")
                break

            if page_num == 1:
                total_text = page.evaluate(TOTAL_COUNT_JS)
                if total_text:
                    logger.info(f"[{category_name}] Site indicates: {total_text}")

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

            next_href = page.evaluate(NEXT_URL_JS)
            if next_href:
                next_url = urljoin(self.base_url, next_href)
                if same_listing_page(next_url, current_url):
                    logger.info(f"[{category_name}] Next link points to current page. Reached the end.")
                    break
            else:
                next_url = build_next_page_url(category_url, page_num + 1)
                if same_listing_page(next_url, current_url):
                    break

            current_url = next_url
            page_num += 1
            self._polite_pause(page)

        return collected


def main() -> None:
    SetupGameScraper.run_cli("Scrape SetupGame.ma products")


if __name__ == "__main__":
    main()
