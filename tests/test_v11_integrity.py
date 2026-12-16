"""Meaningful schema, rule, clean-control and failure-injection checks for v11."""
import copy
import csv
import io
import json
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from papertrail import integrity_review_v11 as engine

ROOT = Path(__file__).resolve().parents[1]
TEXT = "模擬活動當日共有二十人。"


def clean():
    return {"schema_version": 11, "manuscript_version": "SIM-clean-11", "timeline": {"review_date": "2026-12-16"},
            "sources": [{"id": "S1", "title": "模擬當日統計", "authors": ["模擬研究者"], "role": "作者", "year": 2025,
                         "publication_date": "2025-05-21", "retrieval_date": "2025-05-22", "data_start": "2025-05-20", "data_end": "2025-05-20",
                         "url": "https://example.invalid/s1", "version": "v1", "reading_status": "已核原文相關頁段", "original_locator": "模擬表一"}],
            "claims": [{"id": "C1", "statement": TEXT, "locator": "模擬第1行", "level": "觀察事實", "event_date": "2025-05-20",
                        "temporal_scope": "event", "sources": [{"id": "S1", "relation": "直接支持", "locator": "模擬表一"}]}],
            "procedure": {"method": "模擬登錄程序", "gap": "模擬登錄缺口", "consistency": "模擬登錄對照", "counterevidence": "模擬登錄反例"}}


def report(change=None):
    data = clean()
    if change:
        change(data)
    return engine.audit(data, TEXT)


def codes(result):
    return {finding["code"] for finding in result["findings"]}


def source(data):
    return data["sources"][0]


def claim(data):
    return data["claims"][0]


def link(data):
    return claim(data)["sources"][0]


def add_second(data):
    second = copy.deepcopy(source(data))
    second.update(id="S2", title="模擬第二來源", url="https://example.invalid/s2")
    data["sources"].append(second)
    claim(data)["sources"].append({"id": "S2", "relation": "直接支持", "locator": "模擬表二"})
    return second


def versions(data):
    source(data).update(version="v2", versions=[
        {"version": "v1", "sample_size": 80, "metrics": {"比率": 0.62}, "conclusion": "模擬第一版結論"},
        {"version": "v2", "sample_size": 120, "metrics": {"比率": 0.68}, "conclusion": "模擬修訂結論"}])
    link(data).update(used_version="v2", used_sample_size=120, used_metrics={"比率": 0.68})


class SchemaTests(unittest.TestCase):
    def test_schema_exact_integer_not_bool_or_float(self):
        for value in (True, False, 10.0, 11.0, "11", None, 12):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report(lambda d: d.update(schema_version=value))

    def test_schema10_compatibility_output11(self):
        old = ROOT / "tests/fixtures/v10_integrity"
        result = engine.audit(json.loads((old / "ledger.json").read_text()), (old / "manuscript.md").read_text())
        self.assertEqual((result["schema_version"], result["input_schema_version"]), (11, 10))

    def test_required_fields_and_duplicate_unknown_ids_rejected(self):
        for mutate in (lambda d: d.update(manuscript_version=" "), lambda d: d.update(sources=None),
                       lambda d: d["sources"].append(copy.deepcopy(source(d))),
                       lambda d: link(d).update(id="NOPE"), lambda d: claim(d)["sources"].append(copy.deepcopy(link(d)))):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                report(mutate)

    def test_malformed_enums_are_value_errors_not_type_errors(self):
        for mutate in (lambda d: source(d).update(reading_status=[]), lambda d: source(d).update(source_kind={}),
                       lambda d: claim(d).update(level=[]), lambda d: claim(d).update(temporal_scope=[]),
                       lambda d: link(d).update(relation=[])):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                report(mutate)

    def test_null_asserted_count_is_unknown_not_crash_or_zero(self):
        result = report(lambda d: claim(d).update(asserted_independent_count=None))
        self.assertNotIn("COUNT_OVERSTATED", codes(result))
        self.assertIsNone(result["claim_counts"][0]["asserted_independent_count"])

    def test_counts_reject_float_boolean_negative_and_containers(self):
        for value in (True, 1.0, -1, [], "2"):
            for setter in (lambda d: claim(d).update(asserted_independent_count=value), lambda d: link(d).update(used_sample_size=value)):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    report(setter)

    def test_authors_and_bibliographic_fields_are_typed(self):
        for mutate in (lambda d: source(d).update(authors=7), lambda d: source(d).update(authors="甲"),
                       lambda d: source(d).update(authors=["甲", None]), lambda d: source(d).update(year=True),
                       lambda d: source(d).update(original_metadata={"authors": 3}), lambda d: source(d).update(pages=[])):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                report(mutate)

    def test_date_field_types_rejected_but_null_allowed(self):
        for value in (True, 20250520, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report(lambda d: source(d).update(publication_date=value))
        self.assertIn("DATE_MISSING", codes(report(lambda d: source(d).update(publication_date=None))))

    def test_metric_values_are_finite_and_not_boolean(self):
        for value in (float("nan"), float("inf"), True, [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report(lambda d: link(d).update(used_metrics={"x": value}))

    def test_versions_must_be_named_unique_records(self):
        for value in ({}, [1], [{"version": ""}], [{"version": "v1"}, {"version": "v1"}]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report(lambda d: source(d).update(versions=value))

    def test_top_level_used_values_not_silently_applied_to_all_sources(self):
        with self.assertRaises(ValueError):
            report(lambda d: claim(d).update(used_sample_size=10))

    def test_duplicate_json_keys_nonfinite_json_and_wrong_encoding(self):
        for raw in (b'{"a":1,"a":2}', b'{"x":NaN}', b'{"x":Infinity}', b'\xff'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                engine.read_json(raw)

    def test_hash_contract_validated(self):
        for hashes in ([], {}, {"manuscript": "x", "ledger": "0" * 64}, {"manuscript": "A" * 64, "ledger": "0" * 64}):
            with self.subTest(hashes=hashes), self.assertRaises(ValueError):
                engine.audit(clean(), TEXT, hashes)


class TemporalTests(unittest.TestCase):
    def test_clean_event_observation_no_rule_flags(self):
        result = report()
        self.assertEqual(result["summary"]["rule_flags"], 0)
        self.assertEqual(codes(result), {"HUMAN_GATE"})

    def test_pre_event_data_for_event_fact_caught(self):
        result = report(lambda d: source(d).update(data_start="2025-04-01", data_end="2025-04-30"))
        self.assertIn("PRE_EVENT_DATA", codes(result))

    def test_unspecified_observation_not_silently_assumed_valid(self):
        def change(d):
            claim(d).pop("temporal_scope")
            source(d).update(data_start="2025-04-01", data_end="2025-04-30")
        self.assertTrue({"TEMPORAL_SCOPE_UNSPECIFIED", "PRE_EVENT_DATA"} <= codes(report(change)))

    def test_historical_background_pre_event_is_not_effect_misuse(self):
        def change(d):
            claim(d).update(level="背景", temporal_scope="context")
            link(d).update(relation="背景用途")
            source(d).update(data_start="2025-04-01", data_end="2025-04-30", publication_date="2025-05-01")
        self.assertFalse({"PRE_EVENT_DATA", "PRE_EVENT_PUBLICATION", "NO_DIRECT_SUPPORT"} & codes(report(change)))

    def test_partial_support_still_gets_temporal_review(self):
        def change(d):
            source(d).update(data_start="2025-04-01", data_end="2025-04-30")
            link(d).update(relation="部分支持")
        self.assertIn("PRE_EVENT_DATA", codes(report(change)))

    def test_cross_event_range_is_flagged(self):
        self.assertIn("CROSS_EVENT_DATA", codes(report(lambda d: source(d).update(data_start="2025-04-30", data_end="2025-05-20"))))

    def test_missing_start_with_post_end_does_not_pass(self):
        result = report(lambda d: source(d).update(data_start=None, data_end="2025-05-21"))
        self.assertTrue({"DATA_RANGE_INCOMPLETE", "OBSERVATION_DATE_MISSING"} <= codes(result))
        self.assertIn("未知", result["evidence"][0]["temporal"])

    def test_both_missing_dates_not_inferred_from_publication(self):
        result = report(lambda d: source(d).update(data_start=None, data_end=None))
        self.assertIn("OBSERVATION_DATE_MISSING", codes(result))

    def test_partial_dates_preserved_as_precision_issue(self):
        result = report(lambda d: source(d).update(publication_date="2025-05", data_start="2025", data_end="2025-05"))
        self.assertIn("DATE_PRECISION", codes(result))
        self.assertNotIn("DATE_INVALID", codes(result))
        self.assertIn("OBSERVATION_DATE_MISSING", codes(result))

    def test_calendar_impossible_date_not_coerced(self):
        for value in ("2025-02-29", "2025-13", "2025-00-10", "2025/05/01"):
            with self.subTest(value=value):
                self.assertIn("DATE_INVALID", codes(report(lambda d: source(d).update(publication_date=value))))

    def test_invalid_range_not_given_positive_temporal_result(self):
        result = report(lambda d: source(d).update(data_start="2025-05-23", data_end="2025-05-21"))
        self.assertIn("DATA_ORDER", codes(result))
        self.assertIn("停止", result["evidence"][0]["temporal"])

    def test_publication_before_data_end_requires_version_review(self):
        result = report(lambda d: source(d).update(data_end="2025-05-30"))
        self.assertIn("PUBLICATION_BEFORE_DATA_END", codes(result))

    def test_later_revision_is_pending_not_exonerated(self):
        result = report(lambda d: source(d).update(data_end="2025-05-30", version_date="2025-06-01", version_record="模擬後版記錄", retrieval_date="2025-06-02"))
        self.assertIn("UPDATED_VERSION_VERIFY", codes(result))
        self.assertNotIn("PUBLICATION_BEFORE_DATA_END", codes(result))

    def test_same_day_causal_time_not_inferred(self):
        result = report(lambda d: claim(d).update(level="因果效果", temporal_scope="post_event"))
        self.assertIn("SAME_DAY_TIMING", codes(result))
        self.assertNotIn("PRE_EVENT_DATA", codes(result))

    def test_post_level_cannot_be_hidden_with_context_scope(self):
        result = report(lambda d: (claim(d).update(level="因果效果", temporal_scope="context"), source(d).update(data_start="2025-04-01", data_end="2025-04-30")))
        self.assertTrue({"LEVEL_SCOPE_CONFLICT", "PRE_EVENT_DATA"} <= codes(result))

    def test_early_version_record_requires_review(self):
        result = report(lambda d: source(d).update(publication_date="2025-06-01", early_version_date="2025-05-20", version_record="模擬存檔"))
        self.assertIn("EARLY_VERSION_VERIFY", codes(result))
        self.assertNotIn("RETRIEVAL_BEFORE_PUBLICATION", codes(result))

    def test_timeline_order_checked_even_if_acceptance_missing(self):
        result = report(lambda d: d["timeline"].update(submitted="2025-08-01", published="2025-07-01"))
        self.assertIn("MANUSCRIPT_ORDER", codes(result))

    def test_missing_event_date_retains_pending(self):
        self.assertIn("EVENT_DATE_MISSING", codes(report(lambda d: claim(d).update(event_date=None))))


class IndependenceTests(unittest.TestCase):
    def test_explicit_origin_dependency_reduces_declared_upper_bound(self):
        def change(d):
            second = add_second(d)
            source(d)["origin_id"] = second["origin_id"] = "SIM-ORIGIN"
            claim(d)["asserted_independent_count"] = 2
        result = report(change)
        self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 1)
        self.assertIn("COUNT_OVERSTATED", codes(result))

    def test_doi_distinct_origins_not_merged(self):
        def change(d):
            second = add_second(d)
            source(d).update(doi="10.9999/shared", origin_id="ORIGIN-A")
            second.update(doi="10.9999/shared", origin_id="ORIGIN-B")
            claim(d)["asserted_independent_count"] = 2
        result = report(change)
        self.assertIn("SHARED_IDENTIFIER_AMBIGUOUS", codes(result))
        self.assertNotIn("COUNT_OVERSTATED", codes(result))
        self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 2)
        self.assertEqual(len({row["bibliographic_group"] for row in result["sources"]}), 1)

    def test_doi_document_image_dataset_not_same_evidence(self):
        for kind in ("image", "dataset"):
            def change(d):
                second = add_second(d)
                source(d).update(doi="10.9999/shared", source_kind="document")
                second.update(doi="10.9999/shared", source_kind=kind)
            with self.subTest(kind=kind):
                result = report(change)
                self.assertIn("SHARED_IDENTIFIER_AMBIGUOUS", codes(result))
                self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 2)

    def test_doi_alone_cannot_certify_evidence_dependence(self):
        def change(d):
            second = add_second(d)
            source(d)["doi"] = second["doi"] = "10.9999/shared"
        result = report(change)
        self.assertIn("BIBLIOGRAPHIC_DUPLICATE_CANDIDATE", codes(result))
        self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 2)

    def test_whitespace_identifiers_do_not_merge_unknown_origins(self):
        def change(d):
            second = add_second(d)
            for key in ("origin_id", "study_id", "evidence_unit_id"):
                source(d)[key] = second[key] = " \t "
            claim(d)["asserted_independent_count"] = 2
        result = report(change)
        self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 2)
        self.assertNotIn("COUNT_OVERSTATED", codes(result))

    def test_partial_background_not_counted_as_direct_support(self):
        for relation in ("部分支持", "背景用途", "無法支持", "尚待核實"):
            with self.subTest(relation=relation):
                result = report(lambda d: (link(d).update(relation=relation), claim(d).update(asserted_independent_count=1)))
                self.assertEqual(result["claim_counts"][0]["direct_declared_count"], 0)
                self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 0)
                self.assertIn("COUNT_OVERSTATED", codes(result))

    def test_independent_clean_sources_no_false_overcount(self):
        result = report(lambda d: (add_second(d), claim(d).update(asserted_independent_count=2)))
        self.assertNotIn("COUNT_OVERSTATED", codes(result))
        self.assertIsNone(result["claim_counts"][0]["confirmed_independent_count"])

    def test_title_match_is_candidate_only(self):
        result = report(lambda d: add_second(d).update(title=source(d)["title"]))
        self.assertIn("TITLE_CANDIDATE", codes(result))
        self.assertEqual(result["claim_counts"][0]["candidate_group_upper_bound"], 2)

    def test_url_nondefault_ports_and_semantic_queries_retained(self):
        fn = engine.canonical_url
        self.assertNotEqual(fn("https://example.invalid:443/a"), fn("https://example.invalid:8443/a"))
        self.assertNotEqual(fn("https://example.invalid/a?id=1"), fn("https://example.invalid/a?id=2"))
        self.assertNotEqual(fn("https://example.invalid/a"), fn("http://example.invalid/a"))
        self.assertEqual(fn("https://EXAMPLE.invalid:443/a?utm_source=x#b"), "https://example.invalid/a")

    def test_url_rejects_credentials_and_invalid_port(self):
        self.assertEqual(engine.canonical_url("https://user:secret@example.invalid/a"), "")
        self.assertEqual(engine.canonical_url("https://example.invalid:99999/a"), "")


class VersionTests(unittest.TestCase):
    def test_selected_values_consistent_no_version_anomaly(self):
        result = report(versions)
        self.assertFalse(any(f["code"].startswith("VERSION_") for f in result["findings"]))

    def test_selected_sample_matches_other_version_not_selected(self):
        result = report(lambda d: (versions(d), link(d).update(used_sample_size=80)))
        self.assertIn("VERSION_SAMPLE_MISMATCH", codes(result))
        self.assertTrue(any("v1" in f["reason"] for f in result["findings"] if f["code"] == "VERSION_SAMPLE_MISMATCH"))

    def test_metric_mismatch_unit_or_rounding_is_pending(self):
        result = report(lambda d: (versions(d), link(d).update(used_metrics={"比率": 68})))
        finding = next(f for f in result["findings"] if f["code"] == "VERSION_METRIC_MISMATCH")
        self.assertEqual(finding["state"], "待查證")

    def test_conclusion_difference_does_not_claim_semantic_contradiction(self):
        result = report(lambda d: (versions(d), link(d).update(used_conclusion="模擬修訂結論的改述")))
        finding = next(f for f in result["findings"] if f["code"] == "VERSION_CONCLUSION_TEXT_DIFF")
        self.assertIn("語意是否矛盾未知", finding["reason"])

    def test_explicit_different_version_no_table_not_compared_to_wrong_version(self):
        result = report(lambda d: (source(d).update(version="v2", sample_size=200), link(d).update(used_version="v1", used_sample_size=200)))
        self.assertIn("VERSION_NOT_REGISTERED", codes(result))
        self.assertNotIn("VERSION_SAMPLE_MISMATCH", codes(result))

    def test_multiple_versions_require_link_selection(self):
        result = report(lambda d: (versions(d), link(d).pop("used_version")))
        self.assertIn("VERSION_SELECTION_MISSING", codes(result))

    def test_unknown_values_not_equal_to_zero_or_none(self):
        for mutate in (lambda d: link(d).update(used_sample_size=None), lambda d: link(d).update(used_metrics={"比率": None}),
                       lambda d: link(d).update(used_metrics={"新指標": 0})):
            with self.subTest(mutate=mutate):
                result = report(lambda d: (versions(d), mutate(d)))
                self.assertIn("VERSION_VALUE_UNAVAILABLE", codes(result))

    def test_nested_selected_version_date_compared_to_retrieval(self):
        result = report(lambda d: (versions(d), source(d)["versions"][1].update(version_date="2025-06-01")))
        self.assertIn("VERSION_AFTER_RETRIEVAL", codes(result))

    def test_unused_future_version_no_false_date_warning(self):
        result = report(lambda d: (versions(d), source(d)["versions"].append({"version": "v3", "version_date": "2027-01-01"})))
        self.assertNotIn("VERSION_AFTER_RETRIEVAL", codes(result))

    def test_link_version_date_compared_even_if_source_uses_another(self):
        result = report(lambda d: (versions(d), source(d).update(version="v1"), source(d)["versions"][1].update(version_date="2025-06-01")))
        self.assertIn("VERSION_AFTER_RETRIEVAL", codes(result))

    def test_same_version_date_different_locations_flagged(self):
        result = report(lambda d: (versions(d), source(d).update(version_date="2025-05-20"), source(d)["versions"][1].update(version_date="2025-05-21")))
        self.assertIn("VERSION_DATE_MISMATCH", codes(result))


class BibliographyAndReportTests(unittest.TestCase):
    def test_author_array_boundaries_preserved(self):
        result = report(lambda d: source(d).update(authors=["甲", "乙"], original_metadata={"authors": ["甲乙"]}))
        self.assertIn("METADATA_MISMATCH", codes(result))

    def test_doi_normalization_without_existence_claim(self):
        self.assertEqual(engine.doi("https://doi.org/10.9999/ABC"), "10.9999/abc")
        result = report(lambda d: source(d).update(doi="10.9999/ABC", original_metadata={"doi": "https://doi.org/10.9999/abc"}))
        self.assertNotIn("METADATA_MISMATCH", codes(result))
        self.assertEqual(result["summary"]["original_source_verified_by_tool"], 0)

    def test_chat_url_is_not_publication_evidence(self):
        self.assertIn("AI_CONVERSATION_URL", codes(report(lambda d: source(d).update(url="https://chatgpt.com/c/FAKE-SIM"))))

    def test_original_reading_is_only_a_declaration(self):
        result = report()
        self.assertIn("自述", result["sources"][0]["reading_verification"])
        self.assertEqual(result["evidence"][0]["human_support"], "尚待核實")
        self.assertFalse(result["summary"]["semantic_verification_completed"])

    def test_read_without_locator_not_accepted_as_direct_verification(self):
        result = report(lambda d: source(d).pop("original_locator"))
        self.assertTrue({"READ_LOCATOR_MISSING", "DIRECT_SUPPORT_UNVERIFIED"} <= codes(result))

    def test_empty_scope_is_not_a_clean_review(self):
        result = engine.audit({"schema_version": 11, "manuscript_version": "SIM-empty", "sources": [], "claims": []}, "x")
        self.assertTrue({"SOURCE_SCOPE_EMPTY", "CLAIM_SCOPE_EMPTY"} <= codes(result))
        self.assertEqual(result["summary"]["assessed_registered_claims"], 0)
        self.assertIsNone(result["summary"]["full_manuscript_coverage_percent"])
        self.assertEqual(result["summary"]["human_gates"], 7)

    def test_registered_counts_not_full_manuscript_coverage(self):
        result = report()
        self.assertEqual(result["summary"]["assessed_registered_sources"], 1)
        self.assertEqual(result["summary"]["assessed_registered_claims"], 1)
        self.assertIsNone(result["summary"]["manuscript_claim_total"])
        self.assertIn("零規則提示不代表通過", result["summary"]["release_status"])
        self.assertEqual(len(result["reviewer_questions"]), 3)

    def test_findings_hashes_and_axis_counts_match_content(self):
        result = report(lambda d: source(d).update(publication_date="2025-07-01"))
        self.assertEqual(len({f["id"] for f in result["findings"]}), len(result["findings"]))
        for finding in result["findings"]:
            expected = engine.sha(engine.canon({k: v for k, v in finding.items() if k != "finding_sha256"}))
            self.assertEqual(finding["finding_sha256"], expected)
        for axis in result["axes"]:
            self.assertEqual(axis["rule_flags"], sum(f["axis"] == axis["axis"] and f["code"] != "HUMAN_GATE" for f in result["findings"]))

    def test_audit_does_not_mutate_input_or_return_aliases(self):
        data = clean()
        before = copy.deepcopy(data)
        result = engine.audit(data, TEXT)
        result["claims"][0]["sources"][0]["relation"] = "尚待核實"
        result["sources"][0]["authors"].append("變更回傳物件")
        self.assertEqual(data, before)

    def test_root_fixture_detects_requested_four_axes(self):
        fixture = ROOT / "examples/integrity-v11"
        result = engine.audit(json.loads((fixture / "ledger.json").read_text()), (fixture / "manuscript.md").read_text())
        self.assertTrue({"RETRIEVAL_BEFORE_PUBLICATION", "PRE_EVENT_DATA", "COUNT_OVERSTATED", "METADATA_MISMATCH", "VERSION_SAMPLE_MISMATCH"} <= codes(result))
        c4 = {f["code"] for f in result["findings"] if f["claim_id"] == "C04"}
        c6 = {f["code"] for f in result["findings"] if f["claim_id"] == "C06"}
        self.assertNotIn("PRE_EVENT_DATA", c4 | c6)


class IOTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.m = self.inputs / "manuscript.md"
        self.l = self.inputs / "ledger.json"
        self.out = self.root / "output"
        self.m.write_text(TEXT, encoding="utf-8")
        self.l.write_text(json.dumps(clean(), ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def run_review(self):
        return engine.run(self.m, self.l, self.out)

    def test_fresh_complete_reports_and_original_hashes_preserved(self):
        original = [engine.sha(p.read_bytes()) for p in (self.m, self.l)]
        first, second = self.run_review(), self.run_review()
        self.assertNotEqual(first, second)
        self.assertEqual(original, [engine.sha(p.read_bytes()) for p in (self.m, self.l)])
        self.assertEqual({p.name for p in first.iterdir()}, {"integrity-review.json", "findings.csv", "claim-evidence.csv", "source-groups.csv"})
        result = json.loads((first / "integrity-review.json").read_text())
        self.assertEqual(result["hashes"], dict(zip(("manuscript", "ledger"), original)))

    def test_csv_links_to_exact_report_bytes_and_finding_hash(self):
        target = self.run_review()
        body = (target / "integrity-review.json").read_bytes()
        with (target / "findings.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertTrue(all(row["review_sha256"] == engine.sha(body) for row in rows))
        self.assertEqual(rows[0]["finding_sha256"], json.loads(body)["findings"][0]["finding_sha256"])

    def test_output_failure_removes_partial_directory(self):
        with patch.object(engine, "csv_out", side_effect=OSError("模擬磁碟寫入失敗")), self.assertRaises(OSError):
            self.run_review()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_input_mutation_during_staged_writes_prevents_publication(self):
        actual = engine.csv_out
        changed = False
        def mutate(*args, **kwargs):
            nonlocal changed
            if not changed:
                self.m.write_text(TEXT + "新增字", encoding="utf-8")
                changed = True
            return actual(*args, **kwargs)
        with patch.object(engine, "csv_out", side_effect=mutate), self.assertRaisesRegex(ValueError, "變動"):
            self.run_review()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_ledger_mutation_during_writes_also_prevents_publication(self):
        actual = engine.csv_out
        def mutate(*args, **kwargs):
            self.l.write_text("{}", encoding="utf-8")
            return actual(*args, **kwargs)
        with patch.object(engine, "csv_out", side_effect=mutate), self.assertRaisesRegex(ValueError, "變動"):
            self.run_review()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_output_containing_original_refused(self):
        with self.assertRaises(ValueError):
            engine.run(self.m, self.l, self.root)

    def test_input_final_symlink_refused(self):
        alias = self.inputs / "alias.md"
        alias.symlink_to(self.m)
        with self.assertRaisesRegex(ValueError, "符號連結"):
            engine.run(alias, self.l, self.out)

    def test_input_ancestor_symlink_refused(self):
        alias = self.root / "input_alias"
        alias.symlink_to(self.inputs, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "符號連結"):
            engine.run(alias / self.m.name, self.l, self.out)

    def test_output_final_and_ancestor_symlink_refused(self):
        self.out.mkdir()
        alias = self.root / "output_alias"
        alias.symlink_to(self.out, target_is_directory=True)
        for path in (alias, alias / "new"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "符號連結"):
                engine.run(self.m, self.l, path)

    def test_empty_or_invalid_input_has_no_report(self):
        for data in (" ", "\ufeff"):
            self.m.write_text(data, encoding="utf-8")
            with self.assertRaises(ValueError):
                self.run_review()
            self.assertFalse(self.out.exists())

    def test_existing_files_in_output_preserved(self):
        self.out.mkdir()
        sentinel = self.out / "original.txt"
        sentinel.write_text("保留原件", encoding="utf-8")
        self.run_review()
        self.assertEqual(sentinel.read_text(), "保留原件")

    def test_csv_formula_strings_escaped_after_bom_and_control_prefixes(self):
        for value in ("=1+1", " \t+SUM(A1)", "\ufeff@cmd", "\x01-2"):
            with self.subTest(value=value):
                self.assertTrue(engine.cell(value).startswith("'"))
        self.assertEqual(engine.cell("一般說明"), "一般說明")

    def test_docx_body_extraction_states_coverage_limit(self):
        xml = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>SIM</w:t></w:r></w:p></w:body></w:document>'
        raw = io.BytesIO()
        with ZipFile(raw, "w") as archive:
            archive.writestr("word/document.xml", xml)
        text, scope = engine._text_from_bytes(raw.getvalue(), ".docx")
        self.assertEqual(text, "SIM")
        self.assertIn("不涵蓋註腳", scope)

    def test_docx_duplicate_xml_and_entities_rejected(self):
        for duplicate, xml in ((True, b"<a/>"), (False, b'<!DOCTYPE a [<!ENTITY x "SIM">]><a>&x;</a>')):
            raw = io.BytesIO()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with ZipFile(raw, "w") as archive:
                    archive.writestr("word/document.xml", xml)
                    if duplicate:
                        archive.writestr("word/document.xml", xml)
            with self.subTest(duplicate=duplicate), self.assertRaises(ValueError):
                engine._text_from_bytes(raw.getvalue(), ".docx")

    def test_malformed_docx_is_actionable_value_error(self):
        with self.assertRaises(ValueError):
            engine._text_from_bytes(b"not a ZIP", ".docx")


if __name__ == "__main__":
    unittest.main()
