"""Phase-3 SERVICE_TYPE (S/P) product prior — helpers + switch-or-flag guardrail.

Uses real catalog codes so _rtx_lookup resolves the chosen code's class:
  PEST-1-5-1 = 395J (a service code)   PEST-1-9-1 = 395P (merchandise)
"""
import types

from smart_mapping.normalize import normalize
from smart_mapping.pipeline import _apply_service_type_guardrails
from smart_mapping.product import (desc_non_product, desc_product_like,
                                   is_product_class, norm_service_type)
from smart_mapping.retrieve import get_retriever


# ---- unit: product.py helpers ---------------------------------------------
def test_norm_service_type():
    assert norm_service_type("P") == "P"
    assert norm_service_type(" s ") == "S"
    assert norm_service_type("") is None      # blank -> no signal (never silently 'S')
    assert norm_service_type("X") is None
    assert norm_service_type(None) is None


def test_is_product_class():
    assert is_product_class("395P") and is_product_class("103p")
    assert not is_product_class("395J") and not is_product_class("395R")
    assert not is_product_class("395D")       # discount, NOT merchandise
    assert not is_product_class("")


def test_desc_cues():
    assert desc_non_product("CC FEE") and desc_non_product("Carpenter Ant Renewal")
    assert not desc_non_product("ALDI Mouse Snap Trap")
    assert desc_product_like("Musca-Stik Fly Trap") and desc_product_like("Bait Station")
    assert not desc_product_like("Quarterly Maintenance Service")


def test_accounting_veto_cues():
    # v13: accounting adjustments mislabeled P must hit the veto -> FLAG, not force
    for d in ("Customer Refund", "Account Credit", "Loyalty Discount", "Write-Off", "Writeoff"):
        assert desc_non_product(d), d


def test_P_refund_flags_not_forced_to_merchandise():
    # the Russell's "Customer Refund" (flag=P) regression -> must FLAG, keep code
    n = _n("Customer Refund", "P")
    code, note, esc = _apply_service_type_guardrails("PEST-1-5-1", n, [], get_retriever(), "Pest")
    assert code == "PEST-1-5-1" and esc and "non-product" in note.lower()


# ---- guardrail ------------------------------------------------------------
_C = lambda code, desc, cls, cat="": types.SimpleNamespace(
    rtx_code=code, rtx_description=desc, rtx_class=cls, category=cat)


def _n(desc, st):
    return normalize(standalone="rk", source_code="X", source_description=desc, service_type=st)


def test_no_service_type_is_noop():
    n = _n("Anything", None)
    assert _apply_service_type_guardrails("PEST-1-5-1", n, [], get_retriever(), "Pest") \
        == ("PEST-1-5-1", None, False)


def test_P_switches_to_retrieved_product():
    # flag=P, pick is a service code, a product candidate exists -> switch to it
    n = _n("ALDI Mouse Snap Trap", "P")
    cands = [_C("PEST-1-9-1", "PEST CONTROL - MERCHANDISE", "395P", "Pest")]
    code, note, esc = _apply_service_type_guardrails("PEST-1-5-1", n, cands, get_retriever(), "Pest")
    assert code == "PEST-1-9-1" and note and not esc
    assert is_product_class(get_retriever().ds.rtx.set_index("rtx_code").loc["PEST-1-9-1", "rtx_class"])


def test_P_falls_back_to_category_bucket():
    # flag=P, no product candidate retrieved -> category merchandise bucket
    n = _n("Utz Bait Stations", "P")
    code, note, esc = _apply_service_type_guardrails("PEST-1-5-1", n, [], get_retriever(), "Pest")
    assert code == "PEST-1-9-1" and note and not esc     # Pest -> PEST-1-9-1


def test_P_but_nonproduct_desc_flags_not_forced():
    # the mislabeled-P case ("CC FEE") -> FLAG, code unchanged (no silent force)
    n = _n("CC FEE", "P")
    code, note, esc = _apply_service_type_guardrails("PEST-1-5-1", n, [], get_retriever(), "Pest")
    assert code == "PEST-1-5-1" and esc and "non-product" in note.lower()


def test_P_already_product_is_noop():
    n = _n("Fly Merchandise", "P")
    code, note, esc = _apply_service_type_guardrails("PEST-1-9-1", n, [], get_retriever(), "Pest")
    assert code == "PEST-1-9-1" and note is None and not esc


def test_S_suppresses_merchandise():
    # flag=S but pick is merchandise & desc not product-like -> switch to service code
    n = _n("General Pest Control Service", "S")
    cands = [_C("PEST-1-5-1", "GENERAL PEST CONTROL - CORRECTIVE", "395J", "Pest")]
    code, note, esc = _apply_service_type_guardrails("PEST-1-9-1", n, cands, get_retriever(), "Pest")
    assert code == "PEST-1-5-1" and note and not esc


def test_S_product_like_desc_kept_but_flagged():
    # flag=S yet desc is overwhelmingly product-like -> soft keep + flag disagreement
    n = _n("Musca-Stik Fly Trap", "S")
    code, note, esc = _apply_service_type_guardrails("PEST-1-9-1", n, [], get_retriever(), "Pest")
    assert code == "PEST-1-9-1" and esc and "review" in note.lower()


# ---- end-to-end: code<->class coupling through map_row --------------------
def test_map_row_flag_P_couples_code_and_class(monkeypatch):
    """A flag=P product row whose LLM picks a service code must end up on a
    product CODE *and* jrp=P (class derived from the switched code, not stamped)."""
    import smart_mapping.pipeline as pl
    from smart_mapping.rerank import RerankResult

    # Stub the LLM: it "wrongly" picks a service code (PEST-1-5-1 = 395J).
    monkeypatch.setattr(pl, "rerank", lambda *a, **k: RerankResult(
        rtx_code="PEST-1-5-1", pattern="default_bucket", rationale="stub",
        model_confidence=0.5, raw_response="{}"))

    m = pl.map_row(standalone="rk", source_code="4826",
                   source_description="ALDI Mouse Snap Trap", service_type="P",
                   use_exemplars=False)
    assert is_product_class(m.rtx_candidates and
                            get_retriever().ds.rtx.set_index("rtx_code").loc[m.rtx_code, "rtx_class"])
    assert m.jrp == "P"          # class followed the switched code, not stamped
    assert m.escalate or "SERVICE_TYPE=P" in " ".join(m.notes)
