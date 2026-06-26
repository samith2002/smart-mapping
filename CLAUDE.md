# CLAUDE.md — Smart Mapping project memory

> Session notes for future Claude sessions. The README is the public-facing doc;
> this file captures decisions, tensions, conventions, and anti-patterns that
> would be expensive to re-derive.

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
77f80a2  Update Smart Mapping deck (manual tweaks)
7cf4c5b  Redesign slides 5, 9, 10 with concrete input cards
8273cb7  Add Smart Mapping pipeline deck; track .pptx
b8d74fa  Fix Greg esr_bedbug rule: split ESR31 from ESR-BBH/L
486c9c6  Add Greg KB: 16 patterns
abc0f11  Add --no-exemplars flag
c70cfbf  Add Knoxville standalone
78b966b  Add Capelouto standalone
bca8cea  Add InspectAll standalone
3fafaef  Drop RNAPP catalog and the Assured workbook dependency
```

## Open questions / next moves discussed but not done

- Promote Greg's K9, ESS family-collapse, or INM-prefix-flip patterns to universal? (Schendel and others may benefit but not verified.)
- Build a Cooper KB (Cooper is 445 codes with no tenant KB; would mirror Greg's structure).
- Add `outpost` to universal frequency exclude list to fix `z-OMS*` Greg edge case.
- Rule miner — auto-propose pins from labeled mappings for analyst approval (discussed conceptually, not built).
- Embeddings backend is Vertex AI **`text-embedding-005`, 768d** (env `VERTEX_EMBED_MODEL`, default in `gcp/config.py`). Verified live: the `code_vectors` table holds 885 rows × 768-dim vectors. (Earlier notes said `gemini-embedding-001`/3072d — that was wrong.) Could swap to local sentence-transformers if API cost becomes an issue.

## BigQuery tables (live — project `smart-mapping-engine`, dataset `smart_mapping`)

Two tables; the pipeline opens both via `gcp/config.py` (`vectors_fqn` / `mappings_fqn`).

- **`code_vectors`** (885 rows) — the RAG search index behind Step 4. One row per RTX code: `rtx_code` (REQUIRED), `rtx_description`, `category`, `product_group`, `service_line`, `rtx_class`, `source`, `embedding` (REPEATED FLOAT, **768d**). Kept in sync incrementally by `refresh_vectors.py` (embed new/changed, upsert, drop removed).
- **`mappings`** (audit log, append-only) — one row per mapped code, every run. Cols: `run_id`, `standalone`, `source_code`, `source_description`, `rtx_code`, `rtx_description`, `category`, `product_group`, `service_line`, `jrp`, `confidence` (FLOAT), `pattern`, `escalate` (BOOL), `rules_fired`, `rationale`, `mapped_at` (TIMESTAMP). **Never deduped** — re-running a standalone appends a fresh `run_id` batch, so "latest" queries must filter by most-recent `run_id` per standalone. No partitioning/clustering yet.
