"""Offline adversarial tests for the source-free DafnyBench lexical audit."""

import hashlib
import importlib
import json
import os
import sys
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))


@pytest.fixture(scope="module")
def audit():
    assert (SCRIPTS / "audit_dafnybench_sources.py").is_file(), (
        "audit implementation has not been added yet"
    )
    return importlib.import_module("audit_dafnybench_sources")


def digest(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def source_file(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8") if isinstance(text, str) else text
    path.write_bytes(data)
    return data


def panel(tmp_path, truth="method M() {}", hints="method M() {}"):
    root = tmp_path / "source"
    truth_path, hints_path = "truth/main.dfy", "hints/main_no_hints.dfy"
    truth_bytes = source_file(root, truth_path, truth)
    hints_bytes = source_file(root, hints_path, hints)
    manifest = {
        "manifest_version": 2,
        "selection": {"panel_count": 1},
        "tasks": [{
            "task_id": "000",
            "ground_truth_path": truth_path,
            "ground_truth_sha256": digest(truth_bytes),
            "hints_removed_path": hints_path,
            "hints_removed_sha256": digest(hints_bytes),
        }],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, root, manifest


def records(result):
    return {row["path"]: row for row in result["file_records"]}


def test_scanner_ignores_nested_comments_and_literal_contents(audit):
    text = r'''
// include "outside.dfy" assume {:axiom} decreases *
/* outer /* assume include "nested.dfy" */ {:extern} */
method M() {
  var s := "escaped \" assume // include \"not-a-file.dfy\"";
  var v := @"first "" assume /* */ include "" second
{:verify false} decreases *";
  var c := '"';
  assume true;
}
'''
    result = audit.scan_source(text)
    assert result["scan_complete"] is True
    assert result["errors"] == {}
    assert result["counts"]["assume_tokens"] == 1
    assert result["counts"]["include_directives"] == 0
    assert result["counts"]["attribute_blocks"] == 0
    assert result["counts"]["decreases_star"] == 0
    assert result["counts"]["line_comments"] == 1
    assert result["counts"]["block_comments"] == 2
    assert result["counts"]["ordinary_strings"] == 1
    assert result["counts"]["verbatim_strings"] == 1
    assert result["counts"]["character_literals"] == 1


def test_apostrophe_identifiers_and_escaped_characters(audit):
    result = audit.scan_source(r"""
method M(x': int, assume': int, include_more: int) {
  var a := '\'';
  var b := '\\';
  var c := '\u0061';
  var d := '/';
  var foo'assume := x';
  assume true;
}
""")
    assert result["scan_complete"] is True
    assert result["counts"]["assume_tokens"] == 1
    assert result["counts"]["character_literals"] == 4
    assert result["counts"]["include_tokens"] == 0


def test_keyword_boundaries_include_unicode_and_apostrophes(audit):
    result = audit.scan_source("assumed _assume assume' αassume assumeα ?assume assume true;")
    assert result["counts"]["assume_tokens"] == 1


def test_backtick_frame_expressions_do_not_make_the_lexical_audit_incomplete(audit):
    result = audit.scan_source("method M() reads this`field modifies object`other {}")
    assert result["scan_complete"] is True
    assert result["include_inventory_complete"] is True
    assert result["errors"] == {}


@pytest.mark.parametrize(
    "text, complete",
    [
        ("method M() ]", True),
        ("method M() {", True),
        ("([)]", True),
        ("method M() {}\x00", True),
        ('method {:include "not-a-directive.dfy"} M() {}', True),
        ('"unterminated include \\"not-active.dfy', False),
        ("/* unterminated include", False),
        ("'ab' include", False),
        ('"invalid\\q" include', False),
    ],
)
def test_include_inventory_is_independent_of_delimiter_diagnostics(audit, text, complete):
    result = audit.scan_source(text)
    assert result["include_inventory_complete"] is complete
    if "{:include" in text:
        assert result["counts"]["include_tokens"] == 1
        assert result["counts"]["include_directives"] == 0


def test_token_limit_makes_include_inventory_incomplete(audit):
    result = audit.scan_source(
        'method M() {} include "later.dfy"',
        limits=audit.AuditLimits(max_tokens_per_file=3),
    )
    assert result["include_inventory_complete"] is False
    assert result["counts"]["include_tokens"] == 0


@pytest.mark.parametrize("prefix", ["123", "0xABC", "0XABC"])
def test_numeric_prefixes_do_not_silently_mask_include_keywords(audit, prefix):
    result = audit.scan_source(prefix + 'include "dep.dfy"')
    assert result["counts"]["include_tokens"] == 1


@pytest.mark.parametrize("separator", ["\x85", "\u2028", "\u2029"])
def test_ambiguous_unicode_line_comments_do_not_claim_a_complete_inventory(audit, separator):
    result = audit.scan_source('// comment' + separator + 'include "dep.dfy"')
    assert result["include_inventory_complete"] is False
    assert result["errors"]["unsupported_line_separator"] == 1


def test_verify_true_is_a_literal_attribute_value(audit):
    result = audit.scan_source("method {:verify true} M() {}")
    assert result["counts"]["verify_true_attributes"] == 1
    assert result["counts"]["verify_nonliteral_attributes"] == 0


def test_active_attributes_and_decreases_are_comment_aware(audit):
    result = audit.scan_source('''
method {: verify /* comment */ false} {:axiom} {: options "private options"}
       {:extern @"private name"} M() decreases /* comment */ * {}
method {:verify (((false)))} N() decreases * {}
method {:verify "false"} P() {}
method {:verify x == false} Q() {}
''')
    assert result["scan_complete"] is True
    counts = result["counts"]
    assert counts["attribute_blocks"] == 7
    assert counts["verify_attributes"] == 4
    assert counts["verify_false_attributes"] == 2
    assert counts["verify_nonliteral_attributes"] == 2
    assert counts["axiom_attributes"] == 1
    assert counts["options_attributes"] == 1
    assert counts["extern_attributes"] == 1
    assert counts["decreases_star"] == 2
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "text, error",
    [
        ("/* never closed", "unterminated_block_comment"),
        ('"never closed', "unterminated_string"),
        ('@"never closed', "unterminated_verbatim_string"),
        ("'x", "unterminated_character_literal"),
        ("'ab'", "invalid_character_literal"),
        ("''", "invalid_character_literal"),
        ('"bad\\q"', "invalid_escape"),
        ('"bad\\u00zz"', "invalid_unicode_escape"),
        ('"bad\\uD800"', "invalid_unicode_escape"),
        ('"bad\nnewline"', "newline_in_string"),
        ("'\n'", "newline_in_character_literal"),
        ("method M() {", "unclosed_delimiter"),
        ("method M() ]", "unmatched_closing_delimiter"),
        ("([)]", "mismatched_delimiter"),
        ("method {:axiom M() {}", "unterminated_attribute"),
        ("method {: 42} M() {}", "malformed_attribute"),
        ("include not_a_string", "malformed_include"),
        ("method M() { include \"a.dfy\" }", "include_not_top_level"),
        ("method M() {}\x00", "unsupported_character"),
    ],
)
def test_malformed_lexical_inputs_are_explicit(audit, text, error):
    result = audit.scan_source(text)
    assert result["scan_complete"] is False
    assert result["errors"].get(error, 0) >= 1


@pytest.mark.parametrize(
    "text, comment_only, empty",
    [
        ("// comment\n/* outer /* nested */ */", True, False),
        (" \t\n\r", False, True),
        ("\ufeff \n", False, True),
        ('"only a literal"', False, False),
        ("/* incomplete", None, None),
    ],
)
def test_comment_only_and_empty_files_are_distinct(audit, text, comment_only, empty):
    result = audit.scan_source(text)
    assert result["comment_only"] is comment_only
    assert result["empty_or_whitespace_only"] is empty


def test_recursive_includes_are_relative_and_hash_bound(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "sub/helper.dfy"\nmethod M() {}')
    helper = source_file(root, "truth/sub/helper.dfy", 'include "../shared.dfy"\nlemma H() {}')
    shared = source_file(root, "truth/shared.dfy", "lemma S() {}")
    result = audit.audit_manifest(manifest, root)
    rows = records(result)
    edge = rows["truth/main.dfy"]["includes"][0]
    assert edge["path"] == "truth/sub/helper.dfy"
    assert edge["sha256"] == digest(helper)
    assert edge["status"] == "RESOLVED"
    nested = rows["truth/sub/helper.dfy"]["includes"][0]
    assert nested["path"] == "truth/shared.dfy"
    assert nested["sha256"] == digest(shared)
    assert result["aggregate"]["dependency_files"] == 2
    assert result["aggregate"]["files_hashed"] == 4
    assert result["audit_complete"] is True
    assert rows["truth/main.dfy"]["hash_binding"] == "manifest_match"
    assert rows["truth/shared.dfy"]["hash_binding"] == "observed_dependency"
    for row in rows.values():
        assert row["dependency_closure_complete"] is True
        assert len(row["dependency_closure_sha256"]) == 64


def test_only_active_top_level_includes_are_followed(audit, tmp_path):
    text = '''
// include "missing1.dfy"
/* include "missing2.dfy" */
include /* ok */ {:verify false} @"dep.dfy"
method M() { var s := "include \\"missing3.dfy\\""; }
'''
    manifest, root, _ = panel(tmp_path, text)
    source_file(root, "truth/dep.dfy", "lemma D() {}")
    result = audit.audit_manifest(manifest, root)
    row = records(result)["truth/main.dfy"]
    assert row["counts"]["include_directives"] == 1
    assert row["counts"]["verify_false_attributes"] == 1
    assert len(row["includes"]) == 1
    assert row["includes"][0]["status"] == "RESOLVED"


def test_duplicate_include_aliases_preserve_counts_without_rereading(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, '''
include "dep.dfy"
include "./dep.dfy"
include "sub/../dep.dfy"
''')
    source_file(root, "truth/dep.dfy", "lemma D() {}")
    (root / "truth/sub").mkdir()
    result = audit.audit_manifest(manifest, root)
    row = records(result)["truth/main.dfy"]
    assert row["counts"]["include_directives"] == 3
    assert [edge["duplicate"] for edge in row["includes"]] == [False, True, True]
    assert result["aggregate"]["files_hashed"] == 3
    assert result["aggregate"]["duplicate_include_directives"] == 2
    assert result["aggregate"]["include_status_counts"]["RESOLVED"] == 3


@pytest.mark.parametrize(
    "target, status, error",
    [
        ("../../outside.dfy", "EXTERNAL", "include_escapes_source_root"),
        ("/outside.dfy", "EXTERNAL", "absolute_include_path"),
        ("C:/outside.dfy", "EXTERNAL", "absolute_include_path"),
        ("https://example.invalid/a.dfy", "EXTERNAL", "external_include_scheme"),
        (r"..\..\outside.dfy", "UNRESOLVED", "unsupported_path_separator"),
        ("missing.dfy", "UNRESOLVED", "missing_source"),
        ("", "UNRESOLVED", "empty_include_path"),
        ("../.env", "UNRESOLVED", "unsupported_source_extension"),
        ("nul\x00.dfy", "UNRESOLVED", "unsafe_include_path"),
    ],
)
def test_unsafe_or_unavailable_includes_are_source_free(audit, tmp_path, target, status, error):
    # Verbatim strings keep this synthetic target independent of escape decoding.
    literal = '@"' + target.replace('"', '""') + '"'
    manifest, root, _ = panel(tmp_path, "include " + literal)
    outside = source_file(tmp_path, "outside.dfy", "NEVER_READ_OUTSIDE_CANARY")
    result = audit.audit_manifest(manifest, root)
    edge = records(result)["truth/main.dfy"]["includes"][0]
    assert edge["status"] == status
    assert edge["errors"].get(error, 0) == 1
    assert result["audit_complete"] is False
    encoded = json.dumps(result)
    assert "NEVER_READ_OUTSIDE_CANARY" not in encoded
    assert digest(outside) not in encoded
    assert str(tmp_path) not in encoded
    if status == "EXTERNAL":
        assert edge["path"] is None


def test_outside_file_and_credential_named_file_are_never_opened(audit, tmp_path, monkeypatch):
    manifest, root, _ = panel(
        tmp_path, 'include "../../outside.dfy"\ninclude "../.env"'
    )
    outside = tmp_path / "outside.dfy"
    outside.write_text("outside canary", encoding="utf-8")
    source_file(root, ".env", "synthetic credential canary")
    opened = []
    original_open = os.open

    def guarded_open(path, *args, **kwargs):
        value = os.fspath(path)
        assert value not in {str(outside), ".env", "outside.dfy"}
        opened.append((value, kwargs.get("dir_fd")))
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(audit.os, "open", guarded_open)
    result = audit.audit_manifest(manifest, root)
    assert result["aggregate"]["files_hashed"] == 2
    assert all(dir_fd is not None for path, dir_fd in opened if not os.path.isabs(path))


@pytest.mark.parametrize("directory_link", [False, True])
def test_symlinks_are_not_followed_even_when_the_target_exists(audit, tmp_path, directory_link):
    target = "link/outside.dfy" if directory_link else "link.dfy"
    manifest, root, _ = panel(tmp_path, f'include "{target}"')
    outside_dir = tmp_path / "outside"
    outside_data = source_file(outside_dir, "outside.dfy", "EXTERNAL_SYMLINK_CANARY")
    if directory_link:
        (root / "truth/link").symlink_to(outside_dir, target_is_directory=True)
    else:
        (root / "truth/link.dfy").symlink_to(outside_dir / "outside.dfy")
    result = audit.audit_manifest(manifest, root)
    edge = records(result)["truth/main.dfy"]["includes"][0]
    assert edge["status"] == "UNRESOLVED"
    assert edge["errors"]["symlink_not_followed"] == 1
    assert digest(outside_data) not in json.dumps(result)
    assert result["aggregate"]["files_hashed"] == 2


def test_parent_normalization_cannot_hide_a_symlink_component(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "link/../dep.dfy"')
    outside = tmp_path / "outside"
    (outside / "child").mkdir(parents=True)
    source_file(outside, "dep.dfy", "EXTERNAL_NORMALIZATION_CANARY")
    source_file(root, "truth/dep.dfy", "lemma Decoy() {}")
    (root / "truth/link").symlink_to(outside / "child", target_is_directory=True)
    result = audit.audit_manifest(manifest, root)
    edge = records(result)["truth/main.dfy"]["includes"][0]
    assert edge["status"] == "UNRESOLVED"
    assert edge["errors"]["symlink_not_followed"] == 1
    assert edge["sha256"] is None
    assert result["dependency_resolution_complete"] is False
    assert "EXTERNAL_NORMALIZATION_CANARY" not in json.dumps(result)


def test_non_regular_sources_are_reported_without_reading(audit, tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO fixture requires POSIX")
    manifest, root, _ = panel(tmp_path, 'include "pipe.dfy"')
    os.mkfifo(root / "truth/pipe.dfy")
    result = audit.audit_manifest(manifest, root)
    edge = records(result)["truth/main.dfy"]["includes"][0]
    assert edge["status"] == "UNRESOLVED"
    assert edge["errors"]["non_regular_source"] == 1


def test_cycles_mark_all_cycle_edges_and_incomplete_ancestors(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "a.dfy"')
    source_file(root, "truth/a.dfy", 'include "b.dfy"')
    source_file(root, "truth/b.dfy", 'include "a.dfy"')
    result = audit.audit_manifest(manifest, root)
    rows = records(result)
    assert rows["truth/main.dfy"]["includes"][0]["status"] == "RESOLVED"
    assert rows["truth/a.dfy"]["includes"][0]["status"] == "CYCLIC"
    assert rows["truth/b.dfy"]["includes"][0]["status"] == "CYCLIC"
    for path in ("truth/main.dfy", "truth/a.dfy", "truth/b.dfy"):
        assert rows[path]["dependency_closure_complete"] is False
        assert rows[path]["dependency_closure_sha256"] is None
    assert rows["hints/main_no_hints.dfy"]["dependency_closure_complete"] is True
    assert result["aggregate"]["include_status_counts"]["CYCLIC"] == 2


def test_self_include_is_cyclic(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "main.dfy"')
    result = audit.audit_manifest(manifest, root)
    assert records(result)["truth/main.dfy"]["includes"][0]["status"] == "CYCLIC"
    assert result["aggregate"]["files_hashed"] == 2


def test_root_digest_mismatch_does_not_scan_unbound_source(audit, tmp_path):
    manifest, root, _ = panel(tmp_path)
    source_file(root, "truth/main.dfy", "assume true; // UNBOUND_CANARY")
    result = audit.audit_manifest(manifest, root)
    row = records(result)["truth/main.dfy"]
    assert row["errors"]["manifest_digest_mismatch"] == 1
    assert row["counts"] is None
    assert row["hash_binding"] is None
    assert row["sha256"] == digest("assume true; // UNBOUND_CANARY")
    assert result["aggregate"]["counts"]["assume_tokens"] == 0
    assert "UNBOUND_CANARY" not in json.dumps(result)


def test_invalid_utf8_is_an_audit_error(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, b"\xff\xfe private bytes")
    result = audit.audit_manifest(manifest, root)
    row = records(result)["truth/main.dfy"]
    assert row["errors"]["invalid_utf8"] == 1
    assert row["counts"] is None
    assert "private bytes" not in json.dumps(result)


def test_ordinary_string_unicode_escape_can_resolve_an_include(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, r'include "dep\u002edfy"')
    source_file(root, "truth/dep.dfy", "lemma D() {}")
    result = audit.audit_manifest(manifest, root)
    assert records(result)["truth/main.dfy"]["includes"][0]["path"] == "truth/dep.dfy"
    assert result["audit_complete"] is True


def test_findings_are_diagnostic_and_do_not_remove_tasks(audit, tmp_path):
    manifest, root, _ = panel(
        tmp_path,
        "method {:verify false} {:axiom} M() decreases * { assume true; }",
        "// comment-only variant\n",
    )
    result = audit.audit_manifest(manifest, root)
    assert result["audit_complete"] is True
    assert result["aggregate"]["tasks"] == 1
    assert result["aggregate"]["manifest_files"] == 2
    assert len(result["pair_records"]) == 1
    assert result["aggregate"]["comment_only_files"] == 1
    comparison = result["pair_records"][0]["decreases_star"]
    assert comparison == {
        "ground_truth": 1,
        "hints_removed": 0,
        "hints_removed_minus_ground_truth": -1,
        "comparison_complete": True,
    }
    assert result["aggregate"]["pairs_with_decreases_star_differences"] == 1
    assert "eligible" not in result
    assert result["execution"] == {
        "network_calls": 0,
        "model_api_calls": 0,
        "verifier_calls": 0,
    }


def test_incomplete_scans_do_not_claim_a_complete_pair_comparison(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, "decreases * /* incomplete")
    result = audit.audit_manifest(manifest, root)
    comparison = result["pair_records"][0]["decreases_star"]
    assert comparison["comparison_complete"] is False
    assert comparison["hints_removed_minus_ground_truth"] is None


def test_syntax_findings_do_not_imply_an_incomplete_dependency_inventory(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, "method M() ]")
    result = audit.audit_manifest(manifest, root)
    assert result["audit_complete"] is False
    assert result["include_inventory_complete"] is True
    assert result["dependency_resolution_complete"] is True
    assert result["aggregate"]["files_with_complete_include_inventory"] == 2
    assert result["aggregate"]["tasks"] == 1
    assert len(result["file_records"]) == 2


def test_absent_findings_in_an_incomplete_scan_are_unknown(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, "/* unterminated")
    row = records(audit.audit_manifest(manifest, root))["truth/main.dfy"]
    assert row["diagnostic_flags"]["assume_tokens_present"] is None
    assert row["diagnostic_flags"]["verify_false_attributes_present"] is None


def test_dependency_changes_change_the_root_closure_digest(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "dep.dfy"')
    source_file(root, "truth/dep.dfy", "lemma D() {}")
    first = audit.audit_manifest(manifest, root)
    source_file(root, "truth/dep.dfy", "lemma D() { assert true; }")
    second = audit.audit_manifest(manifest, root)
    left, right = records(first)["truth/main.dfy"], records(second)["truth/main.dfy"]
    assert left["sha256"] == right["sha256"]
    assert left["dependency_closure_sha256"] != right["dependency_closure_sha256"]


def test_repeat_audits_are_deterministic_and_source_free(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, '''
// PRIVATE_COMMENT_CANARY
method {:options "PRIVATE_OPTIONS_CANARY"} M() {
  var s := @"PRIVATE_LITERAL_CANARY";
}
''')
    first = audit.audit_manifest(manifest, root)
    second = audit.audit_manifest(manifest, root)
    assert first == second
    encoded = json.dumps(first)
    assert "PRIVATE_" not in encoded
    assert str(root) not in encoded
    assert first["manifest_sha256"] == digest(manifest.read_bytes())


@pytest.mark.parametrize(
    "change, error",
    [
        ("duplicate_id", "duplicate_task_id"),
        ("duplicate_path", "duplicate_manifest_source_path"),
        ("wrong_count", "manifest_panel_count_mismatch"),
        ("bad_digest", "invalid_manifest_digest"),
        ("unsafe_path", "unsafe_manifest_source_path"),
        ("old_version", "unsupported_manifest_version"),
        ("empty_tasks", "invalid_manifest_tasks"),
    ],
)
def test_malformed_manifests_fail_explicitly_before_source_reads(audit, tmp_path, change, error):
    manifest_path, root, manifest = panel(tmp_path)
    task = manifest["tasks"][0]
    if change == "duplicate_id":
        manifest["tasks"].append(dict(task))
        manifest["selection"]["panel_count"] = 2
    elif change == "duplicate_path":
        task["hints_removed_path"] = task["ground_truth_path"]
    elif change == "wrong_count":
        manifest["selection"]["panel_count"] = 2
    elif change == "bad_digest":
        task["ground_truth_sha256"] = "not a digest"
    elif change == "unsafe_path":
        task["ground_truth_path"] = "../../outside.dfy"
    elif change == "old_version":
        manifest["manifest_version"] = 1
    elif change == "empty_tasks":
        manifest["tasks"] = []
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(audit.AuditError, match=error):
        audit.audit_manifest(manifest_path, root)


def test_duplicate_json_keys_are_not_silently_overwritten(audit, tmp_path):
    manifest, root, _ = panel(tmp_path)
    manifest.write_text('{"manifest_version": 1, "manifest_version": 2}', encoding="utf-8")
    with pytest.raises(audit.AuditError, match="duplicate_json_key"):
        audit.audit_manifest(manifest, root)


def test_file_size_bound_is_reported_without_scanning(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, "method VeryLongMethodName() {}")
    result = audit.audit_manifest(manifest, root, limits=audit.AuditLimits(max_file_bytes=20))
    row = records(result)["truth/main.dfy"]
    assert row["errors"]["file_byte_limit"] == 1
    assert row["sha256"] is None
    assert row["counts"] is None


def test_total_source_byte_bound_is_reported(audit, tmp_path):
    manifest, root, _ = panel(tmp_path)
    result = audit.audit_manifest(
        manifest, root, limits=audit.AuditLimits(max_total_source_bytes=20)
    )
    assert result["aggregate"]["source_bytes_read"] <= 20
    assert result["aggregate"]["file_error_counts"]["total_source_byte_limit"] == 1
    assert result["audit_complete"] is False


def test_dependency_file_bound_keeps_the_manifest_denominator(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "dep.dfy"')
    source_file(root, "truth/dep.dfy", "lemma D() {}")
    result = audit.audit_manifest(manifest, root, limits=audit.AuditLimits(max_files=2))
    edge = records(result)["truth/main.dfy"]["includes"][0]
    assert edge["errors"]["file_count_limit"] == 1
    assert edge["status"] == "UNRESOLVED"
    assert result["aggregate"]["manifest_files"] == 2
    assert result["aggregate"]["files_hashed"] == 2


def test_global_include_bound_is_explicit(audit, tmp_path):
    manifest, root, _ = panel(tmp_path, 'include "a.dfy"\ninclude "b.dfy"')
    source_file(root, "truth/a.dfy", "lemma A() {}")
    source_file(root, "truth/b.dfy", "lemma B() {}")
    result = audit.audit_manifest(manifest, root, limits=audit.AuditLimits(max_include_edges=1))
    row = records(result)["truth/main.dfy"]
    assert len(row["includes"]) == 1
    assert row["errors"]["total_include_limit"] == 1
    assert row["counts"]["unexpanded_include_directives"] == 1
    assert result["audit_complete"] is False


@pytest.mark.parametrize(
    "text, limits, error",
    [
        ("assume true; assume false;", {"max_tokens_per_file": 3}, "token_limit"),
        ("/* /* /* */ */ */", {"max_nesting": 2}, "comment_depth_limit"),
        ("(((true)))", {"max_nesting": 2}, "delimiter_depth_limit"),
        ('include "a.dfy"\ninclude "b.dfy"', {"max_includes_per_file": 1}, "include_count_limit"),
    ],
)
def test_scanner_resource_bounds_are_explicit(audit, text, limits, error):
    result = audit.scan_source(text, limits=audit.AuditLimits(**limits))
    assert result["scan_complete"] is False
    assert result["errors"][error] >= 1


def test_manifest_size_is_bounded(audit, tmp_path):
    manifest, root, _ = panel(tmp_path)
    with pytest.raises(audit.AuditError, match="manifest_byte_limit"):
        audit.audit_manifest(manifest, root, limits=audit.AuditLimits(max_manifest_bytes=10))


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_invalid_limits_are_rejected(audit, tmp_path, value):
    manifest, root, _ = panel(tmp_path)
    with pytest.raises(audit.AuditError, match="invalid_audit_limits"):
        audit.audit_manifest(manifest, root, limits=audit.AuditLimits(max_files=value))


def test_cli_writes_only_source_free_json_and_keeps_findings_diagnostic(audit, tmp_path, capsys):
    manifest, root, _ = panel(tmp_path, 'include "missing.dfy"')
    output = tmp_path / "results/audit.json"
    status = audit.main([
        "--manifest", str(manifest), "--source-root", str(root), "--output", str(output)
    ])
    captured = capsys.readouterr()
    assert status == 0
    assert captured.err == ""
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["audit_complete"] is False
    assert json.loads(captured.out)["aggregate"] == result["aggregate"]
    assert str(tmp_path) not in captured.out


@pytest.mark.parametrize("destination", ["manifest", "source"])
def test_cli_refuses_to_overwrite_the_manifest_or_sources(audit, tmp_path, capsys, destination):
    manifest, root, _ = panel(tmp_path)
    output = manifest if destination == "manifest" else root / "audit.json"
    original = manifest.read_bytes()
    status = audit.main([
        "--manifest", str(manifest), "--source-root", str(root), "--output", str(output)
    ])
    captured = capsys.readouterr()
    assert status == 2
    assert "unsafe_output_path" in captured.err
    assert manifest.read_bytes() == original
    assert str(tmp_path) not in captured.err


def test_cli_invalid_input_diagnostics_do_not_echo_source_or_paths(audit, tmp_path, capsys):
    manifest, root, _ = panel(tmp_path)
    manifest.write_text('{"PRIVATE_MANIFEST_CANARY":', encoding="utf-8")
    status = audit.main([
        "--manifest", str(manifest), "--source-root", str(root),
        "--output", str(tmp_path / "audit.json"),
    ])
    captured = capsys.readouterr()
    assert status == 2
    assert "invalid_manifest_json" in captured.err
    assert "PRIVATE_MANIFEST_CANARY" not in captured.err
    assert str(tmp_path) not in captured.err
