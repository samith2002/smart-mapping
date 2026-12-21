# Smart Mapping

Automated service-code normalisation for Rentokil-Terminix (RTX) acquisitions. Each acquired company (a *standalone*) bills against its own service-code list; Smart Mapping maps every one of those codes to exactly one code in the RTX canonical catalogue (~885 codes, each with a Category / Product Group / Service Line hierarchy and a Job / Recurring / Product class), explains the choice, and routes the rows it is not sure about to a human.

It is a **hybrid engine**: deterministic rules, lexical + semantic retrieval, and a Gemini re-ranker each do the part they are good at, and a composite confidence score gates human review.

> **Rules ADVISE → Retrieval supplies OPTIONS → the LLM DECIDES → Confidence GATES a human.**

The detailed architecture write-up for reviewers lives in `Smart_Mapping_Knowledge_Transfer.docx` (shared separately); this README is the engineer's map of the repository.

---

## Contents

1. [What it produces](#1-what-it-produces)
2. [Architecture](#2-architecture)
3. [The pipeline, step by step](#3-the-pipeline-step-by-step)
4. [Knowledge sources](#4-knowledge-sources)
5. [Phase 3 signals: rate split and SERVICE_TYPE](#5-phase-3-signals-rate-split-and-service_type)
6. [Data model](#6-data-model)
7. [Repository layout](#7-repository-layout)
8. [Running it locally](#8-running-it-locally)
9. [Deployment and operations (client tenant)](#9-deployment-and-operations-client-tenant)
10. [The rule-document compiler](#10-the-rule-document-compiler)
11. [Quality and evaluation](#11-quality-and-evaluation)
12. [Known limitations and roadmap](#12-known-limitations-and-roadmap)
13. [Configuration reference](#13-configuration-reference)

---

## 1. What it produces

For an input such as

```
TQA-M        "TQA Monthly Service"                      (Schendel)
INM-2        "Initial Vehicle Mounted Adulticide"       (Greg)
CIIC         "COPESAN - INT INSECT CONTROL"             (Holders)
```

the engine emits, per row: the chosen RTX code and description, its hierarchy, the J/R/P class, a confidence score, a pattern tag, a plain-English rationale, the knowledge-base rules that fired and any drift alternative. The batch deliverable is a three-sheet workbook:

| Sheet | Rows | Purpose |
|---|---|---|
| **Mapped** | every input row | the decision plus `needs_review` and the rationale |
| **Needs Review** | escalated rows only | what the analyst must adjudicate |
| **Candidates** | escalated rows only | the top-8 retrieved codes with scores, the chosen one starred |

In cloud mode the same rows are appended to BigQuery (one immutable row per code, one summary row per run with token totals and an estimated cost).

---

## 2. Architecture

![GCP architecture](docs/figures/hld_gcp_architecture.png)

Everything runs inside the client's Google Cloud project. Analysts interact through files in one Cloud Storage bucket; two Eventarc-triggered Cloud Functions turn uploads into Cloud Run Job executions; the job calls Vertex AI (embeddings and Gemini) and BigQuery (vector search), and writes a workbook back to the bucket plus audit rows to BigQuery.

| Component | Service | Role |
|---|---|---|
| `smart-mapping-job` | Cloud Run Job | the mapping pipeline (`cli.py batch --cloud`); 1 vCPU / 2 GiB, task timeout 8 h, max retries 0 |
| `smart-mapping-compile-job` | Cloud Run Job | rule-document → KB compiler (`cli.py compile --cloud`); same image; max retries 0 |
| `smart-mapping-autotrigger` | Cloud Function (2nd gen) + Eventarc | `unmapped/*.xlsx` upload → runs the mapping job (idempotent via `_triggers/` markers) |
| `smart-mapping-rules-trigger` | Cloud Function (2nd gen) + Eventarc | `rules/<tenant>_rules.docx` upload → runs the compile job, never with `--apply` |
| `gs://smart-mapping-engine` | Cloud Storage | single bucket: `kb/ kb_staging/ input/ unmapped/ rules/ output/ output/runs/ _triggers/` |
| `smart_mapping` dataset | BigQuery | `code_vectors` (RAG index) + `mapping_runs` / `mapping_results` / `mapping_adjudications` + two views |
| Gemini re-ranker | Vertex AI via `google-genai` | `gemini-3-flash-preview` on the **global** endpoint, strict JSON, retries with backoff |
| Embeddings | Vertex AI | `text-embedding-005`, 768-d, L2-normalised |
| Image | Artifact Registry | built locally with Docker and pushed (Cloud Build is not permitted for the deploying account) |

**Where the HLD drawing differs from what is deployed:** Cloud Build is drawn but not used; the scheduled "analyst reviewed mapper" sync and the embeddings-update trigger are designed but not deployed (`refresh_vectors.py` is run by hand); the audit schema is the normalised four-table design, not one flat table.

### Operating loops

![Operating loops](docs/figures/fig_e_operating_loops.png)

Data changes (`kb/`, `input/`) take effect on the next run with no rebuild, because the job syncs both prefixes from the bucket at start-up. Code changes need a new image tag.

---

## 3. The pipeline, step by step

![One row through the engine](docs/figures/fig_a_row_journey.png)

Entry point: `map_row()` in `smart_mapping/smart_mapping/pipeline.py`. The per-module LLD drawn by the team is at `docs/figures/lld_module_flow.png`.

| # | Step | Module | What happens |
|---|---|---|---|
| 1 | **Normalize** | `normalize.py` | lower-case and clean the description; expand abbreviations from the universal + tenant glossary (longest key first, whole-word); detect code prefix (`IN`, `OS`, `ESR`, `PP`, `A-`), suffix (`CB`, `CO`, `SE`, `OD`, `QUOTE`) and family stem (`MSQ` for `MSQ-2`) |
| 2 | **Consult KB** | `kb.py` | evaluate the YAML rules against the code and both raw and expanded text; each hit carries pins, PG / J-R-P hints, retrieval boosts, drift alternatives |
| 3 | **Pin category** | `category.py` | keyword cues choose Pest / Termite / Home & Bldg Services (priority Termite > H&B > Pest, word-boundary matching); a **soft prior** (+0.20 in retrieval), never a filter |
| 4 | **Retrieve** | `retrieve.py` | TF-IDF top-8 **∪** embedding top-6 (BigQuery `VECTOR_SEARCH`), identical additive boosts on both, pinned codes force-added; plus the 6 nearest verified exemplars |
| 5 | **LLM re-rank** | `rerank.py` | Gemini reads the row, matched rules, candidates and exemplars; returns **one** code, a pattern tag, a rationale and a self-rated confidence as strict JSON |
| 5b | **Guardrails** (Phase 3) | `pipeline.py` | rate "initial" rule, termite-vs-pest check, SERVICE_TYPE product prior; switch to a retrieved code or flag, never override a correct pick; no-op without the columns |
| 6 | **Classify J/R/P** | `jrp.py` | RTX class of the chosen code > strong rate prior > KB hint > keyword cue; disagreements recorded as conflicts |
| 7 | **Confidence** | `confidence.py` | weighted composite + pattern modifier; escalate below 0.50, on `gap` / `branch_inconsistent`, on a J/R/P conflict or a guardrail flag |
| 8 | **Emit** | `pipeline.py`, `cli.py`, `analyst_review.py` | result dataclass → workbook, progress log, GCS, BigQuery |

### Hybrid retrieval by union

![Hybrid retrieval](docs/figures/fig_b_hybrid_retrieval.png)

Score-max fusion displaced good lexical hits to make room for semantic ones. Union only ever adds candidates: recall of the correct code in the shortlist rose from **77% to 82%** (+10 rows, 0 lost). If the embedding call fails for any reason the engine degrades to TF-IDF-only and keeps running.

| Boost | Amount | Trigger |
|---|---|---|
| `SUGGEST_BOOST` | +0.40 | a rule's `pin_rtx_code` |
| `PREFIX_BOOST` | +0.20 | a rule's `boost_rtx.code_prefix` |
| `KEYWORD_BOOST` | +0.10 | each `prefer_rtx_with_keyword` term in the RTX description |
| `PG_PRIORITY_BOOST` | +0.08, −10 % per rank | `boost_pg_priority` |
| `CATEGORY_BONUS` | +0.20 | candidate is in the pinned category |
| `RATE_LOB_BOOST` | +0.15 strong / +0.05 weak | Phase 3: class matches the rate-implied J or R |
| `RATE_INITIAL_BOOST` | +0.15 | Phase 3: description says "initial", candidate is an Initial code |
| `PRODUCT_BOOST` | +0.20 | Phase 3: `SERVICE_TYPE = P`, candidate class ends in P |

### Decision authority and escalation

![Decision authority](docs/figures/fig_c_decision_authority.png)

The re-ranker runs with temperature 0.1, JSON output, a 120 s per-request timeout and five retries with exponential backoff on HTTP 429 / 503 / 504 or a client timeout. Replies are parsed incrementally (first JSON object containing `rtx_code` wins) because the model occasionally emits a second object; a greedy regex once silently errored 20 of 81 rows.

Confidence weights: exemplar consensus 0.40 · LLM self-rating 0.25 · retrieval strength 0.15 · category 0.10 · J/R/P consistency 0.10, then a pattern modifier (`family_inheritance` +0.05, `analyst_drift` −0.05, `branch_inconsistent` −0.15, `default_bucket` −0.20, `gap` −0.25).

---

## 4. Knowledge sources

| Source | File | Role |
|---|---|---|
| **RTX catalogue** | `input/RTX_TERM_Reference_sheet.xlsx` | source of truth, ~885 codes; the loader tolerates the client's tab renames and header-row drift and raises on a mis-parse |
| **Exemplars** | `input/prod_mappings.xlsx` (+ `input/reviewed_mappings.xlsx`) | verified mappings: Greg 472, Cooper 446, any `<tenant>_prod_mappings` sheet (JP Pest 379), analyst-approved corrections. Hierarchy is re-derived from the live catalogue so stale copies never reach the prompt |
| **Knowledge base** | `smart_mapping/kb/universal/`, `smart_mapping/kb/<tenant>/` | YAML rules; universal applies everywhere, tenant overrides and extends |

### KB layout and rule shape

```
kb/
├── universal/
│   ├── how_to.yaml           # glossary + abbreviations + class rules (bb→bed bug, Maintenance→R, 1x→J)
│   ├── frequency.yaml        # "monthly" general pest → PC MONTHLY etc., guarded against pest-specific families
│   ├── disambiguation.yaml   # contract/-C → R, special/-S → J, renewal → R, animal trapping → Wildlife
│   └── aliases.yaml          # catalogue duplicates (SENT RENEWAL ⇔ TERM-2-6-97)
└── <tenant>/                 # 13 tenants today; a folder holds only the files it needs
    ├── code_patterns.yaml    # source-code families and what they imply
    ├── defaults.yaml         # accounting / non-service buckets
    └── glossary.yaml         # tenant-only abbreviations
```

```yaml
- name: tqa_frequency_monthly
  matches:
    source_code_prefix: "TQA"
    and_desc_contains: "monthly"
  prefer_rtx_with_keyword: ["monthly"]
  pin_pg: "General Pest"
  pin_jrp: R
```

Predicates: `source_code_prefix / _suffix / _regex`, `desc_contains / _any / _all`, `exclude_if_desc_contains`, `exclude_if_source_code_prefix`, plus `matches_any` / `matches_all` and `sub_rules`. Unknown predicates **fail closed**. Actions: `pin_rtx_code`, `pin_pg`, `pin_jrp`, `boost_rtx.code_prefix`, `prefer_rtx_with_keyword`, `boost_pg_priority`, `drift_alternative` + `drift_note`.

**Pins are a scalpel.** Hand-authored code pins exist only where a human-mapped sheet made the answer visible. An over-broad pin once captured an Exclusion row that retrieval alone had right, and with good retrieval fewer pins are needed. The compiler (section 10) structurally cannot emit a code pin.

---

## 5. Phase 3 signals: rate split and SERVICE_TYPE

Phase 3 (from July 2026) onboards twenty acquired brands. Their export carries two extra signals. Both are **optional**: when the columns are absent the whole path is skipped and earlier standalones produce byte-identical output.

**Rate split** (`rate.py`): `Job_Rate`, `Initial_Rate`, `Contract_Rate` are proportions summing to ~1 (not flags), with `Total_records_over_12_months`. Dominant = argmax; Contract → R, Job or Initial → J (Initial is a *kind* of Job). A dominant share ≥ 0.80 is "strong". `force_initial` is true when the description says "initial" and not "no initial". Effects: retrieval boosts, a SERVICE-TYPE HISTORY block in the prompt, a J/R/P prior with conflict detection, and Guardrail 1 after re-rank (switch to a retrieved Initial code; Pest fallback `PEST-1-1-1`; Termite needs a termite Initial or is flagged; termite → `PEST-` is always flagged).

**SERVICE_TYPE** (`product.py`): `S` or `P` per code. Treated as a strong prior with a disagreement flag, not an override, because it is ~93 % clean. Guardrail 2: `P` with a service pick → switch to a retrieved product-class code, else the category merchandise bucket (`PEST-1-9-1`; Termite has none → flag); fee/renewal-style descriptions or an "initial" conflict → flag. `S` with a merchandise pick → switch to a service code, or keep-and-flag when the description is overwhelmingly product-like. Code and class stay coupled: the engine switches the *code* and lets J/R/P derive from it.

Input columns recognised by `cli.py batch`: `service_code | source_code | code | Service Code | Service`, `description | Description | source_description`, optional `class | Class | source_class`, optional `standalone`, and the Phase-3 columns above (`SERVICE_TYPE` also as `Service_Type` / `service_type` / `Service Type`).

---

## 6. Data model

![BigQuery audit schema](docs/figures/fig_d_data_model.png)

DDL in `smart_mapping/sql/audit_schema.sql`, writers in `gcp/bq_audit.py`. Engine output is append-only; human decisions live in `mapping_adjudications`; `v_current_mappings` returns the latest run's results with the approved code substituted when one exists. Never de-duplicate the base tables: filter by the latest `run_id` per standalone or use the views. `code_vectors` (~885 × 768-d) is refreshed incrementally by `gcp/refresh_vectors.py`.

Bucket layout (`gs://smart-mapping-engine`): `kb/<tenant>/` live KBs · `kb_staging/<tenant>/` compiler output awaiting promotion · `input/` catalogue, exemplars, reviewed mappings · `unmapped/` files to map (upload = run) · `rules/` analyst rule docs · `output/` latest workbook per input name + `output/runs/<run_id>.mapped.xlsx` immutable archive · `_triggers/` idempotency markers.

---

## 7. Repository layout

```
smart mapping/
├── README.md · CLAUDE.md · progress.md     # this file, lean project memory, detailed reference
├── Dockerfile · cloudbuild.yaml            # image build (context = repo root; cloudbuild.yaml kept for reference)
├── docs/figures/                           # diagrams used in this README and the KT document
├── input/                                  # catalogue, exemplars, standalone inputs (tracked)
├── accuracy/ · observations/               # comparison reports, business follow-ups
├── trigger/                                # Cloud Functions: on_file, on_rules_doc, on_catalog_update (+ tests)
└── smart_mapping/                          # the deployable unit
    ├── cli.py                              # map / demo / batch / compile
    ├── requirements.txt
    ├── kb/                                 # knowledge base YAML (universal + 13 tenants)
    ├── sql/audit_schema.sql
    ├── tests/                              # pytest (compiler, parsing, rate, product, category, catalogue load, …)
    ├── outputs/                            # generated workbooks (tracked for reproducibility)
    └── smart_mapping/                      # the package
        ├── data.py · normalize.py · glossary.py · category.py · kb.py
        ├── retrieve.py · rerank.py · jrp.py · confidence.py
        ├── rate.py · product.py · pipeline.py · analyst_review.py
        └── gcp/  config.py · vertex_embeddings.py · bq_vectors.py · bq_audit.py
                  storage_io.py · build_vectors.py · refresh_vectors.py · compile_rules.py
```

| Module | Responsibility |
|---|---|
| `pipeline.py` | wires the eight steps for one row; Phase-3 guardrails; `MappingResult`; per-step trace |
| `cli.py` | commands; batch loop; workbook, GCS and BigQuery output; optional-column parsing |
| `retrieve.py` | TF-IDF indexes, embedding union, boost array, exemplar retrieval, merchandise-bucket lookup |
| `rerank.py` | prompt assembly, Gemini call with retries, robust JSON parsing, token capture |
| `kb.py` | YAML loading, layered glossary, rule matcher, aliases |
| `data.py` | drift-tolerant catalogue loader; exemplar corpus union; hierarchy re-derivation |
| `jrp.py` / `confidence.py` / `category.py` / `normalize.py` | steps 6, 7, 3, 1 |
| `rate.py` / `product.py` | Phase-3 signal parsing and product-class helpers |
| `analyst_review.py` | the three-sheet workbook |
| `gcp/compile_rules.py` | rule-doc compiler: coverage oracle, Gemini extraction, validation, backtest, YAML emission, staging |
| `gcp/config.py` | env-driven configuration and the cost estimate |
| `gcp/vertex_embeddings.py` · `gcp/bq_vectors.py` · `gcp/bq_audit.py` · `gcp/storage_io.py` | Vertex, BigQuery and GCS adapters |

---

## 8. Running it locally

```bash
cd smart_mapping
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

gcloud auth application-default login          # IAM auth; no API keys anywhere
export GCP_PROJECT=<project with Vertex AI + the smart_mapping dataset>
export GEMINI_MODEL=gemini-3-flash-preview GEMINI_LOCATION=global

python cli.py demo -v                                   # canonical rows end to end
python cli.py map --standalone schendel --code "TQA-M" --desc "TQA Monthly Service" -v
python cli.py batch ../input/oconnor_unmapped.xlsx --standalone oconnor            # → outputs/<name>.xlsx
python cli.py batch ../input/greg_unmapped.xlsx --standalone greg --no-exemplars   # fair test: Greg IS the exemplar corpus
python -m pytest tests -q
```

Reference data is in `input/`; the KB is in `kb/`. Retrieval needs BigQuery `code_vectors` to exist in the target project (`python -m smart_mapping.gcp.build_vectors` loads it once); without it the engine runs TF-IDF-only.

> `smart_mapping/.env` is git-ignored and must never be committed. `.env.example` is stale (it still names `gemini-2.5-flash`, which was retired on Vertex AI on 16 Oct 2026); set `GEMINI_MODEL` as above.

---

## 9. Deployment and operations (client tenant)

Project `bidata-sharedus-dev`, region `us-central1`, runtime service account `atlasdq-datacolor`. It is a shared client project: stay within the Smart Mapping resources, no destructive operations, one approved change at a time.

**Run a batch**

```bash
# automatic: upload the file
gsutil cp <tenant>_unmapped.xlsx gs://smart-mapping-engine/unmapped/

# manual
gcloud run jobs execute smart-mapping-job --region us-central1 --project bidata-sharedus-dev \
  --args="batch,gs://smart-mapping-engine/unmapped/<tenant>_unmapped.xlsx,--standalone,<tenant>,--cloud,--run-id,<tenant>-newhier-1"
# add ,--trace to log every step per row
```

Outputs: `gs://smart-mapping-engine/output/<name>.mapped.xlsx` (latest) and `output/runs/<run_id>.mapped.xlsx` (archive); BigQuery `mapping_results` + `mapping_runs`.

**Release a code change** (data changes need none of this)

```bash
docker build -f Dockerfile -t us-central1-docker.pkg.dev/bidata-sharedus-dev/cloud-run-source-deploy/smart-mapping-pipeline:v14 .
docker push   us-central1-docker.pkg.dev/bidata-sharedus-dev/cloud-run-source-deploy/smart-mapping-pipeline:v14
gcloud run jobs update smart-mapping-job --region us-central1 --project bidata-sharedus-dev \
  --image us-central1-docker.pkg.dev/bidata-sharedus-dev/cloud-run-source-deploy/smart-mapping-pipeline:v14 \
  --update-env-vars GIT_SHA=$(git rev-parse --short HEAD)
```

The live job runs tag **v13**. Keep the mapping job and the compile job on one tag.

**Triggers** (`trigger/`): `on_file` gates on prefix `unmapped/` + `.xlsx`, derives the standalone from the file name, validates it against existing `kb/` folders, claims a `_triggers/<name>#<generation>` marker (Eventarc is at-least-once) and executes the job. `on_rules_doc` gates on `rules/` + `<tenant>_rules.docx` and runs the compile job without `--apply`. `on_catalog_update` exists in code for the vectors job but is not deployed. There is no per-file opt-in flag today: any `unmapped/*.xlsx` upload starts a billable run.

**Useful queries**

```sql
SELECT standalone, run_id, n_rows, n_escalated, avg_confidence, est_cost_usd, duration_secs, gemini_model, engine_sha
FROM `bidata-sharedus-dev.smart_mapping.v_latest_runs` ORDER BY started_at DESC;

SELECT rule, COUNT(*) n FROM `bidata-sharedus-dev.smart_mapping.mapping_results`, UNNEST(rules_fired) rule
WHERE run_id = '<run_id>' GROUP BY rule ORDER BY n DESC;
```

**Cost tracking.** Every Gemini response's `usage_metadata` (prompt, candidates, *thought* tokens) and every embedding's token count are summed per run; `est_cost_usd = tokens × PRICE_*_PER_1M`. It is an estimate: the API never returns cost. Thought tokens bill at the output rate and dominate (~88 % of cost on measured runs).

---

## 10. The rule-document compiler

Analysts describe a standalone in prose (company profile, abbreviations, rules like *"OnGuard is our termite bait line; renewals are recurring"*). `gcp/compile_rules.py` turns that into advisory-grade tenant YAML:

```
read_doc → count_expected (coverage oracle) → compile_with_gemini (ONE call, Pydantic-parsed JSON)
→ normalize_compiled → validate (FAIL-CLOSED: PGs must exist in the live catalogue, predicates typed,
  no contradictions; suspect rules FLAGGED not dropped) → backtest (fire against the tenant's real codes)
→ emit_yaml → write_out  (kb_staging/<tenant>/ + REPORT.md; --apply refuses to clobber a live KB without --force)
```

The LLM does all extraction, deterministic code does all verification. No `pin_rtx_code` field exists in the compiled model, so a hallucinated code cannot be emitted. The oracle caught Gemini silently dropping two glossary bullets on the first live run; the backtest found five rules that parsed but fired on none of Schendel's 224 codes. Promotion from `kb_staging/` to `kb/` is a deliberate manual step.

```bash
python cli.py compile Rules_Schendel.docx schendel --backtest ../input/schendel_unmapped.xlsx   # stages
python cli.py compile Rules_Schendel.docx schendel --apply [--force]                           # promotes
```

---

## 11. Quality and evaluation

Comparisons use five buckets, not exact-or-miss: `EXACT` (same code or alias), `DEFENSIBLE` (same product group and class, different leaf), `SAME_PG_DIFF_JRP`, `REAL_DIFF`. "Effectively aligned" = EXACT + DEFENSIBLE; both strict and effective numbers are always reported. Reports are in `accuracy/`.

| Standalone | Codes | KB rules | Exact / right-family vs. human sheet |
|---|---:|---:|---|
| Holders | 156 | 14 | 50 % / 72 % |
| Schendel | 224 | 47 | 57 % / 84 % |
| O'Connor | 76 | 3 | 65 % / 88 % |
| InspectAll | 119 | 10 | 61 % / 78 % |
| Greg (no exemplars, no Greg KB) | 473 | 16 | 18 % exact / 63 % right-family; 27 of 29 on rule-covered families with the KB |

The cold baseline rose from 24 % (Holders) to 39 % (O'Connor) to 51 % (InspectAll) as universal rules and retrieval improved: the knowledge compounds.

Phase-3 brands have no ground truth, so runs are validated on internal signals (class-vs-rate agreement, "initial" rule satisfaction, product-pick inspection, escalation scan), not an accuracy percentage. Six brands have run blind so far with zero row errors; class-vs-rate agreement 94–98 %; the "initial" rule satisfied on every applicable row; escalation from 28 % (Magic, the cleanest) to 73 % (Griffin, driven by 288 blank legacy codes).

Automated tests (`smart_mapping/tests`, 76 cases + 12 in `trigger/`) cover the compiler, re-rank JSON parsing, rate and product signals, category pinning, catalogue loading across both export shapes, exemplar hierarchy re-derivation and KB/catalogue sync. The batch loop and the end-to-end engine path are exercised by `demo` and live runs, not by unit tests.

---

## 12. Known limitations and roadmap

| Area | Issue | Next step |
|---|---|---|
| Model lifecycle | production uses a preview alias (`gemini-3-flash-preview`), not pinned on the job; previews can be retired without notice (the 2.5 family 404s since 16 Oct 2026). Probe on 21 Dec 2026: only `gemini-3.5-flash` resolves as a GA alternative here (~3× price, ~2× thinking tokens) | pin `GEMINI_MODEL` on the job; benchmark 3.5-flash on one brand |
| Throughput | sequential, ~13 s/row; 893 rows ≈ 3 h; output written only at the end | bounded-concurrency re-rank; checkpoint partial output |
| Human loop | reviewed-mappings sync (adjudications writer) and KB promotion are manual | deploy the scheduled sync; `cli.py promote <tenant>` |
| Trigger hardening | any `unmapped/*.xlsx` upload starts a run | re-introduce a per-file opt-in gate before go-live |
| Catalogue gaps | no per-SKU product codes; Termite has no merchandise bucket | raised with the catalogue owner; keep flagging |
| Pipeline edge | a model pick outside the catalogue yields blank hierarchy and low confidence but no explicit error | validity check + tagged fallback with `escalate = true` |
| Code structure | `cmd_batch` is a ~200-line function; the Gemini client is not injectable; engine path lacks unit tests | extract a batch runner; inject the client; add engine tests with a fake |
| Local dev | `smart_mapping/.env` and `.env.example` still name the retired `gemini-2.5-flash` | set `GEMINI_MODEL=gemini-3-flash-preview` |

---

## 13. Configuration reference

All values are environment-driven (`gcp/config.py`); nothing is hard-coded.

| Variable | Default | Purpose |
|---|---|---|
| `GCP_PROJECT` | `smart-mapping-engine` | project for every client (`bidata-sharedus-dev` on the job) |
| `GCP_REGION` | `us-central1` | embeddings and Cloud Run region |
| `BQ_LOCATION` / `BQ_DATASET` | `US` / `smart_mapping` | audit dataset |
| `BQ_VECTORS_TABLE` | `code_vectors` | vector index |
| `GCS_INPUT_BUCKET` / `GCS_DATA_BUCKET` / `GCS_OUTPUT_BUCKET` | `<project>-input/-data/-output` | all three = `smart-mapping-engine` in the tenant |
| `GCS_OUTPUT_PREFIX` | empty | `output/` in the single-bucket layout |
| `GEMINI_MODEL` / `GEMINI_LOCATION` | `gemini-3-flash-preview` / `global` | re-rank model and endpoint |
| `VERTEX_EMBED_MODEL` | `text-embedding-005` | embedding model |
| `PRICE_IN_PER_1M` / `PRICE_OUT_PER_1M` / `PRICE_EMBED_PER_1M` | `0.50` / `3.00` / `0.025` | USD per million tokens for the estimate |
| `KB_DIR` / `SMART_MAPPING_DATA_DIR` | repo paths | set by the job to the synced bucket copies |
| `GIT_SHA` | empty | recorded in `mapping_runs.engine_sha` |

CLI: `python cli.py map|demo|batch|compile` (see `python cli.py <cmd> --help`); `python -m smart_mapping.gcp.refresh_vectors [--cloud]`; `python -m smart_mapping.gcp.build_vectors`.
