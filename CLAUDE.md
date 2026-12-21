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
- **Client tenant `bidata-sharedus-dev` is LIVE** — Cloud Run Job `smart-mapping-job` as SA
  `atlasdq-datacolor`, bucket `gs://smart-mapping-engine` (`kb/`,`input/`,`unmapped/`,`output/`,`staging/`).
  Image history: v6 dual-format reader → v7 request-timeout → **v8** 504-retry → **v9** generic
  `*_prod_mappings` loader (JP Pest exemplars, 379) → **v10** Phase-3 rate integration → **v11**
  PEST-1-1-1 initial fallback → **v12** SERVICE_TYPE product prior (built local Docker + push; Cloud
  Build is forbidden for this account — see below).
  Job reads `input/` + `kb/` from the synced bucket, so data files go live without a rebuild; a new
  loader/pipeline change needs a rebuild. **See progress.md + memory `tenant-deploy-state` /
  `client-tenant-working-rules`.**

- **Phase 3 (IN PROGRESS since 2026-07-30)** — onboarding 20 acquired brands, 5/week over 4 weeks
  (roadmap green rows; JP→exemplars, Pestech data pending). Amy's dump adds a 12-month
  **Job/Initial/Contract rate split** per code → `rate.py` `RateSignal` (dominant=argmax; Contract→R,
  Job/Initial→J; `force_initial` from the description with a "no initial" negation guard). OPTIONAL
  signal — no-op when a row lacks the rate columns, so the 13 prior standalones stay byte-identical.
  Effects: retrieve boosts candidates to the dominant J/R class + Initial codes; rerank prompt gets a
  SERVICE-TYPE HISTORY block; jrp uses a strong split as prior + flags code-vs-rate conflict; post-rerank
  guardrails (beat exemplars, but never override a correct pick) enforce **desc says "initial" → must be
  an Initial code** (switch to a retrieved Initial code, else FLAG — no blind fallback yet, awaiting
  Amy's generic-Initial fallbacks) and **never termite→pest**. **Initial is a KIND of Job (J), not a 4th
  class.** **SERVICE_TYPE product prior (v12, WIRED 2026-08-05, `product.py`)** — Amy's per-code
  `SERVICE_TYPE` (S/P) flag replaces keyword-inferred Product, as a STRONG PRIOR + disagreement flag
  (NOT a hard override — the flag is ~93% clean; Magic mislabels "CC FEE"/"Carpenter Ant Renewal" as P).
  **Switch-or-flag, code↔class COUPLED** — switch the chosen *code* to a product code and let J/R/P
  derive from it; never stamp class=P on a service code. **P**: not-a-product pick → retrieved product
  candidate, else category merchandise bucket (`PEST-1-9-1`); non-product desc (fee/renewal/…) or an
  `initial` conflict → FLAG. **S**: merchandise pick + non-product desc → switch to service code;
  product-like desc → soft-keep + flag. Optional/no-op when the `SERVICE_TYPE` column is absent (prior
  standalones byte-identical). `is_product_class` = rtx_class `*P` only (excludes `*D` discounts +
  stored-product-pest *services*). **CORRECTION: the earlier "RK ~39% merchandise inflation" was mostly
  a MISREAD** — with the flag visible, RK is genuinely **56% product** (285/513, a trap/glueboard
  distributor to grocery chains); true over-inference (S→merch) was only 13 rows, and the real error was
  the opposite — **under-inference: 88 of 285 true products were missed** (mapped to service codes),
  which the prior fixes. Catalog has 14 category-level merchandise buckets + 21 equipment SKUs (Hextio/
  Viruskiller) but NO per-SKU trap codes, and **Termite has no `-9-1` bucket** (`TERM-2-9-1` sits under
  "Home & Bldg Services") → a Termite flag=P with no retrieved product code FLAGs. Blind runs (no GT) for
  Amy's review → her corrections feed back as exemplars. Amy's fallback rule (2026-08-03): Pest initial + no
  Initial code retrieved → **PEST-1-1-1**; termite initial → a termite-category Initial or FLAG (NEVER
  PEST-1-1-1). Runs so far (all blind, no GT — validate rate J/R + initial rule + quality scan, not an
  accuracy %): `suburban-newhier-1` (initial 27/27, J/R ~90%), `rk-newhier-1` (J-vs-R ~98%, merchandise
  inflated by the SERVICE_TYPE gap), `action-pest-control-newhier-1` (546, 0 err, J/R 97%, initial 22/22,
  PEST-1-1-1 ×12), `all-florida-pest-control-newhier-1` (155, 0 err, J/R 94%), `griffin-pest-solutions-newhier-1`
  (**893, 0 err, J/R 96%, initial 19/19 incl. 7 PEST-1-1-1, P 9/10 correct — no merchandise inflation
  since descs are explicit; 73% needs-review driven by 288 blank/inactive legacy codes**),
  `magic-exterminating-newhier-1` (466, 0 err, J/R 98%, initial 17/17 incl. 7 PEST-1-1-1, P 41/44
  correct; **28% real-desc escalation — cleanest brand yet**; 3 P mislabels caught: CC FEE etc). **All
  runs BEFORE v12 mapped Product by INFERENCE** (no SERVICE_TYPE) — Russell's (Week-2) is the first live
  test of the v12 product prior. **Perf ceiling: Griffin's 893 rows took ~3h at ~13s/row sequential —
  parallelize rerank before the next large brand; also bumped the Cloud Run Job task timeout 3h→8h
  (28800s) so big runs can't be killed mid-run (output is written only at the END, so a timeout =
  nothing).** Naming: `<standalone>-newhier-1.mapped.xlsx` under `output/runs/`. Week-1:
  Suburban/RK/Action/AllFlorida/Griffin ✅, Pestech ⛔ (no data). Week-2: Magic ✅, Russell's IN PROGRESS.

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
- **Phase-3 inputs: include the `SERVICE_TYPE` (S/P) column** so the v12 product prior fires (else it's
  a no-op and Product falls back to inference). NOTE: the old "RK put ~39% into merchandise by inference"
  framing was a MISREAD — RK is genuinely ~56% product; the real gap was 88 MISSED products, now fixed by
  the prior. Don't hard-trust the flag: it's ~93% clean (mislabels exist) — the prior flags disagreements,
  never silently forces.
- **Rate columns are PROPORTIONS summing to ~1 (dominant = argmax), NOT 0/1 flags** — and confirm the
  column order (Job / Initial / Contract) before trusting a read; a misread once looked like a J-vs-R bug.
- **Don't score a Phase-3 brand vs "ground truth"** — the dump has no RTX targets; runs are blind for
  Amy's review. Validate the rate J/R match + initial rule + quality scan instead of an accuracy %.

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
