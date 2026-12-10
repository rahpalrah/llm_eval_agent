-- Cluster-wide provider rate limit reservations (Azure OpenAI RPM/TPM shared by all API and
-- worker replicas). Rows are slot reservations; the limiter prunes rows older than its window.
CREATE TABLE IF NOT EXISTS provider_ratelimit_reservations (
    id bigserial PRIMARY KEY,
    bucket text NOT NULL,
    reserved_at timestamptz NOT NULL,
    tokens integer NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS provider_ratelimit_bucket_idx
    ON provider_ratelimit_reservations (bucket, reserved_at);
