# CLAUDE.md — Smart Mapping project memory (lean index)

> Always-loaded essentials: what the project is, the pipeline spine, principles,
> anti-patterns, and style. **Detailed reference lives in `progress.md`** — load
> it on demand when you need specifics (schema, tenant deployment, KB internals,
> commits, etc.). This split keeps the context window small.

## What this project is

A hybrid pipeline that maps each acquired pest-control standalone's service
codes to RTX's canonical codebook. RTX is the parent; standalones (Greg,
Cooper, Holders, Schendel, O'Connor, InspectAll, Capelouto, Knoxville,
Assured…) each have their own coding. The engine = **rules + retrieval (RAG)
+ LLM**, with confidence-gated human review.

GitHub: `samith2002/smart-mapping`. `make_ppt.py` is NOT in the repo (standing instruction).

## Pipeline — 8 steps (the spine)

1. **Normalize** — clean text + expand glossary (universal + tenant).
2. **Consult KB** — match rules; collect suggestions, pins, drift alternatives.
3. **Pin Category** — lock top-level RTX bucket (6 categories).
4. **Retrieve** — **hybrid: TF-IDF ∪ embeddings** over RTX catalog; KB boosts +
   nearest exemplars. **Union not score-max** (key design choice: recall 77%→82%).
   TF-IDF is in-memory from the catalog; embeddings = BQ `VECTOR_SEARCH` over `code_vectors`.
5. **LLM Re-rank (Gemini)** — reads candidates + KB rules + exemplars, picks ONE.
6. **Classify J/R/P** — RTX class > KB hint > keyword fallback.
7. **Confidence** — composite; rows below threshold (or pattern gap / jrp conflict) escalate.
8. **Emit** — code + hierarchy + jrp + rationale + rules_fired + drift_alt.

> **Rules ADVISE → Retrieval supplies options → LLM decides → Confidence gates a human.**

Entry: `smart_mapping/cli.py` (`map` / `demo` / `batch`). Package modules:
`data · normalize · category · retrieve · embeddings · kb · rerank · jrp · confidence · pipeline`.

## Current models & infra (one-liners; full detail in progress.md)

- **Re-rank**: `gemini-3-flash-preview` via **global** endpoint; SDK = **google-genai**
  (the `vertexai` SDK is gone). 2.5 family retires 2026-10-16; preview model — swap to a
  stable Gemini-3 Flash id before client go-live.
- **Embeddings**: `text-embedding-005`, 768d, L2-normalized; BQ `VECTOR_SEARCH` COSINE.
- **Token/cost tracking**: usage_metadata (prompt/output/**thought**) + embed tokens captured
  per run → `mapping_runs`; `est_cost_usd` = tokens × env rates (estimate; API never returns cost).
- **BigQuery audit schema** (normalized, replaces flat `mappings`): `code_vectors` +
  `mapping_runs` / `mapping_results` / `mapping_adjudications` + views `v_latest_runs` /
  `v_current_mappings`. DDL `sql/audit_schema.sql`, writer `gcp/bq_audit.py`.
- **Client tenant `bidata-sharedus-dev` is LIVE** (deployed + smoke-tested 2026-06-30):
  Cloud Run Job `smart-mapping-job` runs as SA `atlasdq-datacolor`, single bucket
  `gs://smart-mapping-engine` (`kb/`,`input/`,`unmapped/`,`output/`). **See progress.md +
  memory `client-tenant-working-rules`.**

## Key principles & non-obvious decisions

- **Surgical pins, not broad ones.** Over-broad pins HURT (`tqa_onetime` grabbed an Exclusion
  row retrieval would have got right). With good retrieval, fewer pins are needed.
- **Strengthened prompt makes pins bind harder** (rerank instructs the LLM to follow pins unless
  the description clearly contradicts). Double-edged: right pins land, wrong pins also land.
- **Don't pin defensible alternatives.** PEST-1-1-1 vs PEST-1-5-1 when both are General Pest / J →
  don't force one; that's overfitting to unverified data.
- **Defensible bucket in comparisons** — five buckets, not exact/miss: `EXACT`, `DEFENSIBLE`
  (same PG + same J/R/P), `SAME_PG_DIFF_JRP`, `REAL_DIFF`. "Effectively aligned" = EXACT+DEFENSIBLE;
  report both strict and effective numbers.
- **Cold baseline keeps rising** as universal rules + retrieval improve (Holders 24% → O'Connor 39%
  → InspectAll 51%) — evidence of compounding.
- **Surgical pins / per-tenant precision over universal sprawl** — never make universal rules
  tenant-pollutey; prefer tenant-level handling.

## Anti-patterns to avoid

- Don't put RNAPP back unless we have a verified non-RTX catalog with reachable codes.
- Don't add Assured's mappings back as exemplars until they're signed off.
- Don't make universal rules tenant-pollutey (e.g. adding "outpost" to freq exclusion just for Greg).
- Don't pin a defensible alternative just to match an unverified dev sheet.
- Don't `git add -A` blindly — `make_ppt.py` shouldn't be committed. Verify staged files before commit.
- Don't run Greg/Cooper with exemplars on for "accuracy testing" — it's circular (use `--no-exemplars`).
- **Client tenant (`bidata-sharedus-dev`)**: stay in scope, no destructive ops, every op
  approval-gated, one step at a time. (memory `client-tenant-working-rules`)

## Things the user values (style)

- **Honest, calibrated answers** over optimistic ones. If we didn't measure it, say so. Call estimates estimates.
- **Concrete examples over abstract bullets** — named codes and visible candidates.
- **Per-tenant precision over universal sprawl** — pins should be surgical.
- **Tight communication** — short status updates during long batches, decisive summaries.
- **Don't push without asking** for non-trivial changes. Commit messages mention WHY, not just WHAT.
- **`.env` never committed.**

## Detailed reference → `progress.md` (load on demand)

Read `progress.md` when you need any of:
- **Folder hierarchy** (full tree)
- **Knowledge sources** (RTX catalog, exemplars, RNAPP/Assured history)
- **KB structure** — matcher predicates, `and_` aliases (fail-closed), rule fields + boost amounts
- **Tenants table** — codes, KB rule counts, accuracy per standalone
- **Universal rules** — frequency guard + exclusions, InspectAll override, aliases, disambiguation, how_to
- **Models & SDK** — full Gemini/embeddings/google-genai/token-cost detail + verified rates
- **BigQuery audit schema** — full column lists, partitioning/clustering, the 2 views
- **Client tenant deployment** — runtime SA, image build/push (why not `--source`), bucket layout,
  env config, what's not yet deployed, still-missing access
- **CLI flags** — batch/map/demo, `--no-exemplars`, column aliases
- **Greg no-exemplar fair test** — calibration numbers
- **Realistic analyst time estimates** — tiers + speedup
- **Deck editing notes** — python-pptx removal-set gotcha, visual convention, color palette
- **Latest commits** — orientation
- **Open questions / next moves**
