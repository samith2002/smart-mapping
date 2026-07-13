"""Unit tests for the pure autotrigger logic (no I/O, no mocks needed).

Run from the trigger/ dir:  python -m pytest test_autotrigger.py -q
"""
import autotrigger as at


def test_is_target_object_accepts_unmapped_xlsx():
    assert at.is_target_object("unmapped/holders_unmapped.xlsx")
    assert at.is_target_object("unmapped/x.XLSX")          # suffix case-insensitive


def test_is_target_object_rejects_wrong_folder_or_type():
    assert not at.is_target_object("kb/holders/code_patterns.yaml")
    assert not at.is_target_object("input/RTX_TERM_Reference_sheet.xlsx")  # reference data
    assert not at.is_target_object("output/holders.mapped.xlsx")          # output
    assert not at.is_target_object("unmapped/notes.txt")                  # not a spreadsheet
    assert not at.is_target_object("")                                    # empty


def test_standalone_from_name():
    assert at.standalone_from_name("unmapped/holders_unmapped.xlsx") == "holders"
    assert at.standalone_from_name("unmapped/new_hometown.xlsx") == "hometown"
    assert at.standalone_from_name("unmapped/schendel.xlsx") == "schendel"
    assert at.standalone_from_name("unmapped/_unmapped.xlsx") == ""        # nothing usable


def test_resolve_standalone_validates_against_known():
    known = {"holders", "schendel"}
    assert at.resolve_standalone("unmapped/holders_unmapped.xlsx", known) == "holders"
    assert at.resolve_standalone("unmapped/holdrs_unmapped.xlsx", known) is None  # typo → skip
    assert at.resolve_standalone("unmapped/holders_unmapped.xlsx", None) == "holders"  # no list = no check
    assert at.resolve_standalone("unmapped/_unmapped.xlsx", known) is None


def test_run_args():
    assert at.run_args("gs://b/unmapped/h_unmapped.xlsx", "holders", "holders-abc12345") == [
        "batch", "gs://b/unmapped/h_unmapped.xlsx",
        "--standalone", "holders", "--cloud", "--run-id", "holders-abc12345",
    ]


def test_marker_path():
    assert at.marker_path("unmapped/h.xlsx", 123) == "_triggers/unmapped/h.xlsx#123"
