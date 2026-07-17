"""Exemplar RTX hierarchy is derived from the live catalog, not stored columns.

Prod workbooks freeze their own category/PG/service_line at export time. When
the catalog is re-parented, those go stale and the LLM sees an exemplar whose
taxonomy contradicts the candidate list. _apply_catalog_hierarchy re-derives
them by joining rtx_code -> catalog, case-insensitively.
"""
import pandas as pd

from smart_mapping.data import _apply_catalog_hierarchy


def _catalog():
    return pd.DataFrame({
        "rtx_code": ["TERM-2-2-38", "PEST-1-5-1"],
        "category": ["Termite", "Pest"],
        "product_group": ["Subterranean", "General Pest"],   # new names
        "service_line": ["Sub", "GPC"],
        "rtx_class": ["372R", "395R"],
        "rtx_description": ["SENTRICON PREVENTATIVE", "GENERAL PEST"],
    })


def test_stale_product_group_is_overwritten_from_catalog():
    mappings = pd.DataFrame({
        "source_code": ["A"], "rtx_code": ["TERM-2-2-38"],
        "category": ["Termite"], "product_group": ["Eastern Sub"],   # stale name
        "service_line": ["x"], "rtx_class": ["y"], "rtx_description": ["z"],
    })
    out = _apply_catalog_hierarchy(mappings, _catalog())
    assert out.loc[0, "product_group"] == "Subterranean"
    assert out.loc[0, "rtx_description"] == "SENTRICON PREVENTATIVE"


def test_join_is_case_insensitive_and_canonicalizes_the_code():
    # The exact greg bug: a code stored in the wrong case must still resolve
    # (not render blank) AND be rewritten to the catalog's casing, so downstream
    # case-sensitive comparisons (exemplar consensus) count it.
    mappings = pd.DataFrame({
        "source_code": ["B"], "rtx_code": ["Pest-1-5-1"],
        "category": [""], "product_group": [""],
        "service_line": [""], "rtx_class": [""], "rtx_description": [""],
    })
    out = _apply_catalog_hierarchy(mappings, _catalog())
    assert out.loc[0, "category"] == "Pest"
    assert out.loc[0, "product_group"] == "General Pest"
    assert out.loc[0, "rtx_code"] == "PEST-1-5-1"       # canonicalized


def test_unknown_code_keeps_stored_values():
    mappings = pd.DataFrame({
        "source_code": ["C"], "rtx_code": ["NOT-IN-CATALOG-9"],
        "category": ["keepcat"], "product_group": ["keeppg"],
        "service_line": ["keepsl"], "rtx_class": ["keepcls"], "rtx_description": ["keepd"],
    })
    out = _apply_catalog_hierarchy(mappings, _catalog())
    assert out.loc[0, "product_group"] == "keeppg"        # no data loss
    assert out.loc[0, "category"] == "keepcat"
