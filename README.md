# Retail Intelligence

Price, product catalog, and promotion tracking for 6 Moroccan tech e-commerce stores (`MAD`), built with Playwright, pandas, PostgreSQL, FastAPI, n8n, and Power BI.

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
- `n8n/` — n8n workflow exports, screenshots, and Docker API instructions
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

## n8n Workflows

Workflow JSON files are in [`n8n/`](n8n/).

**Daily Data Collection & Promotion Processing**

![Daily Data Collection and Promotion Processing](n8n/Daily%20Data%20Collection%20%26%20Promotion%20Processing.PNG)

**Automated Market Intelligence & Reporting**

![Automated Market Intelligence and Reporting](n8n/Automated%20Market%20Intelligence%20%26%20Reporting.PNG)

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
