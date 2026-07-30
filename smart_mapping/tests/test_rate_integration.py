"""Phase-3 rate integration: J/R/P prior + conservative post-rerank guardrails."""
import types

from smart_mapping.jrp import classify_jrp
from smart_mapping.normalize import normalize
from smart_mapping.pipeline import _apply_rate_guardrails
from smart_mapping.rate import parse_rate
from smart_mapping.retrieve import get_retriever


def _n(desc, rate):
    return normalize(standalone="suburban", source_code="X", source_description=desc, rate=rate)


# ---- J/R/P prior ----------------------------------------------------------
def test_jrp_strong_rate_vs_code_conflict_flags():
    # history says Contract (R) but the chosen code is J-class -> flag for review
    r = classify_jrp(_n("Pest Control", parse_rate(description="Pest Control", contract=0.99, count=100)), "395J")
    assert r.jrp == "J" and r.conflict


def test_jrp_force_initial_is_J_no_conflict():
    r = classify_jrp(_n("Initial Service", parse_rate(description="Initial Service", job=1.0, count=50)), "395J")
    assert r.jrp == "J" and not r.conflict


def test_jrp_no_rate_unchanged():
    r = classify_jrp(normalize(standalone="greg", source_code="X", source_description="Maintenance"), "395R")
    assert r.jrp == "R" and not r.conflict


# ---- guardrails -----------------------------------------------------------
_C = lambda code, desc: types.SimpleNamespace(rtx_code=code, rtx_description=desc)


def test_guardrail_switches_to_retrieved_initial():
    n = _n("Initial Service", parse_rate(description="Initial Service", job=1.0, count=50))
    code, note, esc = _apply_rate_guardrails(
        "PEST-1-5-1", n, [_C("PEST-1-1-1", "PEST INITIAL SERVICE")], get_retriever())
    assert code == "PEST-1-1-1" and note and not esc


def test_guardrail_keeps_correct_initial_pick():
    # already an Initial code -> untouched (don't swap a correct mapping)
    n = _n("Initial Service", parse_rate(description="Initial Service", job=1.0, count=50))
    code, note, esc = _apply_rate_guardrails("PEST-1-1-1", n, [], get_retriever())
    assert code == "PEST-1-1-1" and note is None


def test_guardrail_flags_when_no_initial_available():
    # no blind fallback: keep the pick, escalate for review
    n = _n("Initial Service", parse_rate(description="Initial Service", job=1.0, count=50))
    code, note, esc = _apply_rate_guardrails("PEST-1-5-1", n, [], get_retriever())
    assert code == "PEST-1-5-1" and esc


def test_guardrail_flags_termite_to_pest():
    n = _n("Termite Renewal", parse_rate(description="Termite Renewal", job=1.0, count=50))
    code, note, esc = _apply_rate_guardrails("PEST-1-5-1", n, [], get_retriever())
    assert esc and "termite" in note.lower()


def test_no_rate_guardrail_is_noop():
    n = normalize(standalone="greg", source_code="X", source_description="Anything")
    assert _apply_rate_guardrails("PEST-1-5-1", n, [], get_retriever()) == ("PEST-1-5-1", None, False)
