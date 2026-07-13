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


# ---------------------------------------------------------------------------
# Rule-doc -> KB compiler trigger
# ---------------------------------------------------------------------------

def test_is_rules_doc_accepts_rule_docs():
    assert at.is_rules_doc("rules/schendel_rules.docx")
    assert at.is_rules_doc("rules/schendel_rules.MD")        # suffix case-insensitive
    assert at.is_rules_doc("rules/hometown_rules.txt")


def test_is_rules_doc_rejects_everything_else():
    assert not at.is_rules_doc("unmapped/holders_unmapped.xlsx")  # the other trigger's job
    assert not at.is_rules_doc("kb/schendel/code_patterns.yaml")  # a LIVE KB file
    assert not at.is_rules_doc("kb_staging/schendel/REPORT.md")   # our own output — no loops
    assert not at.is_rules_doc("rules/schendel_rules.xlsx")       # not a doc
    assert not at.is_rules_doc("")


def test_tenant_from_doc_follows_the_convention():
    assert at.tenant_from_doc("rules/schendel_rules.docx") == "schendel"
    assert at.tenant_from_doc("rules/Hometown_Rules.docx") == "hometown"   # case-folded
    assert at.tenant_from_doc("rules/new_tenant-rule.md") == "new_tenant"  # singular + hyphen


def test_tenant_from_doc_refuses_ambiguous_names():
    # The analyst docs we were handed are named like this. There is no safety net
    # here (a brand-new tenant has no kb/ folder to check against), so an
    # ambiguous name must SKIP rather than compile into the wrong tenant.
    assert at.tenant_from_doc("rules/Rules_S_OConnor.docx") == ""
    assert at.tenant_from_doc("rules/notes.docx") == ""
    assert at.tenant_from_doc("rules/_rules.docx") == ""


def test_resolve_tenant_allows_unknown_tenants_but_blocks_traversal():
    # Unknown tenant is the POINT — the compiler exists to build a KB for a
    # standalone that has none yet, so there is no known-list check.
    assert at.resolve_tenant("rules/brandnew_rules.docx") == "brandnew"
    assert at.resolve_tenant("rules/notes.docx") is None
    # slug guard: the tenant is interpolated into a GCS object prefix
    assert at.resolve_tenant("rules/..%2f..%2fetc_rules.docx") is None or \
           at.TENANT_RE.fullmatch(at.resolve_tenant("rules/..%2f..%2fetc_rules.docx") or "x")


def test_compile_args_never_applies_to_the_live_kb():
    args = at.compile_args("gs://b/rules/schendel_rules.docx", "schendel")
    assert args == ["compile", "gs://b/rules/schendel_rules.docx", "schendel", "--cloud"]
    # The load-bearing safety property: an uploaded doc can never overwrite a
    # hand-authored live KB (which would delete its code pins).
    assert "--apply" not in args
    assert "--force" not in args
    # Must start with the CLI subcommand: the image entrypoint is `python cli.py`.
    assert args[0] == "compile"
