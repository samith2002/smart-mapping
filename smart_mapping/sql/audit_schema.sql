-- Normalized audit schema for Smart Mapping.
-- Replaces the flat `mappings` table with run-level + row-level + human-overlay.
-- Dataset is parameterized at apply time; defaults to smart_mapping.

-- ① Run-level: one row per batch (counts, token usage, estimated cost, timing).
CREATE TABLE IF NOT EXISTS `smart-mapping-engine.smart_mapping.mapping_runs` (
  run_id          STRING NOT NULL,
  standalone      STRING,
  status          STRING,            -- running | completed | failed
  source_uri      STRING,            -- gs:// input file
  engine_sha      STRING,            -- git commit of the engine
  gemini_model    STRING,
  embed_model     STRING,
  n_rows          INT64,
  n_auto_accepted INT64,
  n_escalated     INT64,
  n_errors        INT64,
  avg_confidence  FLOAT64,
  prompt_tokens   INT64,             -- Gemini input tokens (usage_metadata)
  output_tokens   INT64,             -- Gemini output incl. thought tokens
  total_tokens    INT64,             -- Gemini total (API's own count)
  embed_tokens    INT64,             -- text-embedding-005 tokens
  est_cost_usd    FLOAT64,           -- DERIVED: tokens x configured rates (estimate)
  duration_secs   FLOAT64,
  started_at      TIMESTAMP,
  finished_at     TIMESTAMP
)
PARTITION BY DATE(started_at)
CLUSTER BY standalone;

-- ② Row-level: one immutable row per mapped code (the engine's decision).
CREATE TABLE IF NOT EXISTS `smart-mapping-engine.smart_mapping.mapping_results` (
  run_id             STRING NOT NULL,   -- FK -> mapping_runs
  standalone         STRING,
  source_code        STRING,
  source_description STRING,
  rtx_code           STRING,
  rtx_description    STRING,            -- snapshot at mapping time (intentional)
  category           STRING,
  product_group      STRING,
  service_line       STRING,
  jrp                STRING,
  confidence         FLOAT64,
  pattern            STRING,
  escalate           BOOL,
  rules_fired        ARRAY<STRING>,     -- queryable (was a CSV string)
  rationale          STRING,
  prompt_tokens      INT64,             -- per-row Gemini tokens (optional detail)
  output_tokens      INT64,
  total_tokens       INT64,
  mapped_at          TIMESTAMP
)
PARTITION BY DATE(mapped_at)
CLUSTER BY standalone, run_id;

-- ③ Human overlay: one row per analyst decision. Kept separate so engine
--    output is never mutated. Written by the reviewed-mappings sync.
CREATE TABLE IF NOT EXISTS `smart-mapping-engine.smart_mapping.mapping_adjudications` (
  run_id            STRING,
  standalone        STRING,
  source_code       STRING,
  approved_rtx_code STRING,
  verdict           STRING,            -- approved | corrected | rejected
  approved_by       STRING,
  approved_at       TIMESTAMP,
  note              STRING
)
PARTITION BY DATE(approved_at)
CLUSTER BY standalone;

-- View: most recent run per standalone.
CREATE OR REPLACE VIEW `smart-mapping-engine.smart_mapping.v_latest_runs` AS
SELECT * EXCEPT(rn) FROM (
  SELECT r.*, ROW_NUMBER() OVER (
    PARTITION BY standalone ORDER BY started_at DESC) AS rn
  FROM `smart-mapping-engine.smart_mapping.mapping_runs` r
) WHERE rn = 1;

-- View: effective current mappings = latest run's results, with the human's
-- correction substituted when one exists.
CREATE OR REPLACE VIEW `smart-mapping-engine.smart_mapping.v_current_mappings` AS
SELECT
  res.* EXCEPT(rtx_code),
  COALESCE(adj.approved_rtx_code, res.rtx_code) AS rtx_code,
  adj.verdict      AS human_verdict,
  adj.approved_by  AS approved_by,
  adj.approved_at  AS approved_at
FROM `smart-mapping-engine.smart_mapping.mapping_results` res
JOIN `smart-mapping-engine.smart_mapping.v_latest_runs` lr
  ON res.run_id = lr.run_id
LEFT JOIN `smart-mapping-engine.smart_mapping.mapping_adjudications` adj
  ON  adj.run_id      = res.run_id
  AND adj.source_code = res.source_code
  AND adj.standalone  = res.standalone;
