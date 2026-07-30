"""Rate signal — Amy's 12-month Job / Initial / Contract split per service code
(Phase 3). Turns the three proportion columns (+ a record count) into one signal
the pipeline can act on.

Fields:
  * has_data      — 12 months of records exist. If not, the rate columns are
                    IGNORED and the normal pipeline runs.
  * dominant      — 'Job' | 'Initial' | 'Contract' (argmax of the proportions).
  * lob_suffix    — the RTX class suffix to prefer: Contract -> 'R' (recurring),
                    Job or Initial -> 'J'. (Initial is a *kind* of Job — a
                    one-time first service — so it is J-class, not a 4th bucket.)
  * strength      — the winning proportion (0..1); >= STRONG is a hard bias.
  * force_initial — the description literally says "initial" (and NOT "no
                    initial") -> must map to an Initial RTX code, regardless of
                    the rates. Amy's hard rule: initials are mostly booked as
                    Job, so the Initial_Rate alone misses them — the reliable
                    trigger is the word "initial" in the description.

Product (P) is decided by the source service type upstream, not here.

The signal is only built for rows that actually carry the rate columns
(Phase-3 brands). Everywhere else `rate is None` and every rate-aware step is a
no-op, so the other standalones behave exactly as before.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

STRONG = 0.80  # at/above this the rate is a hard bias, below it a soft nudge

_INITIAL = re.compile(r"\binitial\b", re.I)
# negations: "w/No Initial", "without initial", "no initial", "no/initial"
_NEG_INITIAL = re.compile(r"\b(?:no|without)\b[\s/]*initial\b", re.I)


def _to_float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True)
class RateSignal:
    job: float
    initial: float
    contract: float
    count: int
    has_data: bool
    dominant: str | None        # 'Job' | 'Initial' | 'Contract' | None
    lob_suffix: str | None      # 'J' | 'R' | None
    strength: float             # winning proportion, 0..1
    force_initial: bool

    @property
    def is_strong(self) -> bool:
        return self.has_data and self.strength >= STRONG


def parse_rate(*, description: str = "", job=0, initial=0, contract=0, count=0) -> RateSignal:
    """Build a RateSignal from the raw columns. `force_initial` comes from the
    description alone, so it applies even when there is no 12-month data."""
    j, i, c = _to_float(job), _to_float(initial), _to_float(contract)
    n = int(_to_float(count))
    has_data = n > 0 and (j + i + c) > 0

    dominant: str | None = None
    lob: str | None = None
    strength = 0.0
    if has_data:
        trip = {"Job": j, "Initial": i, "Contract": c}
        dominant = max(trip, key=trip.get)
        strength = trip[dominant]
        lob = "R" if dominant == "Contract" else "J"  # Job/Initial are one-time -> J

    desc = description or ""
    force_initial = bool(_INITIAL.search(desc)) and not _NEG_INITIAL.search(desc)

    return RateSignal(job=j, initial=i, contract=c, count=n, has_data=has_data,
                      dominant=dominant, lob_suffix=lob, strength=strength,
                      force_initial=force_initial)
