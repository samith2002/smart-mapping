"""Hermetic tests for the rule-doc -> KB compiler.

Covers the deterministic half (no Gemini, no network, no external files):
sectioning/coverage oracle, normalize (strip + de-hyphenate), the validation
layer, the emitter round-trip (incl. the family-reordering regression), and
that emitted YAML loads + fires through the real KB matcher.

Run from the smart_mapping/ dir:  python -m pytest tests/test_compile_rules.py -q
"""
from __future__ import annotations

import pytest
import yaml

from smart_mapping.gcp import compile_rules as cr
from smart_mapping.kb import StandaloneKB

# Synthetic catalog so tests don't depend on the RTX sheet.
PGS = ["General Pest", "Eastern Sub", "Wildlife", "Bed Bug", "Accounting Adjustments"]
CODES = {"PEST-1-1-1", "TERM-2-3-1"}

DOC = """Standalone-Specific Rules — Small (S)
Company profile
Acme · 40 codes · pest + termite
Company-specific abbreviations
OG = onguard termite plan
BB = bed bug
Mapping rules
When the code is an OnGuard termite plan, it's recurring termite unless renewal.
When the code is a bed-bug service, contract is recurring, special is one-time.
[Accounting] When the code is an NSF fee, it's a finance charge.
""".splitlines()


# ---- sectioning / coverage oracle -----------------------------------------

def test_count_expected_splits_sections():
    c = cr.count_expected(DOC)
    assert len(c.abbrev_lines) == 2
    assert len(c.rule_lines) == 3            # 2 "When" + 1 [Accounting]
    assert any("OnGuard" in r for r in c.rule_lines)


# ---- normalize -------------------------------------------------------------

def test_strip_empties_drops_blanks():
    d = {"a": "", "b": None, "c": [], "d": {}, "e": "x", "f": {"g": "", "h": "y"}}
    assert cr.strip_empties(d) == {"e": "x", "f": {"h": "y"}}


def test_normalize_snakes_and_dehyphenates():
    data = {"patterns": [{
        "name": "TQA Every-Other-Month",
        "source_line": "x",
        "matches": {"source_code_prefix": "TQA",
                    "desc_contains": "every-other-month",
                    "desc_contains_any": ["one-time", "1x"]},
    }]}
    out = cr.normalize_compiled(data)
    r = out["patterns"][0]
    assert r["name"] == "tqa_every_other_month"
    assert r["matches"]["desc_contains"] == "every other month"
    assert r["matches"]["desc_contains_any"] == ["one time", "1x"]  # 1x untouched


# ---- validation ------------------------------------------------------------

def _validate(rule, counts=None):
    data = {"patterns": [rule]}
    return cr.validate(data, counts or cr.DocCounts(), PGS, CODES)


def test_validate_flags_bare_string_in_list_predicate():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"exclude_if_desc_contains": "renewal"}})
    assert any("list of strings" in m for m in rep.per_rule["r"])


def test_validate_flags_noncatalog_pin_pg_and_strict_boost():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"desc_contains": "x"},
                     "pin_pg": "Nope", "boost_pg_priority": ["AlsoNope"]})
    msgs = " ".join(rep.per_rule["r"])
    assert "pin_pg 'Nope'" in msgs
    assert "boost_pg_priority 'AlsoNope'" in msgs


def test_validate_allows_subterranean_label_for_pin_pg():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"desc_contains": "x"}, "pin_pg": "Subterranean"})
    assert "r" not in rep.per_rule  # allowlisted label, no flag


def test_validate_flags_include_exclude_contradiction():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"desc_contains": "renewal",
                                 "exclude_if_desc_contains": ["renewal"]}})
    assert any("never fire" in m for m in rep.per_rule["r"])


def test_validate_flags_only_exclusion_matches():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"exclude_if_desc_contains": ["x"]}})
    assert any("over-broad" in m for m in rep.per_rule["r"])


def test_validate_flags_bad_regex():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"source_code_regex": "^C("}})
    assert any("does not compile" in m for m in rep.per_rule["r"])


def test_validate_flags_ungrounded_prefix():
    rep = _validate({"name": "r", "source_line": "a bed bug service",
                     "matches": {"source_code_prefix": "ZZ", "desc_contains": "bed"}})
    assert any("not stated in the doc" in m for m in rep.per_rule["r"])


def test_validate_flags_drift_not_in_catalog():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"desc_contains": "x"}, "drift_alternative": "NOPE"})
    assert any("not a catalog RTX code" in m for m in rep.per_rule["r"])


def test_validate_subrule_needs_exactly_one_discriminator():
    rep = _validate({"name": "r", "source_line": "s",
                     "matches": {"desc_contains": "x"},
                     "sub_rules": [{"pin_jrp": "R"}]})  # zero discriminators
    assert any("exactly one" in m for m in rep.per_rule["r"])


def test_validate_flags_duplicate_names():
    data = {"patterns": [{"name": "dup", "source_line": "s", "matches": {"desc_contains": "x"}},
                         {"name": "dup", "source_line": "s", "matches": {"desc_contains": "y"}}]}
    rep = cr.validate(data, cr.DocCounts(), PGS, CODES)
    assert any("duplicate rule name" in m for m in rep.per_rule["dup"])


def test_validate_coverage_flags_uncovered_and_fabricated():
    counts = cr.DocCounts(rule_lines=["When it is an OnGuard plan it is recurring termite"])
    data = {"patterns": [{"name": "made_up", "source_line": "totally unrelated invented text",
                          "matches": {"desc_contains": "x"}}]}
    rep = cr.validate(data, counts, PGS, CODES)
    assert any("does not match any doc bullet" in m for m in rep.per_rule["made_up"])
    assert any("UNCOVERED" in m for m in rep.file_level)


# ---- emitter round-trip (incl. family-reorder regression) ------------------

def test_emitter_roundtrip_with_interleaved_families_and_subrules():
    # Families interleave (X, Y, X) so emission reorders vs input — the bug that
    # broke the round-trip target before it was grouped consistently.
    data = {"patterns": [
        {"name": "a1", "family": "X", "source_line": "s",
         "matches": {"source_code_prefix": "A", "desc_contains": "foo"},
         "pin_pg": "General Pest", "pin_jrp": "R"},
        {"name": "b1", "family": "Y", "source_line": "s",
         "description": "a longer description that should fold across lines nicely here",
         "matches": {"desc_contains": "bed bug"},
         "sub_rules": [{"if_desc_contains": "contract", "pin_jrp": "R"},
                       {"if_desc_contains": "special", "pin_jrp": "J"}]},
        {"name": "a2", "family": "X", "source_line": "s",
         "matches": {"desc_contains_all": ["one", "two"]}, "pin_jrp": "J"},
    ]}
    rep = cr.ValidationReport()
    files = cr.emit_yaml(data, rep, {}, "Test.docx")  # asserts round-trip internally
    loaded = yaml.safe_load(files["code_patterns.yaml"])
    assert len(loaded["patterns"]) == 3
    # family grouping put both X rules together
    names = [r["name"] for r in loaded["patterns"]]
    assert names == ["a1", "a2", "b1"]


def test_emitter_quotes_bool_coercible_keyword():
    data = {"patterns": [{"name": "r", "family": "X", "source_line": "s",
                          "matches": {"desc_contains_any": ["no", "off"]}}]}
    files = cr.emit_yaml(data, cr.ValidationReport(), {}, "T.docx")
    loaded = yaml.safe_load(files["code_patterns.yaml"])
    assert loaded["patterns"][0]["matches"]["desc_contains_any"] == ["no", "off"]


# ---- emitted YAML loads + fires through the real matcher -------------------

def test_emitted_yaml_loads_and_fires():
    data = {"patterns": [
        {"name": "onguard_termite", "family": "OnGuard", "source_line": "s",
         "matches": {"desc_contains": "onguard", "exclude_if_desc_contains": ["renewal"]},
         "pin_pg": "Eastern Sub", "pin_jrp": "R", "prefer_rtx_with_keyword": ["bait"]},
    ]}
    files = cr.emit_yaml(data, cr.ValidationReport(), {}, "T.docx")
    parsed = yaml.safe_load(files["code_patterns.yaml"])
    kb = StandaloneKB("acme", universal={}, tenant={"code_patterns": parsed}, aliases=[])

    hits = kb.evaluate("OG1", "onguard basic termite plan")
    assert any(h.name == "onguard_termite" and h.suggested_pg == "Eastern Sub"
               and h.suggested_jrp == "R" for h in hits)
    # exclusion guard works: a renewal must NOT fire this rule
    assert not any(h.name == "onguard_termite"
                   for h in kb.evaluate("OG2", "onguard renewal"))


# ---- apply guard (cwd-independent; must not clobber a hand KB) --------------

def test_apply_refuses_over_existing_kb(tmp_path, monkeypatch):
    kbd = tmp_path / "kb"
    (kbd / "acme").mkdir(parents=True)
    (kbd / "acme" / "code_patterns.yaml").write_text("patterns: []\n")
    monkeypatch.setenv("KB_DIR", str(kbd))
    files = {"code_patterns.yaml": "patterns: []\n"}

    # existing tenant -> refuse
    with pytest.raises(SystemExit):
        cr.write_out(files, "acme", apply=True, force=False, cloud=False)
    # --force overrides
    cr.write_out(files, "acme", apply=True, force=True, cloud=False)
    # brand-new tenant applies without a fight
    cr.write_out(files, "newco", apply=True, force=False, cloud=False)
    assert (kbd / "newco" / "code_patterns.yaml").exists()
