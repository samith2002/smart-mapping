"""Every KB pin must reference something that still exists in the live catalog.

A pin_pg / boost_pg_priority naming a product group the catalog no longer has is
a silent no-op (exact string match in retrieve.py), and a pin_rtx_code for a
removed code sends the LLM to a dead answer. The 2026-06 hierarchy reorg retired
4 product-group names; this locks the KBs to whatever catalog is currently in
`input/` so the next reorg can't leave a dead pin unnoticed.

Scope: pins reference the CURRENT catalog. This does NOT assert code-in-PG
consistency (a pin whose code sits in a different PG than pinned) — that's a
separate KB-quality check with one known-tolerated case.
"""
import glob
import os

import yaml

from smart_mapping.data import load_rtx

_KB_DIR = os.path.join(os.path.dirname(__file__), "..", "kb")


def _catalog_sets():
    cat = load_rtx()
    codes = {str(c).strip() for c in cat["rtx_code"]}
    pgs = {str(p).strip() for p in cat["product_group"].dropna()}
    return codes, pgs


def _iter_rules():
    for path in glob.glob(os.path.join(_KB_DIR, "*", "*.yaml")):
        tenant = os.path.basename(os.path.dirname(path))
        doc = yaml.safe_load(open(path)) or {}
        for bucket in ("patterns", "defaults"):
            for rule in (doc.get(bucket) or []):
                yield tenant, rule.get("name", "?"), rule


def test_every_pin_pg_exists_in_the_catalog():
    _, pgs = _catalog_sets()
    dead = []
    for tenant, name, rule in _iter_rules():
        vals = []
        if rule.get("pin_pg"):
            vals.append(str(rule["pin_pg"]).strip())
        vals += [str(x).strip() for x in (rule.get("boost_pg_priority") or [])]
        for v in vals:
            if v not in pgs:
                dead.append(f"{tenant}/{name}: '{v}'")
    assert not dead, "product groups not in the live catalog:\n  " + "\n  ".join(dead)


def test_every_pin_rtx_code_exists_in_the_catalog():
    codes, _ = _catalog_sets()
    dead = []
    for tenant, name, rule in _iter_rules():
        c = rule.get("pin_rtx_code")
        if c and str(c).strip() not in codes:
            dead.append(f"{tenant}/{name}: '{c}'")
    assert not dead, "pinned codes not in the live catalog:\n  " + "\n  ".join(dead)
