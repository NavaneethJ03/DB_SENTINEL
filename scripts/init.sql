CREATE EXTENSION IF NOT EXISTS hypopg;

CREATE TABLE IF NOT EXISTS orders (
    id BIGSERIAL PRIMARY KEY,
    customer_id INT NOT NULL,
    status VARCHAR(20) NOT NULL,
    total_amount NUMERIC(10, 2) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed 100,000 realistic rows so PostgreSQL chooses a Seq Scan without an index
INSERT INTO orders (customer_id, status, total_amount, created_at)
SELECT
    (random() * 5000)::INT + 1,
    (ARRAY['pending', 'completed', 'cancelled', 'refunded'])[floor(random() * 4 + 1)],
    ROUND((random() * 500 + 10)::NUMERIC, 2),
    NOW() - (random() * INTERVAL '365 days')
FROM generate_series(1, 100000);

ANALYZE orders;

-- Security hardening: least-privilege read-only role with a 5-second statement timeout
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'ai_reader') THEN
        CREATE ROLE ai_reader LOGIN PASSWORD 'readonly_pass';
    END IF;
END
$$;

ALTER ROLE ai_reader SET statement_timeout = '5s';
GRANT CONNECT ON DATABASE ecommerce_bench TO ai_reader;
GRANT USAGE ON SCHEMA public TO ai_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ai_reader;