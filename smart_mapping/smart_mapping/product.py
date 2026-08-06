"""Phase-3 SERVICE_TYPE (S/P) product signal — Amy's authoritative-ish flag.

We treat SERVICE_TYPE as a STRONG PRIOR with a disagreement flag, never a silent
override (the flag is ~93% clean, not 100% — e.g. "CC FEE" was mislabeled P):

  P -> steer to a Product (merchandise) code. If the description clearly reads
       non-product (fee/renewal/account/...), or no product code is reachable,
       FLAG for review rather than force it.
  S -> suppress merchandise UNLESS the description is overwhelmingly product-like
       (the "soft" variant); flag S-vs-product-description disagreements.

Key invariant (per design review): keep CODE and CLASS coupled. We switch the
chosen *code* to a product code and let J/R/P derive from that code's rtx_class —
we never stamp class=P on top of a service code. If we can't reach a product
code, we FLAG (switch-or-flag), mirroring the initial-rule guardrail.

OPTIONAL signal: a no-op when a row carries no SERVICE_TYPE, so the standalones
without the column stay byte-identical.
"""

from __future__ import annotations

import re

# A flag=P row whose description matches this is probably NOT merchandise — a
# labeling disagreement. Route to review; NEVER silently flip P->S (that would
# just rebuild the keyword-inference bug on the other side). Kept deliberately
# narrow: unambiguous non-product accounting/service terms only.
_NON_PRODUCT_DESC = re.compile(
    r"\b(fee|renewal|account|charge|chargeback|deposit|labou?r|inspection|"
    r"estimate|service call|finance|interest|adjustment|late|nsf|surcharge|"
    r"refund|credit|discount|write.?off)\b", re.I)

# A flag=S row whose description matches this is overwhelmingly product-like —
# the "soft" allow-through (keep merchandise but still flag the disagreement).
_PRODUCT_DESC = re.compile(
    r"\b(merchandise|retail|resale|for sale|sold|sale of|unit|units|purchase|"
    r"each|case of|carton|bag|bottle|jug|trap|tray|glue\w*|pheromone|sticky|"
    r"station|monitor|tunnel|encasement|bait|block|cartridge|lure|filter|"
    r"hepa|module)\b", re.I)


def norm_service_type(v) -> str | None:
    """Coerce a raw SERVICE_TYPE cell to 'S'/'P', or None if absent/other.

    None means "no signal" -> the whole product path is a no-op for that row.
    Blanks and unexpected tokens are treated as None (never silently as 'S'),
    echoing the rate-column parsing-hygiene lesson.
    """
    s = str(v or "").strip().upper()
    return s if s in ("S", "P") else None


def is_product_class(rtx_class) -> bool:
    """A true product-sale code has rtx_class ending in 'P' (e.g. 395P, 103P).

    This deliberately EXCLUDES discount codes (class *D, e.g. PESTDISCOUNTP) and
    the 'Stored Product Pest' fumigation *services* (class *J/*R) — both of which
    merely contain the word 'product' and must not be treated as merchandise.
    """
    return str(rtx_class or "").strip().upper().endswith("P")


def desc_non_product(desc: str) -> bool:
    return bool(_NON_PRODUCT_DESC.search(desc or ""))


def desc_product_like(desc: str) -> bool:
    return bool(_PRODUCT_DESC.search(desc or ""))
