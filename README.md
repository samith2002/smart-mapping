# Smart Mapping

Automated service-code normalization for RTX acquisitions — a **hybrid pipeline** that maps each acquired company's service codes to RTX's canonical codebook using deterministic rules, retrieval (RAG), and an LLM.

---

## The problem

RTX is a parent company that grows by acquiring small pest-control companies ("standalones" — Greg, Cooper, Assured, Holders, Schendel, …). Each standalone codes its services differently:

```
MSQ-2          "Vehicle Mounted Adulticide Application"
TT BAIT C      "Termite Trelona Bait Curative"
BB CHEM 1X     "Bed Bug Chemical - 1 Time"
```

RTX reporting can't roll up until every one of these is normalized to the **single RTX codebook** (~885 official codes), each with its hierarchy: **Category → Product Group → Service Line → J/R/P** (Job / Recurring / Product).

This was done by hand, one row at a time. Smart Mapping automates it — **auto-maps what's clear, queues what's uncertain, and surfaces a rationale for every decision.**

---

## How it works — the 8-step pipeline

A source row (`standalone`, `code`, `description`) flows through:

| # | Step | What it does |
|---|------|--------------|
| 1 | **Normalize** | Clean text; expand abbreviations via the glossary (`TT → "termite trelona bait"`). |
| 2 | **Consult KB** | Match the row against universal + tenant YAML rules; collect hints, boosts, drift alternatives. |
| 3 | **Pin Category** | Lock the top-level RTX bucket (Pest / Termite / Lawn / Hygiene / Home & Bldg / Other) to shrink the search. |
| 4 | **Retrieve** | **Hybrid:** TF-IDF ∪ embeddings over the RTX catalog (KB boosts applied) + nearest labeled exemplars. |
| 5 | **LLM Re-rank** | Gemini reads the ~12-candidate shortlist + rules + exemplars and picks one, with a rationale. |
| 6 | **Classify J/R/P** | Job / Recurring / Product, from the chosen code's RTX class, KB hint, or keyword fallback. |
| 7 | **Confidence** | Composite 0–1 score from every stage's decisiveness; low scores are flagged for review. |
| 8 | **Emit** | Output code + hierarchy + J/R/P + confidence + pattern tag + fired rules + rationale. |

> **Rules ADVISE → the LLM DECIDES → the confidence score decides if a HUMAN reviews.**

---

## Three knowledge sources

| Source | What it is | Role |
|--------|-----------|------|
| **RTX Catalog** (`RTX_TERM_Reference_sheet.xlsx`) | ~885 official codes + hierarchy | Source of truth — every output must be a real RTX code. |
| **Exemplars** (the labeled `*_prod_mappings` / dev files) | ~1,000+ past mappings across standalones | Retrieved by similarity — "what did we map before?" |
| **Knowledge Base** (`kb/*.yaml`) | Analyst rules & pins, distilled | The playbook behind the mappings. |

The LLM never sees all of this at once. For each row we assemble a small **one-page brief** (the candidate shortlist + a few similar past mappings + matching rules) and hand it to Gemini.

---

## Hybrid retrieval (RAG)

Step 4 combines two complementary search methods, then takes their **union**:

- **TF-IDF (lexical)** — matches rare shared words. Great when source and RTX use the same vocabulary (`trelona`, `curative`); blind when they say the same thing with different words.
- **Embeddings (semantic, Gemini `gemini-embedding-001` + FAISS)** — matches *meaning*. Catches `"one-time exclusion" ≈ "exclusion - corrective"` even with zero shared words.

**Why union, not score-max:** forcing both methods to share 8 slots makes embeddings *displace* good TF-IDF hits. The union keeps **every** TF-IDF hit and **adds** the embedding hits.

> Recall@8 (does the correct code reach the LLM?): **TF-IDF 77% → Hybrid 82%** (+10 codes recovered, 0 lost).

Embeddings are computed once and cached locally under `.embcache/`.

---

## The knowledge base — pins vs exemplars

Both are the analyst's knowledge at two different levels:

- **Exemplar** — a *raw* past mapping (`TT BAIT C-COM → TERM-2-6-208`), retrieved by similarity.
- **Pin** — the *generalized rule* behind it (`TT + bait + curative → TERM-2-6-208`), which covers every variant and even unseen codes.

Pins **advise** (boost retrieval, hint the LLM); they don't hard-replace the LLM's decision. The balance shifts as we learn a tenant: a brand-new standalone leans on universal rules + the LLM; as we capture its patterns, accuracy climbs and fewer rows need review.

### KB layout

```
kb/
├── universal/                 # applies to every standalone
│   ├── aliases.yaml           # RTX catalog duplicates (SENT RENEWAL == TERM-2-6-97)
│   ├── disambiguation.yaml    # contract→Recurring, special→Job, renewal→Recurring, …
│   └── how_to.yaml            # global glossary + J/R/P class rules
└── <tenant>/                  # e.g. holders/, schendel/
    ├── glossary.yaml          # tenant-specific abbreviations
    ├── code_patterns.yaml     # family/modality rules (suggest a code, boost, pin a PG/JRP)
    └── defaults.yaml          # default buckets for accounting/non-service rows
```

A rule can: suggest an RTX code (`pin_rtx_code`), boost a code prefix or keyword, prefer a product group, set J/R/P, or flag a **drift alternative** (a more specific code than the historical convention).

### Analyst intake — plain-English rules (S / M / L)

A new standalone's rules are collected from the analyst as a **plain-English document** (no RTX codes needed — the analyst describes *what kind of service* each code is; the engine resolves the exact code). Each intake doc has three parts:

1. **Company profile** (one row): `Standalone · Input codes · Major line(s) of business · Majority Category · Majority Product Group(s) · Majority Service Line(s) · Company-specific abbreviations? · Tier · Notes`
2. **Company-specific abbreviations** — only this company's shorthand (universal terms like `bb`/`pc`/`msq` are already known).
3. **Mapping rules** — one plain-English line per rule, e.g. *"When the code is a Trelona bait that's curative, it's a recurring termite (Subterranean) service."* Use a **family hint** (Product Group + recurring/one-time) when the exact code isn't known; only name an RTX code for arbitrary business mappings.

The doc is then compiled into the tenant's `kb/<tenant>/` YAML — abbreviations → `glossary.yaml`, rules → `code_patterns.yaml` / `defaults.yaml` — then validated and back-tested before going live.

**Effort scales by tier** (most patterns collapse into a few families; rules are added iteratively from the review queue, not all up front):

| Tier | Example | Input codes | Standalone-specific rules | Analyst effort |
|------|---------|------------:|--------------------------:|----------------|
| **Small (S)** | O'Connor | ~76 | ≤ ~10 | under 1 hr |
| **Medium (M)** | Knoxville / Holders | ~90–160 | ~8–20 | 1–3 hrs |
| **Large (L)** | Schendel | ~220 | ~20–47 | 4–6 hrs |

Worked example docs (plain English, one per tier): `observations/Rules_{S,M,L}_*.docx`.

---

## Repository structure

The repo is **self-contained** — clone it, point at a GCP project, and it runs.

```
smart mapping/                        (repo root)
├── README.md
├── Dockerfile                        # containerize for Cloud Run
├── cloudbuild.yaml                   # build image -> Artifact Registry
├── trigger/                          # Eventarc -> Cloud Run Job auto-trigger (Cloud Function 2nd gen)
├── input/                            # reference data (tracked; also lives in the data bucket)
│   ├── RTX_TERM_Reference_sheet.xlsx      # the RTX catalog (source of truth)
│   ├── prod_mappings.xlsx                 # Greg + Cooper exemplars (verified)
│   └── <standalone>_unmapped.xlsx         # standalone source files to map
├── accuracy/                         # per-standalone accuracy reports (xlsx, tracked)
├── observations/                     # findings & analyst-review workbooks (tracked)
└── smart_mapping/                    # the project
    ├── cli.py                        # entry point: map / demo / batch [--cloud]
    ├── requirements.txt
    ├── kb/                           # the knowledge base (YAML; also in the data bucket)
    │   ├── universal/                #   aliases · disambiguation · how_to · frequency
    │   └── <tenant>/                 #   per-tenant rules (greg, holders, schendel, …)
    ├── outputs/                      # generated mappings (xlsx, tracked)
    └── smart_mapping/                # the package
        ├── data.py                   # loads catalog + exemplars (env-overridable dir)
        ├── glossary.py               # structural prefix/suffix tags
        ├── kb.py                     # KB loader + rule matcher (env-overridable dir)
        ├── normalize.py              # Step 1
        ├── category.py               # Step 2
        ├── retrieve.py               # Step 4 — hybrid TF-IDF ∪ embeddings
        ├── rerank.py                 # Step 5 — Gemini re-rank (Vertex AI)
        ├── jrp.py                    # Step 6
        ├── confidence.py             # Step 7
        ├── pipeline.py               # Step 8 — wires steps, emits MappingResult
        └── gcp/                      # GCP adapters
            ├── config.py             #   central env-driven settings
            ├── vertex_embeddings.py  #   Vertex AI embeddings
            ├── bq_vectors.py         #   BigQuery vector store (VECTOR_SEARCH)
            ├── build_vectors.py      #   one-time: embed catalog -> code_vectors
            └── storage_io.py         #   GCS read/write + BigQuery audit + KB/input sync
```

> `input/`, `accuracy/`, `observations/`, `smart_mapping/outputs/`, and the `kb/`
> are tracked so a teammate can run and reproduce on a fresh clone. `.env` and
> the generated `.pptx` are git-ignored. See **Deployment on GCP** below for the
> cloud architecture.

---

## Setup (local)

```bash
cd smart_mapping
pip install -r requirements.txt

# Auth: the AI (Vertex) and data (BigQuery/GCS) use Google IAM — no API key.
gcloud auth application-default login
export GCP_PROJECT=smart-mapping-engine
```

All reference data already lives in `input/` — no extra files to supply. The
pipeline calls **Vertex AI** (embeddings + Gemini) and **BigQuery** (vector
search) using your Application Default Credentials.

---

## Usage

**Map a single row:**

```bash
python cli.py map --standalone schendel \
  --code "TT BAIT C - COM" \
  --desc "Termite Trelona Bait Curative - Commercial" -v
```

**Run the canonical demo cases:**

```bash
python cli.py demo
```

**Batch-map a standalone** — accepts an `.xlsx` (e.g. an `input/` source file with
`service_code, description, active` columns) or a `.csv`:

```bash
python cli.py batch ../input/oconnor_unmapped.xlsx --standalone oconnor
```

The final result is written to `smart_mapping/outputs/<name>.xlsx` (a CSV is used
during the run for the live `*.progress.log`, then converted). Output columns:
`rtx_code, rtx_description, category, product_group, service_line, jrp, confidence,
pattern, escalate, rationale, rules_fired, drift_alternative`.

---

## Results

Measured against analyst / dev-mapped ground truth (full reports in `accuracy/`):

| Standalone | Labeled rows | Exact match | Right family (Category/PG) |
|-----------|-------------:|------------:|---------------------------:|
| Holders | 54 | 50% | 72% |
| Schendel | 197 | 57% | 84% |
| O'Connor | 72 | 65% | 88% |

**Schendel growth by layer:** `~24% (no KB) → 43% (+KB rules) → 57% (+fixes & hybrid)`.
**O'Connor growth:** `39% (cold, no tenant KB) → 65% (+universal frequency rules + O'Connor KB)`.

The compounding shows: O'Connor started at **39% cold** — far above Holders' cold baseline (~24%) — because universal rules and hybrid retrieval carried forward from earlier standalones.

"Right family" is consistently high (72–88%) — the engine reliably knows *what kind* of service a code is; the remaining gap is fine-grained sub-code choice and arbitrary business mappings (surfaced in `observations/` for the business to adjudicate).

### Where the misses come from

| Failure mode | Share | Meaning | Fix |
|--------------|------:|---------|-----|
| Re-rank miss | ~42% | Right code was on the table; LLM mis-picked | Better prompt / surgical pins |
| Recall miss | ~45% | Right code never retrieved | Hybrid retrieval + KB pins |

---

## Deployment on GCP

The pipeline runs entirely on Google Cloud — no external API keys, no FAISS.
The LLM and embeddings are **Vertex AI**; the vector store and audit trail are
**BigQuery**; compute is a serverless **Cloud Run Job**.

### Architecture

```mermaid
flowchart TB
    A["Analyst uploads<br/>standalone .xlsx"] -->|1. upload| IN["Cloud Storage<br/>gs://…-input"]
    IN -->|2. run job| JOB

    subgraph GCP["GCP Project: smart-mapping-engine"]
      direction TB
      JOB["Cloud Run Job<br/>smart-mapping-job<br/>(runs as least-priv SA)"]
      DATA["Cloud Storage<br/>gs://…-data<br/>kb/ + input/ (catalog, exemplars)"]
      VERTEX["Vertex AI<br/>embeddings + Gemini 2.5 Flash"]
      BQ["BigQuery<br/>code_vectors (VECTOR_SEARCH)<br/>mappings (audit)"]
      OUT["Cloud Storage<br/>gs://…-output<br/>mapped .xlsx"]

      JOB -->|3. sync KB + reference data| DATA
      JOB -->|4. embed query + rerank| VERTEX
      JOB -->|5. vector search| BQ
      JOB -->|6. write xlsx| OUT
      JOB -->|6. append audit rows| BQ
    end

    subgraph BUILD["Build / Deploy lane"]
      direction LR
      GH["GitHub repo"] --> CB["Cloud Build"] --> AR["Artifact Registry<br/>pipeline:v#"]
      AR -.->|image| JOB
    end
```

### Services

| Layer | GCP service | Role |
|------|------------|------|
| Compute | **Cloud Run Job** `smart-mapping-job` | runs the 8-step pipeline (serverless, scales to zero) |
| AI | **Vertex AI** | `text-embedding-005` (Step 4) + `gemini-2.5-flash` (Step 5) — IAM auth, no key |
| Vector store + audit | **BigQuery** `smart_mapping` | `code_vectors` (VECTOR_SEARCH) · `mappings` (every result + rationale) |
| Knowledge + data | **Cloud Storage** `…-data` | `kb/` rules + `input/` (catalog + exemplars) — updatable without a rebuild |
| Files | **Cloud Storage** `…-input` / `…-output` | uploaded source files / mapped xlsx |
| Image | **Artifact Registry** + **Cloud Build** | build & store the container |
| Identity | **IAM** | one least-privilege runtime service account |

### Two cadences — what needs a rebuild

| Action | Rebuild? | How |
|--------|:--------:|-----|
| Map a standalone | No | `gcloud run jobs execute smart-mapping-job …` |
| Edit/add a **KB rule** | No | `gsutil -m rsync -r -d smart_mapping/kb gs://smart-mapping-engine-data/kb` |
| Update **exemplars** / catalog | No | upload xlsx to `gs://…-data/input/` (catalog also needs the `build_vectors` job) |
| Change pipeline **Python code** | **Yes** | `gcloud builds submit --config cloudbuild.yaml --substitutions=_TAG=vN .` then `gcloud run jobs update …` |

> **Knowledge lives in the bucket; code lives in the image.** Git is the source
> of truth for both — publish a change by `rsync`-ing to the data bucket.

### Run a standalone (cloud)

```bash
# 1. upload the source file
gsutil cp newco_unmapped.xlsx gs://smart-mapping-engine-input/

# 2. execute the job (reads input + KB + catalog/exemplars from GCS,
#    writes the mapped xlsx to GCS and audit rows to BigQuery)
gcloud run jobs execute smart-mapping-job --region us-central1 \
  --args="batch,gs://smart-mapping-engine-input/newco_unmapped.xlsx,--standalone,newco,--cloud,--run-id,run1"

# 3. results
gsutil ls gs://smart-mapping-engine-output/        # mapped xlsx
bq query --use_legacy_sql=false \
  'SELECT * FROM smart_mapping.mappings WHERE run_id="run1"'   # audit trail
```

### Auto-trigger on file upload (Eventarc + Cloud Function)

Instead of running the job by hand, an **Eventarc** trigger runs it automatically
when a file lands in the input bucket. The glue is a small **Cloud Function
(2nd gen)** in `trigger/` (Eventarc can't execute a Cloud Run *Job* directly, so
the function calls `run.jobs.run`). **Cloud Scheduler is not needed** — that is
for time-based runs, not file-drop events.

The job fires only when **all** gates pass:

1. `AUTO_TRIGGER_ENABLED` is true — global kill-switch;
2. the file ends in `.xlsx`;
3. the name contains a trigger token (`NAME_TOKENS`, default `unmapped` / `new`);
4. the object has metadata `autorun=true` — per-file opt-in (`REQUIRE_AUTORUN`).

The standalone name is derived from the file name (`holders_unmapped.xlsx → holders`).

**Deploy** (one command builds the function *and* creates the Eventarc trigger):

```bash
SA=smart-mapping-runtime@smart-mapping-engine.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding smart-mapping-engine --member="serviceAccount:$SA" --role="roles/run.developer"
gcloud projects add-iam-policy-binding smart-mapping-engine --member="serviceAccount:$SA" --role="roles/eventarc.eventReceiver"
GCS_SA="$(gcloud storage service-agent --project=smart-mapping-engine)"
gcloud projects add-iam-policy-binding smart-mapping-engine --member="serviceAccount:$GCS_SA" --role="roles/pubsub.publisher"

gcloud functions deploy smart-mapping-autotrigger \
  --gen2 --region=us-central1 --runtime=python312 \
  --source=trigger --entry-point=on_file \
  --trigger-event-filters="type=google.cloud.storage.object.v1.finalized" \
  --trigger-event-filters="bucket=smart-mapping-engine-input" \
  --trigger-location=us-central1 \
  --service-account="$SA" --run-service-account="$SA" \
  --set-env-vars="GCP_PROJECT=smart-mapping-engine,REGION=us-central1,JOB_NAME=smart-mapping-job,AUTO_TRIGGER_ENABLED=true,NAME_TOKENS=unmapped,new,REQUIRE_AUTORUN=true"
```

**Use** — upload *with* the `autorun` flag to fire a run:

```bash
gsutil cp -h "x-goog-meta-autorun:true" holders_unmapped.xlsx gs://smart-mapping-engine-input/   # runs
gsutil cp holders_unmapped.xlsx gs://smart-mapping-engine-input/                                  # staged only (no run)
```

**Control** (no code change): pause everything with
`--update-env-vars=AUTO_TRIGGER_ENABLED=false`; switch to opt-out with
`REQUIRE_AUTORUN=false`; change the match with `NAME_TOKENS=unmapped,new,reload`.

> If the input bucket is **US multi-region**, use `--trigger-location=us`. The
> function watches the *input* bucket while the job writes to *output*/BigQuery,
> so it can't retrigger itself.

### Analyst feedback loops (rules + reviewed mappings)

Analysts write to a dedicated **`gs://…-analyst-inbox`** bucket (kept separate from the
live-KB `data` bucket), with two prefixes — each picked up by its own Eventarc-triggered
Cloud Run job:

**`rules/` — standalone rule docs → KB.** A `.docx` of plain-English rules (see *Analyst
intake* above) lands here → a **compile-rules** job parses it → candidate YAML → validate +
back-test → on approval writes `code_patterns.yaml` / `defaults.yaml` / `glossary.yaml` to
**`gs://…-data/kb/<tenant>/`**. The `.docx` is the *intake*; the **compiled YAML is the live
artifact** the pipeline reads. The next `gcloud run jobs execute --standalone <tenant>`
picks it up — no rebuild. The compiler is `smart_mapping/gcp/compile_rules.py` (hybrid:
deterministic parse for structured lines + optional **Gemini** refine for fuzzy ones; writes
to a `staging_kb/` dir for review, then `--apply` writes into `kb/<tenant>/`). Nothing
auto-updates the live KB — every draft is validated (predicate/PG/code checks) and flagged
for human approval first.

*Eventarc wiring* — the same `trigger/` source ships a second function, `on_rules_doc`
(gated on the `rules/` prefix + `.docx`/`.md`/`.txt`), which executes a dedicated
**`smart-mapping-compile-job`** with the doc URI + tenant (derived from the filename). The
job runs the compiler with `--cloud`, so by default it stages YAML to
`gs://…-data/kb_staging/<tenant>/` (never the live `kb/`) — promote after review:

```bash
# one-time: the compile job (same image; entrypoint = the compiler module)
gcloud run jobs create smart-mapping-compile-job \
  --image=us-central1-docker.pkg.dev/smart-mapping-engine/smart-mapping/job:latest \
  --region=us-central1 --service-account="$SA" \
  --command=python,-m,smart_mapping.gcp.compile_rules \
  --set-env-vars="GCP_PROJECT=smart-mapping-engine,DATA_BUCKET=smart-mapping-engine-data"

# the Eventarc trigger (same source dir, different entry-point + bucket)
gcloud functions deploy smart-mapping-rules-trigger \
  --gen2 --region=us-central1 --runtime=python312 \
  --source=trigger --entry-point=on_rules_doc \
  --trigger-event-filters="type=google.cloud.storage.object.v1.finalized" \
  --trigger-event-filters="bucket=smart-mapping-engine-analyst-inbox" \
  --trigger-location=us-central1 \
  --service-account="$SA" --run-service-account="$SA" \
  --set-env-vars="GCP_PROJECT=smart-mapping-engine,REGION=us-central1,COMPILE_JOB=smart-mapping-compile-job"
```

Promote a reviewed draft to live (analyst/lead step):
`gsutil cp gs://…-data/kb_staging/<tenant>/*.yaml gs://…-data/kb/<tenant>/`.

**`reviewed/` — approved mappings → BigQuery + exemplars.** An analyst-approved `.xlsx`
lands here → an **ingest-review** job updates BigQuery `smart_mapping.mappings`
(`approved_by` / `approved_at`) and promotes the confirmed rows to **exemplars** in
`gs://…-data/input/`, so retrieval learns them on the next run.

Pattern (both): `Eventarc (prefix-scoped) → small Cloud Run job → writes to the data bucket
(KB / exemplars) or BigQuery`. The main pipeline reads KB + exemplars from the data bucket
every run, so updates apply with **no rebuild**.

> Buckets: **input** (unmapped codes, auto-triggered) · **data** (live KB + reference) ·
> **output** (mapped results) · **analyst-inbox** (`rules/` + `reviewed/`, analyst-writable).

### Auto-refresh embeddings when the RTX master changes

When the **RTX reference sheet** (the master codebook) is re-uploaded to the data
bucket, its embeddings in BigQuery `code_vectors` are refreshed automatically:

```
upload RTX_TERM_Reference_sheet.xlsx → data bucket
        │  (object.finalized, filename-filtered in code)
   Eventarc ──► on_catalog_update  (Cloud Function)
        │  fires the job
        ▼
   smart-mapping-vectors-job → embeds only NEW/CHANGED codes, upserts code_vectors,
                               drops removed codes  (re-embedding an unchanged sheet is a no-op)
```

The refresh logic (`smart_mapping/gcp/refresh_vectors.py`) is **source-agnostic**:
today it reads the catalog from the sheet; when the client provides the catalog as
a **BigQuery table**, only `_load_records()` changes — the diff + embed + upsert
core is unchanged, and the trigger becomes a scheduled/table-event refresh instead
of a file event.

**Deploy** (the job uses the same image; entrypoint = the refresh module):

```bash
SA=599659247462-compute@developer.gserviceaccount.com
IMG=us-central1-docker.pkg.dev/smart-mapping-engine/smart-mapping/pipeline:latest

gcloud run jobs create smart-mapping-vectors-job \
  --image=$IMG --region=us-central1 --service-account="$SA" \
  --command=python,-m,smart_mapping.gcp.refresh_vectors \
  --set-env-vars="GCP_PROJECT=smart-mapping-engine"

gcloud functions deploy smart-mapping-catalog-trigger \
  --gen2 --region=us-central1 --runtime=python312 \
  --source=trigger --entry-point=on_catalog_update \
  --trigger-event-filters="type=google.cloud.storage.object.v1.finalized" \
  --trigger-event-filters="bucket=smart-mapping-engine-data" \
  --trigger-location=us-central1 \
  --service-account="$SA" --run-service-account="$SA" \
  --set-env-vars="GCP_PROJECT=smart-mapping-engine,REGION=us-central1,VECTORS_JOB=smart-mapping-vectors-job,CATALOG_FILE=RTX_TERM_Reference_sheet.xlsx"
```

> The trigger watches the whole `data` bucket and filters to the master filename
> **in code** (`CATALOG_FILE`), since Eventarc filters by bucket + event type, not
> object name.

### One-time / refresh: load the vector store

After first deploy, or whenever the RTX catalog changes, embed it into BigQuery:

```bash
python -m smart_mapping.gcp.build_vectors        # embeds ~885 codes → code_vectors
```

### Build & deploy the image

```bash
gcloud builds submit --config cloudbuild.yaml --substitutions=_TAG=v1 .
gcloud run jobs update smart-mapping-job --region us-central1 \
  --image us-central1-docker.pkg.dev/smart-mapping-engine/smart-mapping/pipeline:v1
```

### IAM (runtime service account — least privilege)

`smart-mapping-runtime@smart-mapping-engine.iam.gserviceaccount.com`:
`aiplatform.user` (Vertex) · `bigquery.dataEditor` + `bigquery.jobUser` (vectors/audit) ·
`storage.objectViewer` on data/input · `storage.objectAdmin` on output ·
`logging.logWriter` + `monitoring.metricWriter`.

---

## Design notes & lessons

- **No single method is enough.** Rules alone are brittle; RAG alone can't decide between near-twins or infer business mappings; the LLM alone is non-deterministic, costly, and unauditable. The hybrid covers each one's blind spots.
- **Union beats score-max** for fusing retrievers — it never drops a good lexical hit to make room for a semantic one.
- **Pins are a scalpel, not a hammer.** Narrow, correct pins rescue near-identical "twin" codes the LLM can't tell apart; over-broad pins fire where they shouldn't and *hurt*. There's no global pins-on/off win — precision per pin is what matters.
- **Stronger retrieval → fewer pins needed.** As embeddings raised recall, the LLM more often had the right answer available on its own, reducing reliance on hard pins.
- **Data integrity matters.** Some "misses" are label mismatches (the catalog calls a group "Eastern Sub", the human file calls it "Subterranean") or genuine inconsistencies in the source data — worth normalizing/flagging rather than chasing.

---

## Limitations & roadmap

- **Per-tenant KB curation** — currently hand-authored; a **rule miner** could auto-propose pins from labeled mappings for analyst approval.
- **LLM latency** (~9s/row) and non-determinism — batch parallelization and deterministic application of high-precision pins are open improvements.
- **Retry-on-timeout** for batch runs (transient API 504s).
- **Alias-aware evaluation** and PG-label normalization to avoid scoring equivalent codes as misses.
- **Embedding backend** is Gemini today; a local model is a drop-in alternative for offline/no-API use.
