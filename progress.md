# progress.md — Smart Mapping detailed reference

> Companion to `CLAUDE.md` (the lean, always-loaded index). This file holds the
> full detail — schema, tenant deployment, KB internals, tenant table, commits,
> open questions — loaded **on demand** to save context. When durable facts here
> change, keep the matching one-liner in CLAUDE.md in sync.

## What this project is

A hybrid pipeline that maps each acquired pest-control standalone's service
codes to RTX's canonical codebook. RTX is the parent; standalones (Greg,
Cooper, Holders, Schendel, O'Connor, InspectAll, Capelouto, Knoxville,
Assured…) each have their own coding. The engine = **rules + retrieval (RAG)
+ LLM**, with confidence-gated human review.

GitHub: `samith2002/smart-mapping`

## Folder hierarchy (durable)

```
smart mapping/                      ← repo root (case-insensitive FS — also "Smart Mapping")
├── README.md
├── CLAUDE.md                       ← this file
├── Smart_Mapping_Pipeline.pptx     ← deck IS in the repo (binary tracked)
├── input/                          ← all data needed to RUN (tracked)
├── accuracy/                       ← per-standalone *_vs_Human.xlsx reports (tracked)
├── observations/                   ← business follow-up sheets (tracked)
└── smart_mapping/
    ├── cli.py                      ← entry: map / demo / batch
    ├── kb/
    │   ├── universal/              ← aliases, disambiguation, frequency, how_to
    │   └── <tenant>/               ← code_patterns + optional defaults / glossary
    ├── outputs/                    ← generated mappings (tracked, xlsx)
    └── smart_mapping/              ← the package
        ├── data.py · normalize.py · category.py · retrieve.py · embeddings.py
        ├── kb.py · rerank.py · jrp.py · confidence.py · pipeline.py
```

`make_ppt.py` is NOT in the repo (user's standing instruction). The deck is
edited directly via `python-pptx` when needed.

## Pipeline — 8 steps

1. **Normalize** — clean text + expand glossary (universal + tenant).
2. **Consult KB** — match rules; collect suggestions, pins, drift alternatives.
3. **Pin Category** — lock top-level RTX bucket (6 categories).
4. **Retrieve** — **hybrid: TF-IDF ∪ embeddings** over RTX catalog; KB boosts
   applied; nearest exemplars pulled too. **Union not score-max** (was the key
   design choice — max-fusion displaces TF-IDF hits; union keeps every TF-IDF
   hit + adds embedding hits → recall 77% → 82%, +10 / −0).
5. **LLM Re-rank (Gemini)** — reads candidates + KB rules + exemplars + the
   "follow precise pins" prompt and picks ONE.
6. **Classify J/R/P** — RTX class > KB hint > keyword fallback.
7. **Confidence** — composite of decisiveness; rows below threshold escalate.
8. **Emit** — code + hierarchy + jrp + rationale + rules_fired + drift_alt.

> **Rules ADVISE → Retrieval supplies options → LLM decides → Confidence gates a human.**

## Knowledge sources

- **RTX catalog** = `input/RTX_TERM_Reference_sheet.xlsx` — single source of truth (~885 codes). Every output must be a real RTX code.
- **Exemplars** = `input/prod_mappings.xlsx` — Greg (472) + Cooper (446) = 918 verified labeled mappings. **Assured EXCLUDED** while under review; the function `_load_assured_mappings()` is gone (removed entirely in the RNAPP cleanup). To re-add later, restore the function and call it from `load_mappings()`.
- **RNAPP catalog REMOVED.** Was ~99% subset of RTX (1 unique unreachable code). Pipeline now opens **only two workbooks**: RTX + prod_mappings.
- **KB** = `smart_mapping/kb/*.yaml` — universal + per-tenant.

## KB structure (matcher predicates available)

```
matches:
  source_code_prefix: "TT"
  source_code_suffix: "-C"
  source_code_regex: "^ESR[0-9]+(-FU[0-9]+)?$"
  desc_contains: "monthly"
  desc_contains_any: [a, b, c]
  desc_contains_all: [a, b]                # all must be present (AND)
  exclude_if_desc_contains: [bee, mosquito, ...]   # guard — rule does NOT fire if any term present
  exclude_if_source_code_prefix: ["z-"]
```

`and_<key>` aliases are accepted (the matcher strips `and_` prefix). Unknown
predicates **fail closed** so typos can't silently over-match.

Rule fields:
- `pin_rtx_code: "X"` → strong suggestion + SUGGEST_BOOST 0.40 (Bug-1-fix
  forces pinned code into candidate list even past category lock)
- `pin_pg` / `pin_jrp` → suggestions for product group / J-R-P
- `boost_rtx: {code_prefix: "C "}` → PREFIX_BOOST 0.20
- `prefer_rtx_with_keyword: [...]` → KEYWORD_BOOST 0.10
- `boost_pg_priority: [...]` → PG_PRIORITY_BOOST 0.08
- `drift_alternative: "X"` + `drift_note: "..."` → surfaced to LLM + output
- `confidence_boost: +0.20`

## Tenants — current state

| Tenant | Codes | KB rules | Exact / Right-family (vs dev/verified) |
|---|---|---|---|
| **Holders** | 156 | 14 | 50% / 72% |
| **Schendel** | 224 | 47 | 57% / 84% |
| **O'Connor** | 76 | 3 | 65% / 88% |
| **InspectAll** | 119 | 10 | 61% / 78% |
| **Capelouto** | ? | ~8 | (collaborator added; reports in accuracy/) |
| **Knoxville** | ? | ~8 | (collaborator added; reports in accuracy/) |
| **Greg** | 473 | 16 | (no test vs dev; no-exemplar floor 18% / 63%) |
| **Cooper** | 445 | — | no KB yet |

Each tenant only has the YAML files it needs (sparse design). `glossary.yaml`
absent = no unique abbreviations; `defaults.yaml` absent = no special
accounting overrides. Greg has just `code_patterns.yaml` because Greg's
abbreviations ARE the universal `how_to.yaml`.

## Universal rules — important details

- **`frequency.yaml`**: maps `"<freq>" → PC <freq>` codes (Schendel TQA + O'Connor Agriculture/Commercial/Pest). **Guarded** with `exclude_if_desc_contains` for `[bed bug, mosquito, tick, termite, drywood, sentricon, trelona, bird, bat, wildlife, lawn, turf, weed, fertiliz, fumigation, bee]` — so pest-specific monthly/quarterly programs keep their own family.
- **InspectAll OVERRIDES** the frequency guard for its tenant (its business model bundles mosquito/flea/fire-ant INTO general pest). This is the cleanest example of tenant-overrides-universal.
- **`aliases.yaml`**: catalog duplicates — `SENT RENEWAL ⇔ TERM-2-6-97`, etc.
- **`disambiguation.yaml`**: contract→Recurring, special→Job, renewal→Recurring, R-prefix→residential, animal trapping→Wildlife.
- **`how_to.yaml`**: the original Greg/Amy abbreviations + class rules
  (`BB→bed bug`, `PC→pest control`, `Maintenance→R`, `One Time/1x/Special→J`).
  Originally transcribed from the now-deleted Assured workbook's HowTo tab.
  Note: these are universal industry conventions, NOT Assured's
  (unverified) mapping judgments — safe to keep.

## Key principles & non-obvious decisions

- **Surgical pins, not broad ones.** Over-broad pins HURT (the `tqa_onetime` case bit us — it grabbed an Exclusion row that retrieval-only would have got right). When the engine has good retrieval, fewer pins are needed.
- **Strengthened prompt makes pins bind harder** (rerank.py instructs the LLM to follow pins unless description clearly contradicts). This is double-edged: right pins land, wrong pins also land.
- **Don't pin defensible alternatives.** When dev says PEST-1-1-1 and we say PEST-1-5-1 but both are General Pest / J → don't force one over the other; that's overfitting to unverified data.
- **Defensible bucket in comparisons.** Comparison classification has FIVE buckets, not just exact/miss:
  - `EXACT` (same code or alias)
  - `DEFENSIBLE` (same PG + same J/R/P → same reporting rollup, different leaf)
  - `SAME_PG_DIFF_JRP` (rollup affected)
  - `REAL_DIFF` (wrong family)
  - "Effectively aligned" = EXACT + DEFENSIBLE. Report both strict and effective numbers.
- **Cold baseline keeps rising** as universal rules + retrieval improve: Holders 24% → O'Connor 39% → InspectAll 51%. Strong evidence of compounding.

## CLI flags worth remembering

```
python cli.py batch <path>.xlsx --standalone <name>      # exemplars ON (default)
python cli.py batch <path>.xlsx --standalone <name> --no-exemplars
                                                         # for fair-testing Greg/Cooper
                                                         # (their own answers are IN the exemplar corpus)
python cli.py map --standalone X --code Y --desc Z -v    # single row with full trace
python cli.py demo                                       # canonical demo rows
python cli.py compile <doc>.docx <tenant>                # rule-doc -> STAGED KB yaml
python cli.py compile <doc>.docx <tenant> --backtest codes.xlsx   # + per-rule fire counts
python cli.py compile <doc>.docx <tenant> --apply        # promote to LIVE kb/ (refuses to
                                                         # clobber an existing KB w/o --force)
```

Batch reads `.xlsx` or `.csv` directly. Column aliases recognized: `service_code` / `source_code` / `code` / `Service Code` / `Service`. Class: `source_class` / `class` / `Class`. Output is auto-converted to `outputs/<name>.xlsx`; CSV exists only during the run for live `*.progress.log`.

## Greg no-exemplar fair test (important calibration)

Greg's verified mappings ARE the exemplar corpus, so testing Greg with
exemplars ON would just retrieve his own answers (~near-100% but circular).
Fair test: `--no-exemplars`.

- Greg cold (no exemplars, no Greg KB): **18% exact / 43% same-rollup / 63% right-family**
- Greg KB on a curated "obvious rows" sample (29 codes from PP/MSQ/INM/K9/ESR/ESS families) with `--no-exemplars`: **27/29 = 93%** exact (after the ESR31 split-fix). The one residual miss: `z-OMS05` → `PC MONTHLY` instead of `PEST-1-5-1` because the universal `freq_monthly` rule competes with Greg's `z_default_bucket`. Could be fixed by adding "outpost" to universal freq exclusions but accepted as acceptable.

This quantifies what exemplars + KB contribute: 18% → ~93% on rule-covered families = roughly +75 pts on the rows the patterns cover.

## Realistic analyst time estimates

| Tier | Codes | Patterns | Analyst time |
|---|---|---|---|
| Small | 50–100 | 3–10 | 1–2 days |
| Medium | 100–200 | 10–20 | 2–4 days |
| Large | 200–500 | 20–50 | 1–2 weeks |

Engine: ~10–40 min batch + analyst adjudication of ~15–25% escalated rows = ~30–60× speedup.

## Deck (Smart_Mapping_Pipeline.pptx) — editing notes

- The deck is **tracked in the repo as binary**.
- Edit via `python-pptx`. **Important**: when clearing a slide for redesign, the removal set MUST include `graphicFrame` (PPTX tables) and `contentPart` along with `sp`, `pic`, `grpSp`, `cxnSp`. Missing `graphicFrame` was the cause of "leftover content bleeding through" earlier — old tables don't get removed and overlap new shapes.
- Visual convention for "explainer" slides: **INPUT card** (navy, with tenant badge "from XXXX" + source code + description) → concrete example/comparison → green insight box → navy footer band.
- Color palette: NAVY `0x1F355E` · BLUE `0x305496` · LIGHT `0xE8EEF7` · GREEN `0x2E7D32` · LGREEN `0xC6EFCE` · AMBER `0xB78600` · LAMBER `0xFFEB9C` · RED `0xB02A2A` · LRED `0xFFC7CE` · GREY `0x555555` · MONO font `Consolas`.

## Anti-patterns to avoid

- Don't put RNAPP back unless we have a verified non-RTX catalog with reachable codes.
- Don't add Assured's mappings back as exemplars until they're signed off.
- Don't make universal rules tenant-pollutey (e.g., adding "outpost" to freq exclusion just for Greg). Prefer tenant-level handling.
- Don't pin a defensible alternative just to match an unverified dev sheet.
- Don't `git add -A` blindly — `make_ppt.py` shouldn't be committed (user instruction). Always verify staged files before commit; explicitly `git restore --staged smart_mapping/make_ppt.py` if it sneaks in.
- Don't run Greg/Cooper with exemplars on for "accuracy testing" — it's circular.

## Things the user values (style)

- **Honest, calibrated answers** over optimistic ones. If we didn't measure something, say so. If a number is an estimate, call it an estimate.
- **Concrete examples over abstract bullets** — the slide-5/9/10 rebuilds were specifically to replace abstract language with named codes and visible candidates.
- **Per-tenant precision over universal sprawl** — pins should be surgical.
- **Tight communication** — short status updates during long batches, decisive summaries.
- **Don't push without asking** for non-trivial changes. Commit messages should mention WHY, not just WHAT.
- **`.env` never committed.** API key was briefly visible in `.env.example` at one point; was scrubbed. Don't recommit it.

## Latest commits (orientation)

```
6d6ebba  Switch default re-rank model to gemini-3-flash-preview (global endpoint)
8ff5d43  Migrate from deprecated vertexai SDK to google-genai
315a567  audit: normalized run/results/adjudication tables + per-batch token & cost tracking
e2e9553  compile_rules: fix dead Gemini path, contradictory keywords, flag inferred prefixes
779de3f  Add catalog-embedding auto-refresh (Eventarc -> incremental upsert)
acd3148  Emit 3-sheet analyst-review workbook as the batch deliverable
535e6fb  Add rule-doc -> KB compiler (hybrid deterministic + Gemini)
```

## Open questions / next moves discussed but not done

- Promote Greg's K9, ESS family-collapse, or INM-prefix-flip patterns to universal? (Schendel and others may benefit but not verified.)
- Add `outpost` to universal frequency exclude list to fix `z-OMS*` Greg edge case.
- Rule miner — auto-propose pins from labeled mappings for analyst approval (discussed conceptually, not built).
- Deploy catalog-trigger + vectors-job (the unmapped + rules triggers ARE deployed).
- **Analyst upload UX** — the compiler is live but not self-service: someone still has to put the
  doc in the bucket with the right name. Google Form + Apps Script (or a Power App) → `rules/`.
- **Promotion UX** — staging→live is a manual `gsutil cp`. Deliberate (it's the human gate), but a
  `cli.py promote <tenant>` wrapper would make it less error-prone than hand-copying.
- Align the mapping job to image v4 so there's one image tag in play, not two.
- Modularity refactor (reviewer "Manju"): `cmd_batch` is still a ~200-line monolith and `rerank`
  hard-wires its client (no injection seam). ("no tests" is now stale — there are 30: 18 compiler
  + 12 trigger. `cmd_batch`/engine still untested.)
- **DONE since this list was written**: Cooper KB (+ Hometown), rule-doc→KB compiler (built AND
  deployed), autotrigger, compounding loop (analyst corrections → exemplars/KB rules).

## Models & SDK (current)

- **Re-rank LLM**: `gemini-3-flash-preview` via the **global** endpoint (`GEMINI_LOCATION=global`,
  default in `gcp/config.py`). Gemini 3 is NOT on the regional us-central1 endpoint yet.
  The 2.5 family retires on Vertex 2026-10-16, so don't anchor on it. `gemini-3-flash` is
  preview-only today — swap to a stable Gemini-3 Flash id before client go-live.
- **Embeddings**: `text-embedding-005`, **768d** (`VERTEX_EMBED_MODEL`). Returns L2-normalized
  vectors; BQ `VECTOR_SEARCH` uses COSINE.
- **SDK**: **`google-genai`** (the deprecated `vertexai` SDK was removed in `8ff5d43`).
  Auth = IAM/ADC, no API keys. `genai.Client(vertexai=True, project, location=...)`.
- **Token & cost tracking**: every Vertex call's `usage_metadata` (prompt/output/**thought**
  tokens) + embedding `.statistics.token_count` are captured per run. Output folds in thought
  tokens (Gemini 3 Flash is a thinking model; they bill at the output rate). `est_cost_usd` =
  tokens × env-driven rates (`PRICE_IN/OUT/EMBED_PER_1M`) — an ESTIMATE; the API never returns cost.
  Verified Vertex rates: $0.50 in / $3.00 out per 1M (gemini-3-flash). Output is ~88% of cost.

## BigQuery audit schema (normalized — replaces the flat `mappings` table)

DDL: `smart_mapping/sql/audit_schema.sql`. Writer: `gcp/bq_audit.py` (`write_run` + `append_results`).
The old flat `mappings` table is **superseded** (still in the sandbox, no longer written).

- **`code_vectors`** (885 rows) — RAG index behind Step 4. `rtx_code` (REQUIRED) + catalog
  metadata + `embedding` (REPEATED FLOAT, 768d). Synced by `refresh_vectors.py`.
- **`mapping_runs`** — one row per batch: counts, `prompt/output/total/embed_tokens`,
  `est_cost_usd`, timing, `gemini_model`, `engine_sha`. PARTITION BY `started_at`, CLUSTER BY `standalone`.
- **`mapping_results`** — one immutable row per mapped code: decision + `confidence`, `pattern`,
  `escalate`, `rules_fired` (ARRAY), per-row tokens. PARTITION BY `mapped_at`, CLUSTER BY `standalone, run_id`.
- **`mapping_adjudications`** — human overlay (verdict/approved_rtx_code/approved_by); kept
  separate so engine output stays immutable. Written by the (planned) reviewed-mappings sync.
- Views: **`v_latest_runs`** (newest run per standalone) and **`v_current_mappings`**
  (latest results LEFT JOIN adjudications → engine answer overridden by human correction).
- Append-only / never deduped — filter by latest `run_id` per standalone (or use the views).

## Rule-doc → KB compiler (`gcp/compile_rules.py`) — LIVE in tenant 2026-07-13

Analyst writes rules in plain English → compiled to **advisory-grade** tenant KB YAML, **staged**.

**Division of labour: the LLM translates, deterministic code verifies.** Neither is trusted alone.

```
read_doc (.docx/.md/gs://)
  → count_expected      # coverage ORACLE — counts what the doc contains, per section
  → compile_with_gemini # ONE call. Prompt-described JSON + Pydantic parse.
  → normalize_compiled  # snake_case, de-hyphenate, strip empties
  → validate            # FAIL-CLOSED: PGs must exist in the live catalog, predicates
                        #   well-formed, no contradictions. Suspect => FLAGGED, not dropped.
  → backtest            # actually FIRE the rules against the tenant's real codes
  → emit_yaml           # house style, round-trip asserted
  → write_out           # kb_staging/<tenant>/ (never live unless --apply)
```

**Why NO code pins** (the load-bearing design decision). The doc contains no RTX codes — it
describes services in prose ("OnGuard is our termite bait line"). Asking the LLM for a code would
get a plausible *hallucinated* one, and **a wrong pin is the worst failure mode we have**: it's
deterministic and it overrides retrieval AND the LLM (cf. the `tqa_onetime` over-broad-pin lesson).
Code pins in the hand-authored KBs are legitimate only because they came from **ground-truth
mining** (a human-mapped sheet where the answer is *visible*). A doc gives no such evidence.
So `_build_compiled_model` has **no `pin_rtx_code` field at all** — the compiler *structurally
cannot* emit one. It emits `matches` / `pin_pg` / `pin_jrp` / `prefer_rtx_with_keyword` / glossary.
That IS the pipeline contract: **Rules ADVISE → Retrieval supplies options → LLM decides.**

**Gotchas already paid for:**
- `response_schema` **HANGS** gemini-3-flash-preview (multi-minute, not a clean 400) once the
  nested Rule/Matches/SubRule tree + a 28-value PG enum are involved. Use `response_mime_type=json`
  + prompt-described shape + Pydantic parse. `pin_pg` is `str`, not an enum, for the same reason.
- The **coverage oracle earns its keep**: on the live Schendel run Gemini silently dropped 2
  glossary bullets. Caught and flagged. Without it they'd vanish and nobody would know.
- The **backtest earns its keep**: found 5 Schendel rules that parse fine but fire on 0 of its 224
  codes. "Valid YAML" ≠ "does anything".
- `validate_tenant()` deliberately **allows unknown tenants** (the whole point is building a KB for
  a standalone that has none). It only guards the slug — it's interpolated into a path + GCS prefix.

### Deployment (bucket-drop → auto-compile → staged)

```
analyst drops gs://smart-mapping-engine/rules/<tenant>_rules.docx
   → Eventarc object.finalized
   → fn smart-mapping-rules-trigger (entry on_rules_doc)   # gate + claim + launch (thin)
   → Cloud Run Job smart-mapping-compile-job (image v4, `cli.py compile … --cloud`)
   → gs://…/kb_staging/<tenant>/{*.yaml, REPORT.md}
   → [MANUAL] human reviews REPORT.md, then promotes to kb/<tenant>/
```

- **Same image as the mapping job** — the compiler needs `data` (catalog), `kb` (to fire rules in
  backtest), `config`, `storage_io`. It is NOT a standalone file. Hence `cli.py compile`: one image,
  one more subcommand, no second dependency set to maintain.
- **Safety, enforced twice**: the trigger's `compile_args()` never passes `--apply`, AND `write_out`
  refuses to clobber an existing KB without `--force`. **Verified**: compiled against live Schendel
  (48 code pins) + O'Connor — both KBs came through byte-identical (same md5 *and* generation).
- **`--max-retries 0`** on the job: a retry would re-run the LLM and bill the same doc twice.
- **Idempotent claim** (`_triggers/rules/<obj>#<gen>`) — Eventarc is at-least-once; without it a
  duplicate delivery double-compiles and double-bills.
- **Filename convention is STRICT** (`<tenant>_rules.docx`). The mapping trigger can validate a
  derived name against existing `kb/` folders; this one **cannot** (new tenant has none), so an
  ambiguous name is SKIPPED rather than compiled into the wrong tenant. `Rules_S_OConnor.docx`
  (how the analyst docs are actually named) is **rejected** — rename on upload.
- Backtest auto-discovers `unmapped/<tenant>_unmapped.xlsx`; missing corpus fails soft.
- **Promotion is manual, by design** — the human gate that keeps a bad LLM-proposed rule out of a
  live KB. Not automated on purpose.

## Client tenant deployment (`bidata-sharedus-dev`) — LIVE

Deployed + smoke-tested 2026-06-30. **It is a shared client prod-ish project** — see the memory
note `client-tenant-working-rules` (stay in scope, no destructive ops, every op approval-gated).

- **Runtime SA**: `atlasdq-datacolor@bidata-sharedus-dev.iam.gserviceaccount.com` (has Vertex,
  BigQuery, Storage Object User, Cloud Run Invoker). We have `actAs` + Token Creator on it.
- **Cloud Run Job** `smart-mapping-job` runs image
  `us-central1-docker.pkg.dev/bidata-sharedus-dev/cloud-run-source-deploy/smart-mapping-pipeline:vN`
  (we build locally + push — our account has AR push; we do NOT have `actAs` on the default build SAs,
  so `--source` deploy is avoided). 1 CPU / 2Gi / task-timeout 3600 / max-retries 0.
- **Single bucket** `gs://smart-mapping-engine` with folders: `kb/<standalone>/` (LIVE KBs),
  `kb_staging/<tenant>/` (compiler output, awaiting human promotion), `input/` (RTX catalog +
  prod_mappings + reviewed_mappings), `unmapped/` (files to map), `rules/` (analyst rule-docs to
  compile), `output/` (results), `_triggers/` (idempotency markers). All three `GCS_*_BUCKET` env
  vars point at it; `GCS_OUTPUT_PREFIX=output/`.
- **BigQuery** `bidata-sharedus-dev.smart_mapping` (US) — same 4-table + 2-view schema; `code_vectors`
  loaded (885, verified identical to sandbox).

**Deployed inventory (as of 2026-07-13):**

| Resource | What |
|---|---|
| Job `smart-mapping-job` | mapping pipeline, image **v3** |
| Job `smart-mapping-compile-job` | rule-doc compiler, image **v4**, timeout 900, **max-retries 0** |
| Fn `smart-mapping-autotrigger` | entry `on_file` — `unmapped/*.xlsx` → mapping job |
| Fn `smart-mapping-rules-trigger` | entry `on_rules_doc` — `rules/*_rules.docx` → compile job |
| Image tags | `v1 v2 v3 v4` (v4 = v3 + `compile` subcommand; a strict superset) |

- Both functions run as `atlasdq-datacolor` and receive **every** `object.finalized` event on the
  bucket, each gating on its own prefix. Verified isolated: dropping a `.docx` fires the compiler
  and does **not** launch a mapping run.
- `run.jobs.run` is granted at **project level or above** (job-level IAM policies are empty, yet the
  triggers launch jobs fine) — so a *new* job needs **no new binding**. We cannot read/set project
  IAM ourselves (`getIamPolicy` denied), so this was confirmed empirically.
- Jobs are independent: mapping and compile can run concurrently; they share the image, bucket and
  SA but write to different prefixes (`output/`+BQ vs `kb_staging/`).
- **Mapping job intentionally left on v3** — v4 only adds `compile`, so re-pointing it buys nothing
  today. Worth aligning both to one tag later so there's a single image to reason about.
- Unrelated job `gx-validation` exists in the tenant — **out of scope, do not touch.**
- Manual run still works: `gcloud run jobs execute smart-mapping-job --args="batch,gs://.../unmapped/X.xlsx,--standalone,<t>,--cloud,--run-id,<id>"`.
- **Not yet deployed**: catalog-trigger, vectors-job.
- **Access still missing** (for full self-service): Artifact Registry repo-create (use existing
  repo), Cloud Scheduler (planned sync), `serviceusage.services.use` (so Python ADC sets a quota
  project — we sidestep via access-token + `bq` CLI for one-offs).
