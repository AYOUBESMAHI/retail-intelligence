# Retail Intelligence

Retail Intelligence is an automated market-monitoring pipeline for the Moroccan tech e-commerce market. It scrapes product listings daily across 6 major online stores in `MAD`, repairs encoding issues, normalizes brands/models and hardware specifications (`RAM`, `storage`, `CPU`, `GPU`, screen size, etc.), tracks price history and active promotion periods in PostgreSQL, exposes asynchronous job endpoints via FastAPI for n8n scheduling and a Telegram assistant bot, and feeds a multi-page Power BI dashboard.

## System Architecture

```text
+-------------------------------------------------------------------+
|                   Orchestration & Entrypoints                     |
|   n8n Workflows & Telegram Bot    -->  FastAPI (src/api.py)       |
|   Manual / Local Runs             -->  CLI (src/main.py)          |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|               Service Layer (src/services/pipeline_service.py)    |
|   ProcessPoolExecutor per retailer | cancel & concurrency control |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|            Data Collection (src/collectors/, Playwright)          |
|   BaseScraper + 6 site scrapers (Electroplanet, Jumia, Marjane    |
|   Mall, Next Level PC, MicroMagma, Setup Game)                    |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|          Cleaning & Enrichment (src/cleaning/, src/processing/)   |
|   product_parser -> product_enricher -> data_preparation          |
|   (Mojibake fix, rules.json mapping, canonical JSONB specs)       |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|         Storage & Analytics (src/database/, PostgreSQL, BI)       |
|   Bulk upserts (products, retailer_products, price_snapshots)     |
|   -> promotion_detection (promotions) -> Power BI Dashboard       |
+-------------------------------------------------------------------+
```

## Technologies Used

| Technology | Role in Project |
| :--- | :--- |
| **Python 3.12** | Core language for scraping, data processing, services, and API |
| **Playwright & Google Chrome** | Headless browser automation for JS-rendered store listings and infinite-scroll pages |
| **BeautifulSoup4 / lxml** | Fast HTML parsing helpers alongside in-page DOM extraction |
| **pandas & NumPy** | DataFrame cleaning, filtering, rule-based enrichment, and vectorized promotion detection |
| **PostgreSQL** | Central relational store for canonical products, daily price snapshots, and promotion periods (`jsonb` specs, indexed queries) |
| **SQLAlchemy & psycopg2** | Database connection pooling (`connect_timeout`, SSL) and bulk `ON CONFLICT` upserts |
| **FastAPI, Uvicorn & Pydantic** | Async background-job REST API (`/scrape`, `/promotions/*`, `/jobs/*`) with request validation and single-job locking |
| **Docker** | Containerizes the FastAPI + Chrome scraper runtime (`mcr.microsoft.com/playwright/python`) for server deployment |
| **n8n & Telegram Bot** | Schedules daily scrapes/promotion runs, monitors jobs with alerts, and powers the interactive **Retail Assistant** Telegram bot for live price & deal comparisons |
| **Power BI** | Multi-page analytical dashboard for price comparison, discount tracking, and brand/category trends |
| **pytest** | Offline unit and API test suite using mocked DB connections and static HTML/DataFrame fixtures |

## Retailers Covered

- Electroplanet (`electroplanet`)
- Jumia Morocco (`jumia`)
- Marjane Mall (`marjane_mall`)
- Next Level PC (`next_level_pc`)
- MicroMagma (`micro_magma`)
- Setup Game (`setup_game`)

## Structure

- `src/collectors/` — `BaseScraper` and 6 Playwright site scrapers
- `src/cleaning/` — name/encoding cleanup, brand/model parsing, spec extraction, and `rules.json`
- `src/processing/` — category mapping and daily/historical promotion detection
- `src/database/` — SQLAlchemy connection, bulk upserts, and snapshot queries
- `src/services/` — shared pipeline functions used by both CLI and API
- `src/main.py` — CLI runner
- `src/api.py` — FastAPI server for async jobs
- `database/retail_intelligence_schema.sql` — PostgreSQL tables and indexes
- `n8n/` — n8n workflow exports, Telegram bot screenshot, and Docker API instructions
- `dashboard/` — Power BI `.pbix`, PDF export, theme JSON, and screenshots
- `tests/` — offline pytest suite

## Setup

```bash
python -m venv venv
.\venv\Scripts\Activate.ps1   # Windows
# source venv/bin/activate    # Linux / macOS

pip install -r requirements.txt
playwright install chromium
```

Copy `.env.example` to `.env` and set `DATABASE_URL`. Then create the database tables using [`database/retail_intelligence_schema.sql`](database/retail_intelligence_schema.sql).

## Running

**CLI:**

```bash
python -m src.main
python -m src.main --retailers jumia electroplanet --max-pages 2 --output csv
python -m src.main --chrome --workers 1 --no-db
```

**API (single worker):**

```bash
uvicorn src.api:app --host 0.0.0.0 --port 8000 --workers 1
```

Main endpoints (`/docs` for Swagger UI):

- `GET /health`
- `POST /scrape`
- `POST /promotions/process-daily`
- `POST /promotions/initialize`
- `GET /jobs` / `GET /jobs/{job_id}`
- `POST /jobs/cancel`

For Docker build and deployment steps with the `ai-net` network, see [`n8n/README.md`](n8n/README.md).

## n8n Workflows & Telegram Bot

Workflow JSON files and screenshots are in [`n8n/`](n8n/).

**Daily Data Collection & Promotion Processing**

![Daily Data Collection and Promotion Processing](n8n/Daily%20Data%20Collection%20%26%20Promotion%20Processing.PNG)

**Automated Market Intelligence & Reporting**

![Automated Market Intelligence and Reporting](n8n/Automated%20Market%20Intelligence%20%26%20Reporting.PNG)

**Retail Assistant (Telegram Bot)**

Interactive Telegram bot for querying latest product prices, stock status, discounts, and cross-retailer price comparisons directly from PostgreSQL:

![Retail Assistant Telegram Bot](n8n/Retail%20Assistant.PNG)

## Power BI Dashboard

Files: [`dashboard/retail-intelligence.pbix`](dashboard/retail-intelligence.pbix) | [`dashboard/retail-intelligence.pdf`](dashboard/retail-intelligence.pdf) | [`dashboard/morocco-retail-theme.json`](dashboard/morocco-retail-theme.json)

![Dashboard Page 1](dashboard/screenshots/retail-intelligence_page-0001.jpg)
![Dashboard Page 2](dashboard/screenshots/retail-intelligence_page-0002.jpg)
![Dashboard Page 3](dashboard/screenshots/retail-intelligence_page-0003.jpg)
![Dashboard Page 4](dashboard/screenshots/retail-intelligence_page-0004.jpg)
![Dashboard Page 5](dashboard/screenshots/retail-intelligence_page-0005.jpg)

## Tests

```bash
pytest -v
```
