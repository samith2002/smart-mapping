"""Category pinning under the 2026-06 three-category hierarchy.

Guards the two things the hierarchy collapse could have broken:
  1. lawn / hygiene rows (their old categories folded into Pest) must still pin
     at HIGH confidence — if they fell through to the 0.30 no-cue default,
     escalation would spike for lawn-heavy tenants.
  2. bird / bat / wildlife moved Pest -> Home & Bldg Services and must follow.
"""
from smart_mapping.category import CATEGORIES, pin_category
from smart_mapping.normalize import normalize


def _pin(desc, code="X"):
    return pin_category(normalize(standalone="t", source_code=code,
                                  source_description=desc, source_class=None))


def test_exactly_three_categories():
    assert CATEGORIES == ("Pest", "Termite", "Home & Bldg Services")


def test_lawn_and_hygiene_pin_pest_at_high_confidence():
    # The regression the adviser flagged: these must NOT crater to 0.30.
    for desc in ["Lawn Care Liquid Fertilizer", "Turf Weed Control",
                 "Grub Control", "Tree and Shrub Care",
                 "Drain Cleaning Service", "Air Hygiene Service",
                 "Disinfectant Service"]:
        cp = _pin(desc)
        assert cp.category == "Pest", desc
        assert cp.confidence >= 0.8, f"{desc} pinned low ({cp.confidence})"


def test_bird_bat_wildlife_moved_to_home_and_bldg():
    for desc in ["Special Service Bird Control", "Bat Exclusion",
                 "Wildlife Trapping and Removal"]:
        assert _pin(desc).category == "Home & Bldg Services", desc


def test_termite_wins_over_pest_terms():
    assert _pin("Liquid Termite Renewal").category == "Termite"
    assert _pin("Sentricon Bait Station Service").category == "Termite"


def test_financial_rows_pin_pest_not_the_dead_other_category():
    for desc in ["NSF Check Fee", "Account Adjustment", "Customer Refund"]:
        cp = _pin(desc)
        assert cp.category == "Pest", desc          # 'Other' no longer exists
        assert "Other" not in cp.category


def test_no_pick_ever_returns_a_dead_category():
    dead = {"Lawn", "Hygiene & Odor", "Other"}
    for desc in ["random text", "Lawn Service", "Odor Control", "Refund",
                 "Bird Netting", "Termite Bond", "General Pest"]:
        assert _pin(desc).category not in dead, desc


def test_short_cues_do_not_match_inside_other_words():
    # Regression: cues matched by bare substring, so "bat" hit "aBATement" /
    # "BATtery" and "rat" hit "Rate" — and once bat/bird moved to H&B, mosquito
    # abatement wrongly routed to Home & Bldg with a +0.20 boost.
    assert _pin("Mosquito Abatement Monthly").category == "Pest"
    assert _pin("Rodent Abatement Service").category == "Pest"
    assert _pin("Bioremediation Pump Battery Check").category != "Home & Bldg Services"
    assert _pin("Flat Rate Service Charge").category == "Pest"


def test_short_cues_still_match_as_whole_words():
    assert _pin("Bat Exclusion Service").category == "Home & Bldg Services"
    assert _pin("Rat Control Program").category == "Pest"
    assert _pin("Commercial BB Treatment").category == "Pest"


def test_prefix_cues_still_match_word_starts():
    # Leading-\b must NOT break the intentional prefix cues.
    for desc in ["Lawn Fertilizer Application", "Disinfectant Fogging",
                 "Deodorizing Service", "Baiting Program", "Trapping Service"]:
        assert _pin(desc).category == "Pest", desc
