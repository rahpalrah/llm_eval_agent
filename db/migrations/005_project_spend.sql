-- Per-project monthly judge spend, the counter behind the monthly spending cap.
-- One row per (project, UTC calendar month); services/spend.py adds to it in the same
-- transaction that stores the results it paid for.
CREATE TABLE IF NOT EXISTS project_spend (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    month date NOT NULL,
    usd numeric NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, month)
);

-- Backfill the current UTC month from stored results so a cap turned on mid-month sees what was
-- already spent. (Earlier months are history only; nothing reads them for enforcement.)
INSERT INTO project_spend (project_id, month, usd)
SELECT project_id,
       date_trunc('month', now() AT TIME ZONE 'UTC')::date,
       sum(cost_usd)
FROM eval_results
WHERE created_at >= (date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
GROUP BY project_id
HAVING sum(cost_usd) > 0
ON CONFLICT (project_id, month) DO NOTHING;
