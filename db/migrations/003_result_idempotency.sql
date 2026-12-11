-- Idempotent results: a job re-claimed after a lock timeout (or run twice by two replicas) must not
-- store a second copy of a result. Natural key of a run result: (run_id, item_id, epoch, evaluator_id).
-- Trace/online results (run_id IS NULL) and rows without an item are outside this key.

-- 1. Remove existing duplicates, keeping the earliest row per key (ties broken by id).
DELETE FROM eval_results r
USING (
    SELECT id,
           row_number() OVER (
               PARTITION BY run_id, item_id, epoch, evaluator_id ORDER BY created_at, id
           ) AS rn
    FROM eval_results
    WHERE run_id IS NOT NULL AND item_id IS NOT NULL
) d
WHERE r.id = d.id AND d.rn > 1;

-- 2. Enforce uniqueness (partial index: NULL run_id / item_id rows are never compared).
CREATE UNIQUE INDEX IF NOT EXISTS eval_results_run_item_epoch_evaluator_uniq
    ON eval_results (run_id, item_id, epoch, evaluator_id)
    WHERE run_id IS NOT NULL AND item_id IS NOT NULL;

-- 3. A calibration job that is re-claimed must not record a second calibration.
ALTER TABLE calibrations ADD COLUMN IF NOT EXISTS job_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS calibrations_job_uniq
    ON calibrations (job_id) WHERE job_id IS NOT NULL;
