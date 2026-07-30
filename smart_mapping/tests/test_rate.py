"""Unit tests for the Phase-3 rate signal (rate.py)."""
from smart_mapping.rate import parse_rate, STRONG


def test_contract_dominant_maps_to_R():
    r = parse_rate(description="Pest Control", job=0.003, initial=0, contract=0.997, count=300)
    assert r.has_data
    assert r.dominant == "Contract"
    assert r.lob_suffix == "R"
    assert r.strength > 0.99
    assert r.is_strong


def test_job_dominant_maps_to_J():
    r = parse_rate(description="Power Spray", job=1.0, initial=0, contract=0, count=10)
    assert r.dominant == "Job"
    assert r.lob_suffix == "J"
    assert r.is_strong


def test_initial_dominant_is_still_J():
    # Initial is a kind of Job (one-time) -> J class, not a 4th bucket.
    r = parse_rate(description="Initial Mosquito & Tick", job=0, initial=1.0, contract=0, count=85)
    assert r.dominant == "Initial"
    assert r.lob_suffix == "J"


def test_no_data_ignores_rates():
    r = parse_rate(description="Seasonal Pest Control", job=0, initial=0, contract=0, count=0)
    assert not r.has_data
    assert r.dominant is None
    assert r.lob_suffix is None
    assert not r.is_strong


def test_weak_split_not_strong():
    r = parse_rate(description="Bed Bugs Initial", job=0.59, initial=0, contract=0.41, count=17)
    assert r.has_data
    assert r.dominant == "Job"
    assert r.strength < STRONG
    assert not r.is_strong


def test_force_initial_from_description():
    # Rate says Job (initials book as job), but the word "initial" forces it.
    r = parse_rate(description="INITIAL PEST CONTROL SERVICE", job=1.0, initial=0, contract=0, count=116)
    assert r.force_initial
    assert r.lob_suffix == "J"  # still J-class


def test_force_initial_negation_no_initial():
    r = parse_rate(description="Termite Warranty w/No Initial", job=0, initial=0, contract=1.0, count=46)
    assert not r.force_initial          # "no initial" must NOT trigger the rule
    assert r.dominant == "Contract"
    assert r.lob_suffix == "R"


def test_force_initial_negation_without():
    assert not parse_rate(description="Service without initial").force_initial


def test_force_initial_applies_without_rate_data():
    # description rule is independent of the 12-month data
    r = parse_rate(description="Initial Service", count=0)
    assert r.force_initial
    assert not r.has_data
