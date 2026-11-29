r"""
Marjane Mall scraper (Playwright).

Scrapes ALL products across configured categories on MarjaneMall.ma using dynamic
infinite-scroll (lazy loading on scroll).

Usage examples:
    python src\collectors\marjan_mall_scraper.py                         # all categories, scroll to bottom
    python src\collectors\marjan_mall_scraper.py --categories 1 2        # smartphones + laptops only
    python src\collectors\marjan_mall_scraper.py --max-scrolls 5         # quick test (5 scrolls per category)
    python src\collectors\marjan_mall_scraper.py --headed                # watch the browser
    python src\collectors\marjan_mall_scraper.py --bundled               # use Playwright's Chromium instead of Chrome
    python src\collectors\marjan_mall_scraper.py --overwrite             # replace the CSV instead of appending
"""
import random
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urljoin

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
from src.config import CATEGORIES_CONFIG_MARJAN_MALL as CATEGORIES_CONFIG, USE_CHROME_CHANNEL

RETAILER_ID = 3
CARD_SELECTOR = 'a[href*="/p/"]'
MAX_CONSECUTIVE_EMPTY_SCROLLS = 4
HARD_SCROLL_LIMIT = 500

# --------------------------------------------------------------------------- #
# In-page JavaScript extraction
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const norm = h => (h || '').split('?')[0].split('#')[0].replace(/\/$/, '');

  const links = Array.from(document.querySelectorAll('a[href*="/p/"]'));
  const seenHrefs = new Set();
  const items = [];

  const findCard = a => {
    let card = a;
    let el = a.parentElement;
    while (el && el !== document.body) {
      const hrefs = new Set(
        Array.from(el.querySelectorAll('a[href*="/p/"]')).map(x => norm(x.getAttribute('href')))
      );
      if (hrefs.size > 1) break;
      card = el;
      el = el.parentElement;
    }
    return card;
  };

  for (const a of links) {
    const rawHref = a.getAttribute('href');
    if (!rawHref || rawHref === '#' || rawHref.includes('javascript:')) continue;

    const normHref = norm(rawHref);
    if (seenHrefs.has(normHref)) continue;

    const card = findCard(a);
    const cardText = card.innerText || a.innerText || '';

    if (!/\d\s*dhs?\b/i.test(cardText)) continue;
    seenHrefs.add(normHref);

    let oldText = '';
    for (const el of card.querySelectorAll('*')) {
      const td = getComputedStyle(el).textDecorationLine || '';
      if (td.includes('line-through') && /\d/.test(el.textContent)) {
        oldText = clean(el.innerText || el.textContent);
        break;
      }
    }

    const img = card.querySelector('img[alt]');
    const imgAlt = img ? clean(img.getAttribute('alt')) : '';

    const titleEl = card.querySelector('h2, h3, h4, p[title], [class*="title"], [class*="name"]');
    const headingText = titleEl ? clean(titleEl.textContent) : '';

    items.push({
      href: rawHref,
      imgAlt: imgAlt,
      headingText: headingText,
      oldText: oldText,
      fullText: cardText,
    });
  }

  return items;
}
"""

TOTAL_COUNT_JS = r"""
() => {
  const m = (document.body.innerText || '').match(/\d[\d\s.,]*\s*(?:produits?|articles?|résultats?)/i);
  return m ? m[0] : '';
}
"""

AMOUNT_RE = re.compile(
    r"(?:^|\n)\s*(?P<int>\d+)\s*\n\s*(?P<dec>\d{2})\s*\n\s*DHS?\b"
    r"|(?P<amt>\d[\d\s.,]*?)\s*DHS?\b",
    re.IGNORECASE,
)


def find_amounts(text: str) -> List[float]:
    """All DH amounts found in text, in reading order."""
    amounts: List[float] = []
    for m in AMOUNT_RE.finditer(text or ""):
        if m.group("int"):
            value = parse_price(f"{m.group('int')}.{m.group('dec')}")
        else:
            value = parse_price(m.group("amt"))
        if value and value > 0:
            amounts.append(value)
    return amounts


def extract_sku(url: str) -> Optional[str]:
    """e.g. /p/aspirateur-...-aaefc03007201051686 -> aaefc03007201051686"""
    clean_url = url.split("?")[0].split("#")[0].rstrip("/")
    match = re.search(r"-([a-zA-Z0-9]+)$", clean_url)
    return match.group(1) if match else None


def parse_expected_total(text: str) -> Optional[int]:
    match = re.search(r"(\d[\d\s\.,]*)\s*(?:produit|article|résultat)", text or "", re.IGNORECASE)
    if match:
        num_str = re.sub(r"\D", "", match.group(1))
        return int(num_str) if num_str else None
    return None


def resolve_prices(raw_card: Dict, full_text: str, discount_pct: Optional[float]):
    """Return (current_price, regular_price) from DOM strike-through, discount badge, or reading order."""
    amounts = find_amounts(full_text)
    if not amounts:
        return None, None

    old_raw = raw_card.get("oldText") or ""
    if old_raw:
        old_found = find_amounts(old_raw) or ([parse_price(old_raw)] if parse_price(old_raw) else [])
        if old_found:
            old_price = old_found[0]
            others = [a for a in amounts if a != old_price]
            if others:
                current = others[0]
                return (current, old_price) if old_price >= current else (old_price, current)

    uniq: List[float] = []
    for a in amounts[:4]:
        if a not in uniq:
            uniq.append(a)

    if discount_pct and discount_pct > 0 and len(uniq) >= 2:
        best, best_diff = None, None
        for hi in uniq:
            for lo in uniq:
                if hi > lo:
                    diff = abs((1 - lo / hi) * 100 - discount_pct)
                    if best_diff is None or diff < best_diff:
                        best, best_diff = (lo, hi), diff
        if best and best_diff is not None and best_diff <= 3:
            return best

    current = amounts[0]
    if len(uniq) >= 2 and not (discount_pct and discount_pct > 0):
        return current, current
    if discount_pct and 0 < discount_pct < 100:
        return current, round(current / (1 - discount_pct / 100), 2)
    return current, current


def parse_marjane_card_data(raw_card: Dict) -> Dict:
    """Extract name, brand, prices, discount, badge and availability from one card."""
    full_text = raw_card.get("fullText", "")
    lines = [line.strip() for line in full_text.splitlines() if line.strip()]

    heading = raw_card.get("headingText", "").strip()
    img_alt = raw_card.get("imgAlt", "").strip()

    name = ""
    if img_alt and len(img_alt) > 5 and not any(w in img_alt.lower() for w in ["slide", "banner", "logo", "icon"]):
        name = img_alt
    elif heading and len(heading) > 5 and not any(w in heading.lower() for w in ["black friday", "vendu par", "dh"]):
        name = heading
    else:
        candidate_lines = [
            line for line in lines
            if len(line) >= 4 and not any(w in line.lower() for w in ["black friday", "vendu par", "dh", "%", "panier", "ajouter"])
        ]
        if candidate_lines:
            name = candidate_lines[0]
        else:
            slug_part = raw_card.get("href", "").split("/p/")[-1].rsplit("-", 1)[0]
            name = slug_part.replace("-", " ").capitalize()

    brand, model = extract_brand_and_model_basic(name, known_brands=KNOWN_BRANDS)

    discount_pct: Optional[float] = None
    dsct_match = re.search(r"-\s*(\d+(?:[.,]\d+)?)\s*%", full_text)
    if dsct_match:
        try:
            discount_pct = float(dsct_match.group(1).replace(",", "."))
        except ValueError:
            pass

    current_price, regular_price = resolve_prices(raw_card, full_text, discount_pct)
    discount = compute_discount(current_price, regular_price, precision=2)
    promo_badge = normalize_promo_badge(context_text=full_text)
    availability = detect_availability(full_text)

    return {
        "name": name,
        "brand": brand,
        "model": model,
        "current_price": current_price,
        "regular_price": regular_price,
        "discount_percentage": discount,
        "promo_badge": promo_badge,
        "availability": availability,
    }


class MarjaneMallScraper(BaseScraper):
    RETAILER_ID = RETAILER_ID
    RETAILER_DISPLAY_NAME = "Marjane Mall"
    DEFAULT_CSV_FILENAME = "marjan_mall_products.csv"
    CATEGORIES_CONFIG = CATEGORIES_CONFIG
    CARD_SELECTOR = CARD_SELECTOR

    def __init__(
        self,
        headless: bool = True,
        max_scrolls: Optional[int] = None,
        block_resources: bool = False,
        use_chrome_channel: bool = USE_CHROME_CHANNEL,
        include_feature_phones: bool = False,
    ):
        super().__init__(
            headless=headless,
            max_pages_per_category=max_scrolls,
            block_resources=block_resources,
            use_chrome_channel=use_chrome_channel,
        )
        self.max_scrolls = max_scrolls
        self.include_feature_phones = include_feature_phones

    def extract_products_from_page(
        self, page, category_id: int, category_name: str, seen_urls: set
    ) -> List[Dict]:
        """Extract all valid NEW product cards currently in the DOM."""
        raw_items = page.evaluate(EXTRACT_JS)
        info = self.retailer_info
        base_url = self.base_url
        products = []

        for item in raw_items:
            href = item.get("href")
            if not href:
                continue

            product_url = normalize_url(urljoin(base_url, href))
            if product_url in seen_urls:
                continue

            parsed = parse_marjane_card_data(item)
            if parsed["current_price"] is None:
                continue

            seen_urls.add(product_url)
            products.append(
                self.build_record_dict(
                    retailer_info=info,
                    category_id=category_id,
                    category_name=category_name,
                    brand=parsed["brand"],
                    model=parsed["model"],
                    product_name=parsed["name"],
                    retailer_sku=extract_sku(product_url),
                    product_url=product_url,
                    regular_price=parsed["regular_price"],
                    current_price=parsed["current_price"],
                    discount_percentage=parsed["discount_percentage"],
                    promo_badge=parsed["promo_badge"],
                    availability=parsed["availability"],
                )
            )
        return products

    def _open(self, page, url: str, retries: int = 3) -> bool:
        return self._open_page(
            page,
            url,
            retries=retries,
            nav_timeout=40000,
            wait_until="domcontentloaded",
            selector_timeout=30000,
            check_404=False,
            hydrate_range=(1500, 2500),
            retry_backoff_ms=1500,
        )

    def scrape_category_url(
        self, page, category_id: int, category_name: str, category_url: str, seen_urls: set
    ) -> List[Dict]:
        """Load the category page and scroll until all lazy-loaded products have appeared."""
        collected: List[Dict] = []
        logger.info(f"[{category_name}] Loading category page: {category_url}")

        if not self._open(page, category_url):
            logger.error(f"[{category_name}] Could not load {category_url}")
            return []

        page_title = page.title()
        if "404" in page_title or "introuvable" in page_title.lower():
            logger.warning(f"[{category_name}] Page returned 404/Introuvable ({category_url}).")
            return []

        expected_total = parse_expected_total(page.evaluate(TOTAL_COUNT_JS))
        if expected_total:
            logger.info(f"[{category_name}] page mentions ~{expected_total} products")

        initial = self.extract_products_from_page(page, category_id, category_name, seen_urls)
        collected.extend(initial)
        logger.info(f"[{category_name}] Initial load: {len(initial)} products found")

        scroll_count = 0
        consecutive_no_new = 0

        while scroll_count < HARD_SCROLL_LIMIT:
            if self.max_scrolls and scroll_count >= self.max_scrolls:
                logger.info(f"[{category_name}] Hit max scrolls limit ({self.max_scrolls}).")
                break

            try:
                load_more = page.query_selector(
                    'button:has-text("Charger plus"), button:has-text("Voir plus"), '
                    'button:has-text("Afficher plus"), .load-more button'
                )
                if load_more and load_more.is_visible():
                    load_more.click()
                    page.wait_for_timeout(1500)
            except Exception:
                pass

            seen_before = len(seen_urls)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            scroll_count += 1
            page.wait_for_timeout(random.randint(1800, 2500))

            new_prods = self.extract_products_from_page(page, category_id, category_name, seen_urls)
            collected.extend(new_prods)

            if new_prods or len(seen_urls) > seen_before:
                consecutive_no_new = 0
                logger.info(
                    f"[{category_name}] Scroll {scroll_count}: +{len(new_prods)} products "
                    f"(running total: {len(collected)})"
                )
                continue

            consecutive_no_new += 1
            logger.debug(f"[{category_name}] Scroll {scroll_count}: no new products ({consecutive_no_new})")

            try:
                page.evaluate("window.scrollBy(0, -400)")
                page.wait_for_timeout(600)
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(1500)
                nudge = self.extract_products_from_page(page, category_id, category_name, seen_urls)
                collected.extend(nudge)
                if nudge or len(seen_urls) > seen_before:
                    consecutive_no_new = 0
                    logger.info(
                        f"[{category_name}] Scroll {scroll_count} (after nudge): +{len(nudge)} "
                        f"(total: {len(collected)})"
                    )
            except Exception:
                pass

            if consecutive_no_new >= MAX_CONSECUTIVE_EMPTY_SCROLLS:
                logger.info(
                    f"[{category_name}] Reached bottom after {scroll_count} scrolls. Total products: {len(collected)}"
                )
                break

        if expected_total and len(collected) < expected_total:
            logger.warning(
                f"[{category_name}] collected {len(collected)} but the page mentions ~{expected_total} "
                f"(the number may also count products already collected from another URL)"
            )
        return collected


def main() -> None:
    MarjaneMallScraper.run_cli(
        "Scrape Marjane Mall products with infinite scrolling",
        scroll_mode=True,
        extra_args_fn=lambda p: p.add_argument(
            "--include-feature-phones",
            action="store_true",
            help="deprecated compatibility flag (phone/tablet classification handled by cleaning pipeline)",
        ),
        extra_kwargs_fn=lambda a: {"include_feature_phones": a.include_feature_phones},
    )


if __name__ == "__main__":
    main()