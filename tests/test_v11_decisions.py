#!/usr/bin/env python3
"""Synthetic v11 handoff tests; complete fixtures are not real human reviews.

No private manuscript or review is loaded.  OOXML files below are minimal
reader fixtures written with the standard library; formulas are never run.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import copy
import csv
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import warnings
import xml.etree.ElementTree as ET
import zipfile

from papertrail import reconcile_integrity_v11 as rv

TOOL = Path(rv.__file__)
S, R, P = rv.NS["s"], rv.NS["r"], rv.NS["p"]


def column(n):
    value = ""
    while n:
        n, remainder = divmod(n - 1, 26)
        value = chr(65 + remainder) + value
    return value


def make_xlsx(path, rows, *, shared=False, overrides=None, extras=(), merged=None,
              sheet_name=rv.XLSX_SHEET, target="worksheets/sheet1.xml",
              external=False, other_formula=False, headers=None):
    """B5 table; cell overrides use (kind, value), never evaluated values."""
    overrides = overrides or {}
    sheet = ET.Element("{" + S + "}worksheet")
    data = ET.SubElement(sheet, "{" + S + "}sheetData")
    row_nodes, strings = {}, []

    def put(ref, kind, value):
        row_number, _ = rv._coordinates(ref)
        row = row_nodes.get(row_number)
        if row is None:
            row = ET.SubElement(data, "{" + S + "}row", r=str(row_number))
            row_nodes[row_number] = row
        if kind == "blank":
            ET.SubElement(row, "{" + S + "}c", r=ref)
        elif kind == "inline":
            cell = ET.SubElement(row, "{" + S + "}c", r=ref, t="inlineStr")
            ET.SubElement(ET.SubElement(cell, "{" + S + "}is"), "{" + S + "}t").text = str(value)
        elif kind == "shared":
            cell = ET.SubElement(row, "{" + S + "}c", r=ref, t="s")
            strings.append(str(value))
            ET.SubElement(cell, "{" + S + "}v").text = str(len(strings) - 1)
        elif kind == "formula":
            cell = ET.SubElement(row, "{" + S + "}c", r=ref, t="str")
            ET.SubElement(cell, "{" + S + "}f").text = str(value)
            ET.SubElement(cell, "{" + S + "}v").text = "已填覆核紀錄"
        else:
            cell = ET.SubElement(row, "{" + S + "}c", r=ref, t=kind)
            ET.SubElement(cell, "{" + S + "}v").text = str(value)

    put("B2", "inline", "去識別化模擬決策表")
    put("B3", "inline", "人工決策")
    matrix = [headers or rv.BOUND_COLS] + [[r[k] for k in rv.BOUND_COLS] for r in rows]
    for rn, values in enumerate(matrix, rv.XLSX_HEADER_ROW):
        for cn, value in enumerate(values, rv.XLSX_START_COL):
            ref = column(cn) + str(rn)
            kind, value = overrides.get(ref, ("shared" if shared else "inline", value))
            put(ref, kind, value)
    for ref, kind, value in extras:
        put(ref, kind, value)
    if merged:
        merges = ET.SubElement(sheet, "{" + S + "}mergeCells", count="1")
        ET.SubElement(merges, "{" + S + "}mergeCell", ref=merged)
    workbook = ET.Element("{" + S + "}workbook")
    sheets = ET.SubElement(workbook, "{" + S + "}sheets")
    ET.SubElement(sheets, "{" + S + "}sheet", {"name": sheet_name, "sheetId": "1", "{" + R + "}id": "rId1"})
    relationships = ET.Element("{" + P + "}Relationships")
    attributes = {"Id": "rId1", "Type": R + "/worksheet", "Target": target}
    if external:
        attributes["TargetMode"] = "External"
    ET.SubElement(relationships, "{" + P + "}Relationship", attributes)
    if other_formula:
        ET.SubElement(sheets, "{" + S + "}sheet", {"name": "摘要", "sheetId": "2", "{" + R + "}id": "rId2"})
        ET.SubElement(relationships, "{" + P + "}Relationship", Id="rId2", Type=R + "/worksheet", Target="worksheets/sheet2.xml")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>')
        archive.writestr("xl/workbook.xml", ET.tostring(workbook))
        archive.writestr("xl/_rels/workbook.xml.rels", ET.tostring(relationships))
        archive.writestr("xl/worksheets/sheet1.xml", ET.tostring(sheet))
        if strings:
            sst = ET.Element("{" + S + "}sst")
            for value in strings:
                ET.SubElement(ET.SubElement(sst, "{" + S + "}si"), "{" + S + "}t").text = value
            archive.writestr("xl/sharedStrings.xml", ET.tostring(sst))
        if other_formula:
            archive.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="' + S + '"><sheetData><row r="1"><c r="A1"><f>SUM(1,2)</f><v>3</v></c></row></sheetData></worksheet>')
    return path


def rewrite_zip(path, member, raw):
    with zipfile.ZipFile(path) as archive:
        contents = {item.filename: archive.read(item.filename) for item in archive.infolist()}
    contents[member] = raw
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in contents.items():
            archive.writestr(name, content)


class V11DecisionBindingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="papertrail-v11-decisions-")
        self.addCleanup(self.temporary.cleanup)
        self.temp = Path(self.temporary.name)
        self.serial = 0
        self.manuscript = self.temp / "synthetic-manuscript.txt"
        self.manuscript.write_text("去識別化模擬稿件；甲方案與乙來源均為虛構。\n", encoding="utf-8")
        self.ledger = self.temp / "synthetic-ledger.json"
        self.ledger.write_bytes(rv._json_bytes({"schema_version": 11, "manuscript_version": "SYN-20261216-A", "sources": []}))
        self.report = self.temp / "integrity-review.json"
        findings = []
        for axis in range(1, 8):
            findings.append({"id": f"H{axis:02}", "axis": axis, "code": "HUMAN_GATE",
                             "location": f"七項關卡 {axis}", "claim_id": "", "source_ids": [],
                             "excerpt": "", "reason": "須人工讀取原文並留下定位及理由。",
                             "action": "回查去識別化模擬稿件與來源。", "priority": "P1",
                             "state": "MANUAL_PENDING", "review_kind": "原文人工覆核",
                             "human_status": "待人工覆核", "impact": "待判定",
                             "machine_observation": "未核證原文；僅列出關卡。"})
        findings.append({"id": "I001", "axis": 5, "code": "DATE_CONTRADICTION",
                         "location": "模擬段落 2", "claim_id": "C01", "source_ids": ["S01"],
                         "excerpt": "模擬日期文字", "reason": "模擬測試的事前資料與事後結論時序待查。",
                         "action": "回查原文日期與研究時點。", "priority": "P1", "state": "MANUAL_PENDING",
                         "review_kind": "程式線索", "human_status": "待人工覆核", "impact": "待判定",
                         "machine_observation": {"before": "2024-01-01", "after": "2025-01-01"}})
        for finding in findings:
            finding["finding_sha256"] = rv.fingerprint(finding)
        self.data = {"schema_version": 11, "mode": rv.REPORT_MODE,
                     "manuscript_version": "SYN-20261216-A", "findings": findings,
                     "hashes": {"manuscript": rv.digest(self.manuscript.read_bytes()),
                                "ledger": rv.digest(self.ledger.read_bytes())},
                     "summary": {"human_review_completed": False}}
        self.report.write_bytes(rv._json_bytes(self.data))
        self.sources_before = {p: p.read_bytes() for p in (self.manuscript, self.ledger, self.report)}
        self.prepared = self.temp / "prepared"
        code, payload, _ = self.call("prepare", out=self.prepared)
        self.assertEqual(code, 0, self.last_stderr)
        self.assertEqual(payload["status"], "PREPARED_MANUAL_PENDING")
        self.binding = self.prepared / "integrity-binding-v11.json"
        self.decisions = self.prepared / "integrity-decisions-v11.csv"

    def next_path(self, suffix=""):
        self.serial += 1
        return self.temp / ("case-" + str(self.serial) + suffix)

    def call(self, mode="validate", *, out=None, report=None, manuscript=None, ledger=None,
             binding=None, decisions=None):
        out = out or self.next_path()
        argv = [mode, "--report", str(report or self.report), "--manuscript", str(manuscript or self.manuscript),
                "--ledger", str(ledger or self.ledger), "--out", str(out)]
        if mode == "validate":
            argv += ["--binding", str(binding or self.binding), "--decisions", str(decisions or self.decisions)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = rv.main(argv)
        self.last_stdout, self.last_stderr = stdout.getvalue(), stderr.getvalue()
        receipt = out / "integrity-reconciliation-v11.json"
        payload = rv.load_json(receipt.read_bytes()) if receipt.is_file() else None
        return code, payload, out

    def read_rows(self):
        return rv.read_csv(self.decisions)

    def write_rows(self, rows, headers=None):
        path = self.next_path(".csv")
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=headers or rv.BOUND_COLS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        return path

    def modified_report(self, change, rehash=False):
        data = copy.deepcopy(self.data)
        change(data)
        if rehash:
            for finding in data["findings"]:
                finding["finding_sha256"] = rv.fingerprint(finding)
        path = self.next_path(".json")
        path.write_bytes(rv._json_bytes(data))
        return path

    def modified_binding(self, change):
        data = rv.load_json(self.binding.read_bytes())
        change(data)
        path = self.next_path(".json")
        path.write_bytes(rv._json_bytes(data))
        return path

    def complete_rows(self):
        rows = self.read_rows()
        for row in rows:
            row.update({"決策": "接受", "決策理由": "模擬人員已比對所列資料，保留限定語並校正日期。",
                        "查閱程度": "已核原文相關頁段", "支持程度": "部分支持", "問題判定": "已確認",
                        "影響程度": "局部表述", "處理優先序": "P2", "修正或補證方向": "另存修訂稿，補上日期範圍。",
                        "原文定位": "模擬來源 S01，第 2 頁第 1 段", "原文摘錄與語境": "模擬原文摘錄：僅描述事前規劃。",
                        "審查人": "模擬審查員甲", "覆核日期": "2026-12-16", "複查結果": "模擬複查確認版本、定位和限定語相符。",
                        "未解事項": "無", "完成狀態": "已填覆核紀錄", "修訂稿版本與位置": "SYN-B，第 2 段"})
        return rows

    def assert_no_certification(self, payload):
        for key in ("human_review_completed", "publication_ready", "independent_reviewer_verified",
                    "citation_semantic_support_verified", "auto_adopted_changes"):
            self.assertIs(payload[key], False, key)

    def assert_blocked(self, result, code=2):
        actual, payload, out = result
        self.assertEqual(actual, code, self.last_stdout + self.last_stderr)
        if payload is not None:
            self.assertEqual(payload["status"], "BLOCKED")
            self.assert_no_certification(payload)
        self.assertFalse((out / "checked-integrity-decisions-v11.csv").exists())
        self.assertFalse((out / "integrity-decisions-v11.csv").exists())

    def test_prepare_preserves_inputs_and_embeds_all_hashes(self):
        self.assertEqual(len(rv.BOUND_COLS), 26)
        binding = rv.load_json(self.binding.read_bytes())
        self.assertEqual(binding["report_sha256"], rv.digest(self.report.read_bytes()))
        self.assertEqual(binding["input_sha256"], self.data["hashes"])
        self.assertEqual(binding["finding_sha256"], {f["id"]: rv.fingerprint(f) for f in self.data["findings"]})
        self.assertEqual((self.prepared / "integrity-review-snapshot.json").read_bytes(), self.report.read_bytes())
        for path, raw in self.sources_before.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertTrue(all(row["完成狀態"] == "待人工覆核" for row in self.read_rows()))

    def test_cli_subprocess_reports_pending_with_exit_four(self):
        out = self.next_path()
        result = subprocess.run([sys.executable, str(TOOL), "validate", "--report", str(self.report),
                                 "--manuscript", str(self.manuscript), "--ledger", str(self.ledger),
                                 "--binding", str(self.binding), "--decisions", str(self.decisions), "--out", str(out)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "STRUCTURE_VALID_MANUAL_PENDING")

    def test_blank_rows_remain_pending_despite_binding_success(self):
        code, payload, _ = self.call()
        self.assertEqual(code, 4)
        self.assertEqual(payload["matched_rows"], 8)
        self.assertEqual(payload["complete_records"], 0)
        self.assertEqual(payload["pending_count"], 8)
        self.assert_no_certification(payload)

    def test_complete_records_do_not_certify_reading_or_publication(self):
        code, payload, _ = self.call(decisions=self.write_rows(self.complete_rows()))
        self.assertEqual(code, 0, self.last_stderr)
        self.assertEqual(payload["status"], "RECORDS_COMPLETE_NOT_VERIFIED")
        self.assertEqual(payload["complete_records"], 8)
        self.assertEqual(payload["pending_count"], 0)
        self.assert_no_certification(payload)

    def test_completion_checkbox_alone_never_completes(self):
        rows = self.read_rows()
        for row in rows:
            row["完成狀態"] = "已填覆核紀錄"
        code, payload, _ = self.call(decisions=self.write_rows(rows))
        self.assertEqual(code, 4)
        self.assertEqual(payload["complete_records"], 0)

    def test_required_human_text_cannot_be_blank_or_placeholder(self):
        for field in ("決策理由", "原文定位", "原文摘錄與語境", "審查人", "複查結果", "修正或補證方向"):
            for value in ("", "N/A", "n/a", "待查"):
                with self.subTest(field=field, value=value):
                    rows = self.complete_rows()
                    rows[0][field] = value
                    code, payload, _ = self.call(decisions=self.write_rows(rows))
                    self.assertEqual(code, 4)
                    self.assertEqual(payload["pending_count"], 1)

    def test_pending_decision_or_evidence_classification_cannot_complete(self):
        cases = {"決策": "待查", "查閱程度": "尚未核實", "支持程度": "尚待核實", "問題判定": "資料不足",
                 "影響程度": "待判定", "處理優先序": "待判定", "完成狀態": "待人工覆核"}
        for field, value in cases.items():
            with self.subTest(field=field):
                rows = self.complete_rows()
                rows[0][field] = value
                code, payload, _ = self.call(decisions=self.write_rows(rows))
                self.assertEqual(code, 4)
                self.assertEqual(payload["pending_count"], 1)

    def test_unknown_enum_blocks_instead_of_guessing(self):
        rows = self.complete_rows()
        rows[0]["決策"] = "PASS"
        self.assert_blocked(self.call(decisions=self.write_rows(rows)))

    def test_accepted_revision_requires_new_version_and_locator(self):
        for decision in ("接受", "部分接受"):
            with self.subTest(decision=decision):
                rows = self.complete_rows()
                rows[0].update({"決策": decision, "修訂稿版本與位置": ""})
                code, payload, _ = self.call(decisions=self.write_rows(rows))
                self.assertEqual(code, 4)
                self.assertEqual(payload["pending_count"], 1)

    def test_not_applicable_can_only_be_complete_with_specific_record(self):
        rows = self.complete_rows()
        rows[0].update({"決策": "不接受", "查閱程度": "不適用", "支持程度": "不適用", "問題判定": "不適用",
                        "影響程度": "不適用", "處理優先序": "不適用", "決策理由": "模擬設計沒有介入措施，所列效果判定條件不適用。",
                        "原文定位": "模擬稿件第 1 節研究設計", "原文摘錄與語境": "模擬設計段落僅列盤點與描述。",
                        "修訂稿版本與位置": ""})
        code, payload, _ = self.call(decisions=self.write_rows(rows))
        self.assertEqual(code, 0)
        self.assert_no_certification(payload)
        rows[0]["決策理由"] = "不適用"
        code, payload, _ = self.call(decisions=self.write_rows(rows))
        self.assertEqual(code, 4)
        self.assertEqual(payload["pending_count"], 1)

    def test_not_applicable_fields_conflict_with_confirmed_issue(self):
        for field in ("查閱程度", "支持程度", "影響程度", "處理優先序"):
            with self.subTest(field=field):
                rows = self.complete_rows()
                rows[0][field] = "不適用"
                code, payload, _ = self.call(decisions=self.write_rows(rows))
                self.assertEqual(code, 4)
                self.assertEqual(payload["pending_count"], 1)

    def test_direct_support_requires_original_segment_reading_record(self):
        rows = self.complete_rows()
        rows[0].update({"支持程度": "直接支持", "查閱程度": "僅核摘要"})
        code, payload, _ = self.call(decisions=self.write_rows(rows))
        self.assertEqual(code, 4)
        self.assertEqual(payload["pending_count"], 1)

    def test_support_independence_and_inference_gates_need_original_reading(self):
        for fid in ("H02", "H04", "H07"):
            with self.subTest(fid=fid):
                rows = self.complete_rows()
                next(row for row in rows if row["finding_id"] == fid)["查閱程度"] = "僅核書目"
                code, payload, _ = self.call(decisions=self.write_rows(rows))
                self.assertEqual(code, 4)
                self.assertEqual(payload["pending_count"], 1)

    def test_unresolved_items_keep_record_pending(self):
        for value in ("", "待補第 3 頁", "N/A"):
            with self.subTest(value=value):
                rows = self.complete_rows()
                rows[0]["未解事項"] = value
                code, payload, _ = self.call(decisions=self.write_rows(rows))
                self.assertEqual(code, 4)
                self.assertEqual(payload["pending_count"], 1)

    def test_invalid_date_is_blocked_and_missing_date_pending(self):
        for value in ("2026-02-30", "115/12/16", "2026-12-16T00:00:00"):
            with self.subTest(value=value):
                rows = self.complete_rows()
                rows[0]["覆核日期"] = value
                self.assert_blocked(self.call(decisions=self.write_rows(rows)))
        rows[0]["覆核日期"] = ""
        code, payload, _ = self.call(decisions=self.write_rows(rows))
        self.assertEqual(code, 4)
        self.assertEqual(payload["pending_count"], 1)

    def test_report_schema_is_exact_integer_eleven(self):
        for value in (True, "11", 10, 11.0):
            with self.subTest(value=value):
                report = self.modified_report(lambda d: d.update(schema_version=value))
                self.assert_blocked(self.call(report=report), code=3)

    def test_seven_human_gates_must_all_exist(self):
        report = self.modified_report(lambda d: d["findings"].pop(0))
        self.assert_blocked(self.call(report=report), code=3)

    def test_report_rejects_duplicate_problem_id_or_source_ids(self):
        for change in (lambda d: d["findings"].append(copy.deepcopy(d["findings"][0])),
                       lambda d: d["findings"][-1].update(source_ids=["S01", "S01"])):
            with self.subTest(change=change):
                report = self.modified_report(change, rehash=True)
                self.assert_blocked(self.call(report=report), code=3)

    def test_tampered_finding_without_new_hash_is_rejected(self):
        report = self.modified_report(lambda d: d["findings"][0].update(reason="被更改的內容"))
        self.assert_blocked(self.call(report=report), code=3)

    def test_dynamic_finding_fields_participate_in_fingerprint(self):
        report = self.modified_report(lambda d: d["findings"][0].update(verification_scope="新欄位也必須納入摘要碼"))
        self.assert_blocked(self.call(report=report), code=3)
        report = self.modified_report(lambda d: d["findings"][0].update(verification_scope="變更且重算摘要碼"), rehash=True)
        self.assert_blocked(self.call(report=report))

    def test_old_binding_rejects_rehashed_report_with_same_ids(self):
        report = self.modified_report(lambda d: d["findings"][0].update(reason="相同 ID 的新發現"), rehash=True)
        self.assert_blocked(self.call(report=report))

    def test_report_byte_hash_rejects_summary_or_whitespace_change(self):
        report = self.modified_report(lambda d: d["summary"].update(other="changed"))
        self.assert_blocked(self.call(report=report))
        report = self.next_path(".json")
        report.write_bytes(self.report.read_bytes() + b"\n")
        self.assert_blocked(self.call(report=report))

    def test_changed_manuscript_cannot_reuse_report(self):
        self.manuscript.write_text("新版本模擬內容", encoding="utf-8")
        self.assert_blocked(self.call())
        self.assertEqual(self.manuscript.read_text(encoding="utf-8"), "新版本模擬內容")

    def test_changed_ledger_cannot_reuse_report(self):
        data = rv.load_json(self.ledger.read_bytes())
        data["sources"] = [{"id": "S99"}]
        self.ledger.write_bytes(rv._json_bytes(data))
        self.assert_blocked(self.call())

    def test_ledger_schema_and_manuscript_version_checked_at_prepare(self):
        for change in (lambda d: d.update(schema_version=True), lambda d: d.update(manuscript_version="OTHER")):
            with self.subTest(change=change):
                data = rv.load_json(self.sources_before[self.ledger])
                change(data)
                self.ledger.write_bytes(rv._json_bytes(data))
                report = self.modified_report(lambda d: d["hashes"].update(ledger=rv.digest(self.ledger.read_bytes())))
                self.assert_blocked(self.call("prepare", report=report))

    def test_missing_inputs_fail_closed(self):
        for key in ("manuscript", "ledger", "binding", "decisions", "report"):
            with self.subTest(key=key):
                self.assert_blocked(self.call(**{key: self.next_path(".missing")}), code=3)

    def test_json_duplicate_keys_and_non_finite_values_rejected(self):
        for raw in (b'{"schema_version":11,"schema_version":11}', b'{"schema_version":NaN}'):
            with self.subTest(raw=raw):
                report = self.next_path(".json")
                report.write_bytes(raw)
                self.assert_blocked(self.call(report=report), code=3)

    def test_binding_contract_changes_are_blocked(self):
        for key, value in (("binding_id", "not-a-uuid"), ("report_sha256", "0" * 64),
                           ("schema_version", "v9"), ("xlsx_header_row", "5"),
                           ("human_review_completed", True), ("record_complete_is_not_verification", False),
                           ("finding_sha256", {}), ("input_sha256", {}), ("decision_columns", [])):
            with self.subTest(key=key):
                binding = self.modified_binding(lambda d: d.update({key: value}))
                self.assert_blocked(self.call(binding=binding))

    def test_each_immutable_table_field_is_bound(self):
        for key in rv.IMMUTABLE_COLS[1:]:
            with self.subTest(key=key):
                rows = self.read_rows()
                rows[0][key] = "CHANGED"
                self.assert_blocked(self.call(decisions=self.write_rows(rows)))

    def test_missing_finding_id_blocks(self):
        self.assert_blocked(self.call(decisions=self.write_rows(self.read_rows()[1:])))

    def test_duplicate_finding_id_blocks(self):
        rows = self.read_rows()
        rows.append(rows[0].copy())
        self.assert_blocked(self.call(decisions=self.write_rows(rows)))

    def test_unknown_finding_id_blocks(self):
        rows = self.read_rows()
        rows[0]["finding_id"] = "I999"
        self.assert_blocked(self.call(decisions=self.write_rows(rows)))

    def test_csv_headers_must_match_fixed_contract(self):
        headers = rv.BOUND_COLS.copy()
        headers[0], headers[1] = headers[1], headers[0]
        self.assert_blocked(self.call(decisions=self.write_rows(self.read_rows(), headers)), code=3)

    def test_unprotected_csv_formula_like_text_is_rejected(self):
        for value in ("=1+1", "+SUM(1,2)", "-1+1", "@SUM(1)", " \t=HYPERLINK(\"example\")"):
            with self.subTest(value=value):
                rows = self.read_rows()
                rows[0]["決策理由"] = value
                self.assert_blocked(self.call(decisions=self.write_rows(rows)), code=3)

    def test_apostrophe_protected_formula_text_remains_literal(self):
        rows = self.read_rows()
        rows[0]["決策理由"] = "'=1+1"
        code, payload, out = self.call(decisions=self.write_rows(rows))
        self.assertEqual(code, 4)
        self.assertEqual(rv.read_csv(out / "checked-integrity-decisions-v11.csv")[0]["決策理由"], "'=1+1")
        self.assert_no_certification(payload)

    def test_source_formula_like_text_is_protected_without_modifying_report(self):
        report = self.modified_report(lambda d: d["findings"][0].update(reason="=模擬原文文字"), rehash=True)
        original = report.read_bytes()
        code, _, out = self.call("prepare", report=report)
        self.assertEqual(code, 0)
        self.assertEqual(rv.read_csv(out / "integrity-decisions-v11.csv")[0]["程式發現"], "'=模擬原文文字")
        self.assertEqual(report.read_bytes(), original)

    def test_xlsx_inline_and_shared_strings_round_trip(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), shared=shared)
                self.assertEqual(rv.read_xlsx(path), self.read_rows())
                code, payload, _ = self.call(decisions=path)
                self.assertEqual(code, 4)
                self.assertEqual(payload["matched_rows"], 8)

    def test_xlsx_completed_records_still_not_verified(self):
        path = make_xlsx(self.next_path(".xlsx"), self.complete_rows(), shared=True)
        code, payload, _ = self.call(decisions=path)
        self.assertEqual(code, 0)
        self.assert_no_certification(payload)

    def test_xlsx_formula_is_rejected_even_with_plausible_cached_value(self):
        for cell in ("L6", "Z6"):
            with self.subTest(cell=cell):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), overrides={cell: ("formula", '"已填覆核紀錄"')})
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_formula_in_title_or_outside_table_is_also_rejected(self):
        for cell in ("C1", "AB6"):
            with self.subTest(cell=cell):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), extras=[(cell, "formula", "1+1")])
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_other_sheet_formula_is_not_imported_or_evaluated(self):
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), other_formula=True)
        code, payload, _ = self.call(decisions=path)
        self.assertEqual(code, 4)
        self.assertEqual(payload["input_decision_rows"], 8)

    def test_xlsx_numeric_boolean_date_and_error_cells_are_rejected(self):
        for kind, value in (("n", "123"), ("n", "46000"), ("b", "1"), ("e", "#VALUE!"), ("d", "2026-12-16")):
            with self.subTest(kind=kind, value=value):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), overrides={"L6": (kind, value)})
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_duplicate_cell_is_rejected(self):
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), extras=[("B6", "inline", "H01")])
        self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_table_merges_are_rejected_but_title_merges_allowed(self):
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), merged="B6:C6")
        self.assert_blocked(self.call(decisions=path), code=3)
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), merged="B2:F2")
        self.assertEqual(self.call(decisions=path)[0], 4)

    def test_xlsx_fixed_sheet_and_header_required(self):
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), sheet_name="其他表")
        self.assert_blocked(self.call(decisions=path), code=3)
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), overrides={"B5": ("inline", "changed")})
        self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_data_outside_table_is_rejected(self):
        for ref in ("A6", "AB6", "B10006"):
            with self.subTest(ref=ref):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), extras=[(ref, "inline", "unexpected")])
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_external_and_traversal_relationships_are_rejected(self):
        for target, external in (("https://example.invalid/sheet.xml", True), ("../sheet1.xml", False), ("worksheets\\sheet1.xml", False)):
            with self.subTest(target=target):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), target=target, external=external)
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_invalid_shared_string_index_is_rejected(self):
        path = make_xlsx(self.next_path(".xlsx"), self.read_rows(), overrides={"L6": ("s", "999999")})
        self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_duplicate_archive_members_or_traversal_are_rejected(self):
        for name in ("xl/workbook.xml", "../untrusted.xml"):
            with self.subTest(name=name):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows())
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    with zipfile.ZipFile(path, "a") as archive:
                        archive.writestr(name, "unexpected")
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_xlsx_dtd_and_utf16_entity_declarations_are_rejected(self):
        for encoding in ("utf-8", "utf-16"):
            with self.subTest(encoding=encoding):
                path = make_xlsx(self.next_path(".xlsx"), self.read_rows())
                raw = ('<!DOCTYPE workbook [<!ENTITY x "unsafe">]><workbook xmlns="' + S + '"/>').encode(encoding)
                rewrite_zip(path, "xl/workbook.xml", raw)
                self.assert_blocked(self.call(decisions=path), code=3)

    def test_not_an_xlsx_archive_fails_closed(self):
        path = self.next_path(".xlsx")
        path.write_text("not a zip", encoding="utf-8")
        self.assert_blocked(self.call(decisions=path), code=3)

    def test_existing_output_directory_is_never_reused_or_modified(self):
        out = self.next_path()
        out.mkdir()
        sentinel = out / "original.txt"
        sentinel.write_bytes(b"unchanged")
        self.assert_blocked(self.call(out=out), code=3)
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        self.assertEqual(list(out.iterdir()), [sentinel])

    def test_output_cannot_replace_input_file_or_parent(self):
        for path in (self.manuscript, self.temp):
            with self.subTest(path=path):
                self.assert_blocked(self.call(out=path), code=3)
        for path, raw in self.sources_before.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_input_symlink_and_symlink_parent_are_rejected(self):
        if not hasattr(os, "symlink"):
            self.skipTest("platform does not support symlink")
        linked = self.next_path(".txt")
        try:
            linked.symlink_to(self.manuscript)
            parent = self.next_path()
            parent.symlink_to(self.temp, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assert_blocked(self.call(manuscript=linked), code=3)
        self.assert_blocked(self.call(manuscript=parent / self.manuscript.name), code=3)

    def test_output_symlink_or_symlink_parent_is_rejected(self):
        if not hasattr(os, "symlink"):
            self.skipTest("platform does not support symlink")
        linked = self.next_path()
        try:
            linked.symlink_to(self.temp, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assert_blocked(self.call(out=linked), code=3)
        self.assert_blocked(self.call(out=linked / "new-child"), code=3)

    def test_same_file_cannot_serve_two_input_roles(self):
        self.assert_blocked(self.call(ledger=self.report), code=3)

    def test_whole_bundle_is_portable_to_new_directory(self):
        moved = self.next_path()
        moved.mkdir()
        for path in (self.report, self.manuscript, self.ledger):
            shutil.copyfile(path, moved / path.name)
        shutil.copytree(self.prepared, moved / "handoff")
        code, payload, _ = self.call(report=moved / self.report.name, manuscript=moved / self.manuscript.name,
                                     ledger=moved / self.ledger.name,
                                     binding=moved / "handoff" / self.binding.name,
                                     decisions=moved / "handoff" / self.decisions.name)
        self.assertEqual(code, 4)
        self.assertEqual(payload["matched_rows"], 8)

    def test_input_change_during_processing_leaves_no_completion_artifact(self):
        original = rv.check_decisions

        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            self.manuscript.write_text("processing mutation", encoding="utf-8")
            return result

        with mock.patch.object(rv, "check_decisions", side_effect=mutate):
            # End-of-processing check records BLOCKED; final publication also
            # rejects changing inputs, so no completion directory remains.
            code, payload, out = self.call()
        self.assertEqual(code, 3)
        self.assertIsNone(payload)
        self.assertFalse(out.exists())

    def test_input_change_during_staging_removes_output(self):
        original = Path.read_bytes
        changed = False

        def mutate(path):
            nonlocal changed
            raw = original(path)
            if path.parent.name.startswith(".integrity-handoff-") and not changed:
                changed = True
                self.ledger.write_text('{"changed":true}', encoding="utf-8")
            return raw

        with mock.patch.object(Path, "read_bytes", mutate):
            code, payload, out = self.call()
        self.assertTrue(changed)
        self.assertEqual(code, 3)
        self.assertIsNone(payload)
        self.assertFalse(out.exists())

    def test_input_change_while_receipt_is_written_is_rechecked(self):
        original = Path.read_bytes

        def mutate(path):
            raw = original(path)
            if path.name == "integrity-reconciliation-v11.json" and path.parent.name.startswith(".integrity-handoff-"):
                self.report.write_bytes(self.report.read_bytes() + b"\n")
            return raw

        with mock.patch.object(Path, "read_bytes", mutate):
            code, payload, out = self.call()
        self.assertEqual(code, 3)
        self.assertIsNone(payload)
        self.assertFalse(out.exists())

    def test_portable_exclusive_write_fallback_preserves_guards(self):
        with mock.patch.object(os, "supports_dir_fd", set()):
            code, payload, _ = self.call()
        self.assertEqual(code, 4)
        self.assert_no_certification(payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
