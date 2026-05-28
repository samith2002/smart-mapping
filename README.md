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

---

## Repository structure

```
smart_mapping/
├── cli.py                     # entry point: map / demo / batch
├── requirements.txt
├── .env.example
├── kb/                        # the knowledge base (YAML)
│   ├── universal/
│   ├── holders/
│   └── schendel/
└── smart_mapping/             # the package
    ├── data.py                # load RTX catalog + labeled mappings
    ├── glossary.py            # legacy structural patterns (prefix/suffix tags)
    ├── kb.py                  # KB loader + rule matcher (KnowledgeBase, StandaloneKB)
    ├── normalize.py           # Step 1
    ├── category.py            # Step 2
    ├── retrieve.py            # Step 4 — hybrid TF-IDF ∪ embeddings retriever
    ├── embeddings.py          # Gemini embeddings + FAISS index (cached)
    ├── rerank.py              # Step 5 — Gemini re-rank
    ├── jrp.py                 # Step 6
    ├── confidence.py          # Step 7
    └── pipeline.py            # Step 8 — wires all steps, emits MappingResult
```

> Excel data files, generated CSV/PPTX outputs, the `.env`, and `.embcache/` are git-ignored.

---

## Setup

```bash
cd smart_mapping
pip install -r requirements.txt

cp .env.example .env
# edit .env and add your key:
#   GEMINI_API_KEY=...
#   GEMINI_MODEL=gemini-2.5-flash
#   GEMINI_EMBED_MODEL=models/gemini-embedding-001
```

The pipeline reads the RTX catalog and labeled mapping workbooks from the **parent directory** (not committed — supply them locally):
`RTX_TERM_Reference_sheet.xlsx`, `prod_mappings.xlsx`, `AssuredServiceCode_RNAPPSC_MAPPED 1.xlsx`.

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

**Batch-map a CSV** (columns: `standalone, source_code, source_description, source_class`):

```bash
python cli.py batch path/to/input.csv --out mapped.csv
```

Output columns include: `rtx_code, rtx_description, category, product_group, service_line, jrp, confidence, pattern, escalate, rationale, rules_fired, drift_alternative`.

A live progress log is written alongside the output (`*.progress.log`); rows are written incrementally.

---

## Results

Measured against analyst-mapped ground truth:

| Standalone | Labeled rows | Exact match | Right family (Category/PG) |
|-----------|-------------:|------------:|---------------------------:|
| Holders | 54 | 50% | 72% |
| Schendel | 197 | 57% | 84% |

**Schendel accuracy growth by layer:** `~24% (no KB) → 43% (+KB rules) → 57% (+fixes & hybrid retrieval)`.

"Right family" is consistently high — the engine reliably knows *what kind* of service a code is; the remaining gap is fine-grained sub-code choice and arbitrary business mappings.

### Where the misses come from

| Failure mode | Share | Meaning | Fix |
|--------------|------:|---------|-----|
| Re-rank miss | ~42% | Right code was on the table; LLM mis-picked | Better prompt / surgical pins |
| Recall miss | ~45% | Right code never retrieved | Hybrid retrieval + KB pins |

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
