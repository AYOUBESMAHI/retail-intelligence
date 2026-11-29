-- =============================================================================
-- Morocco Retail Intelligence: PostgreSQL schema
-- Compatible with PostgreSQL 10+ and Supabase.
-- Safe to re-run: every statement uses IF NOT EXISTS / ON CONFLICT.
-- Tables are created in dependency order (parents before children).
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. countries
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.countries (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    country_name  text              NOT NULL,
    country_code  character varying UNIQUE,
    currency      character varying NOT NULL
);

-- -----------------------------------------------------------------------------
-- 2. retailers
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.retailers (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    country_id     bigint      NOT NULL,
    retailer_name  text        NOT NULL,
    website_url    text        NOT NULL,
    is_active      boolean     DEFAULT true,
    created_at     timestamptz DEFAULT now(),
    CONSTRAINT fk_retailers_countries
        FOREIGN KEY (country_id) REFERENCES public.countries (id)
);

-- -----------------------------------------------------------------------------
-- 3. categories (self-referencing hierarchy: main category -> subcategory)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.categories (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category_name       text   NOT NULL,
    parent_category_id  bigint,
    CONSTRAINT fk_categories_categories
        FOREIGN KEY (parent_category_id) REFERENCES public.categories (id)
);

-- -----------------------------------------------------------------------------
-- 4. products (canonical product, shared across retailers)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.products (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category_id     bigint      NOT NULL,
    brand           text        NOT NULL,
    model           text        NOT NULL,
    product_name    text        NOT NULL,
    specifications  jsonb,
    created_at      timestamptz DEFAULT now(),
    CONSTRAINT fk_products_categories
        FOREIGN KEY (category_id) REFERENCES public.categories (id)
);

-- -----------------------------------------------------------------------------
-- 5. retailer_products (a product listed at a specific retailer)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.retailer_products (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    retailer_id   bigint      NOT NULL,
    product_id    bigint      NOT NULL,
    retailer_sku  text,
    product_url   text        NOT NULL,
    is_active     boolean     DEFAULT true,
    created_at    timestamptz DEFAULT now(),
    CONSTRAINT fk_retailer_products_retailers
        FOREIGN KEY (retailer_id) REFERENCES public.retailers (id),
    CONSTRAINT fk_retailer_products_products
        FOREIGN KEY (product_id)  REFERENCES public.products (id)
);

-- -----------------------------------------------------------------------------
-- 6. price_snapshots (one row per scrape of a listing)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.price_snapshots (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    retailer_product_id   bigint            NOT NULL,
    regular_price         numeric,
    current_price         numeric           NOT NULL,
    discount_percentage   numeric,
    currency              character varying NOT NULL,
    availability          text              NOT NULL,
    scraped_at            timestamptz       NOT NULL,
    promo_badge           text,
    promotion_processed   boolean           NOT NULL DEFAULT false,
    CONSTRAINT price_snapshots_current_price_check
        CHECK (current_price >= 0::numeric),
    CONSTRAINT fk_price_snapshots_retailer_products
        FOREIGN KEY (retailer_product_id) REFERENCES public.retailer_products (id)
);

-- -----------------------------------------------------------------------------
-- 7. promotions (detected from snapshots)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.promotions (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    retailer_product_id  bigint      NOT NULL,
    promotion_type       text,
    start_date           timestamptz,
    end_date             timestamptz,
    is_active            boolean     DEFAULT true,
    detected_at          timestamptz DEFAULT now(),
    CONSTRAINT fk_promotions_retailer_products
        FOREIGN KEY (retailer_product_id) REFERENCES public.retailer_products (id)
);

-- =============================================================================
-- Indexes
-- PostgreSQL does not index foreign keys automatically. These cover the joins
-- and filters a Power BI model will hit most often.
-- =============================================================================

CREATE INDEX IF NOT EXISTS idx_retailers_country_id
    ON public.retailers (country_id);

CREATE INDEX IF NOT EXISTS idx_categories_parent_category_id
    ON public.categories (parent_category_id);

CREATE INDEX IF NOT EXISTS idx_products_category_id
    ON public.products (category_id);
CREATE INDEX IF NOT EXISTS idx_products_brand
    ON public.products (brand);

CREATE INDEX IF NOT EXISTS idx_retailer_products_retailer_id
    ON public.retailer_products (retailer_id);
CREATE INDEX IF NOT EXISTS idx_retailer_products_product_id
    ON public.retailer_products (product_id);

-- Latest price per listing, and time-range scans
CREATE INDEX IF NOT EXISTS idx_price_snapshots_rp_scraped
    ON public.price_snapshots (retailer_product_id, scraped_at DESC);
CREATE INDEX IF NOT EXISTS idx_price_snapshots_scraped_at
    ON public.price_snapshots (scraped_at);
-- Fast lookup of snapshots the promotion detector has not handled yet
CREATE INDEX IF NOT EXISTS idx_price_snapshots_unprocessed
    ON public.price_snapshots (scraped_at)
    WHERE promotion_processed = false;

CREATE INDEX IF NOT EXISTS idx_promotions_retailer_product_id
    ON public.promotions (retailer_product_id);
CREATE INDEX IF NOT EXISTS idx_promotions_active
    ON public.promotions (retailer_product_id)
    WHERE is_active = true;

-- =============================================================================
-- Optional data-integrity constraints (uncomment if your scraper respects them)
-- These were NOT in the original schema, so they are off by default.
-- =============================================================================

-- One listing per retailer + product URL:
-- CREATE UNIQUE INDEX IF NOT EXISTS uq_retailer_products_retailer_url
--     ON public.retailer_products (retailer_id, product_url);

-- One retailer name per country:
-- CREATE UNIQUE INDEX IF NOT EXISTS uq_retailers_country_name
--     ON public.retailers (country_id, retailer_name);

-- One category name per parent:
-- CREATE UNIQUE INDEX IF NOT EXISTS uq_categories_parent_name
--     ON public.categories (COALESCE(parent_category_id, 0), category_name);

-- =============================================================================
-- Seed data
-- =============================================================================

INSERT INTO public.countries (country_name, country_code, currency)
VALUES ('Morocco', 'MA', 'MAD')
ON CONFLICT (country_code) DO NOTHING;

COMMIT;

-- =============================================================================
-- Teardown (development only). Drops everything in reverse dependency order.
-- =============================================================================
-- DROP TABLE IF EXISTS public.promotions        CASCADE;
-- DROP TABLE IF EXISTS public.price_snapshots   CASCADE;
-- DROP TABLE IF EXISTS public.retailer_products CASCADE;
-- DROP TABLE IF EXISTS public.products          CASCADE;
-- DROP TABLE IF EXISTS public.categories        CASCADE;
-- DROP TABLE IF EXISTS public.retailers         CASCADE;
-- DROP TABLE IF EXISTS public.countries         CASCADE;
