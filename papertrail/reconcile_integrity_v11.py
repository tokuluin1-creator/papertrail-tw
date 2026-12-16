#!/usr/bin/env python3
"""Bind v11 integrity findings to human records without certifying their truth.

Only Python 3.10+ standard-library modules are required.  ``prepare`` creates a
new all-pending table; ``validate`` reads CSV or the ``人工決策`` XLSX sheet.  The
XLSX table starts at B5, so B2/B3 may contain the visible title and sheet name.
No formula is evaluated, no source file is changed, and nothing is sent online.

Exit codes: 0 prepared / records complete (not verified); 4 structurally valid
but human work remains; 2 binding, identity or record error; 3 unreadable input
or invalid command.  Full record fields are a reporting condition, not proof of
original-text reading, author identity, independent review or submission fit.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import date, datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import stat
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile


IMMUTABLE_COLS = [
    "finding_id", "稿件版本", "問題定位", "程式發現", "建議回查", "binding_id",
    "report_sha256", "finding_sha256", "manuscript_sha256", "ledger_sha256",
]
EDITABLE_COLS = [
    "決策", "決策理由", "查閱程度", "支持程度", "問題判定", "影響程度", "處理優先序",
    "修正或補證方向", "原文定位", "原文摘錄與語境", "審查人", "覆核日期", "複查結果",
    "未解事項", "完成狀態", "修訂稿版本與位置",
]
BOUND_COLS = IMMUTABLE_COLS + EDITABLE_COLS
XLSX_SHEET = "人工決策"
XLSX_HEADER_ROW = 5
XLSX_START_COL = 2
BINDING_SCHEMA = "papertrail-integrity-binding-v11"
REPORT_MODE = "OFFLINE_TRIAGE_MANUAL_PENDING"
MAX_ROWS = 10000
MAX_CELL_CHARS = 32767
MAX_FILE_BYTES = 50_000_000
MAX_ZIP_ENTRIES = 4000
HASH = re.compile(r"[0-9a-f]{64}")
ENUMS = {
    "決策": {"接受", "部分接受", "不接受", "待查"},
    "查閱程度": {"已核原文相關頁段", "僅核摘要", "僅核書目", "尚未核實", "不適用"},
    "支持程度": {"直接支持", "部分支持", "背景用途", "無法支持", "尚待核實", "不適用"},
    "問題判定": {"已確認", "待查證", "資料不足", "不適用"},
    "影響程度": {"核心證據或主要結論", "研究可追溯性", "局部表述", "待判定", "不適用"},
    "處理優先序": {"P1", "P2", "P3", "待判定", "不適用"},
    "完成狀態": {"待人工覆核", "已填覆核紀錄"},
}
NS = {
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "p": "http://schemas.openxmlformats.org/package/2006/relationships",
}
PENDING_TEXT = {"", "待查", "待補", "待填", "未填", "待核", "未核", "待確認", "待補充", "尚待核實",
                "不適用", "n/a", "na", "none", "null", "nan", "tbd", "todo", "無", "無資料", "-", "—"}


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def fingerprint(finding: dict) -> str:
    """Hash the complete finding except its self-referential digest field."""
    return digest(canonical({k: v for k, v in finding.items() if k != "finding_sha256"}))


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 存在重複欄名：" + key)
        result[key] = value
    return result


def load_json(raw: bytes):
    def bad_constant(value):
        raise ValueError("JSON 不接受非有限數字：" + value)
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object,
                      parse_constant=bad_constant)


def is_hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def safe_cell(value: str) -> str:
    """CSV/XLSX exports remain inert even when quoted source text starts '='."""
    if not isinstance(value, str):
        raise ValueError("表格欄位須為文字")
    if "\x00" in value or len(value) > MAX_CELL_CHARS:
        raise ValueError("表格欄位含 NUL 或超出 Excel 文字長度上限")
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def substantive(value: str) -> bool:
    return value.strip().casefold() not in PENDING_TEXT


def _safe_path(path: Path, *, must_exist=False) -> Path:
    """Check the user-supplied path before resolve can hide symlink components."""
    raw = Path(os.path.abspath(os.fspath(path)))
    for piece in (raw, *raw.parents):
        if piece.is_symlink():
            raise ValueError("不可透過符號連結讀寫：" + str(piece))
    if must_exist:
        try:
            mode = raw.stat().st_mode
        except OSError as exc:
            raise ValueError("必要輸入不存在或無法讀取：" + str(raw)) from exc
        if not stat.S_ISREG(mode):
            raise ValueError("輸入必須為一般檔案：" + str(raw))
    return raw


def _read_snapshot(path: Path) -> bytes:
    path = _safe_path(path, must_exist=True)
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("輸入超過 50 MB：" + path.name)
    # A final-component symlink appearing during a read is refused where supported.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        raw = handle.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("輸入超過 50 MB：" + path.name)
    return raw


def validate_report(data: dict) -> dict:
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 11:
        raise ValueError("只接受 schema_version 為整數 11 的專項報告")
    if data.get("mode") != REPORT_MODE:
        raise ValueError("不是 v11 離線專項初篩報告")
    if not isinstance(data.get("manuscript_version"), str) or not data["manuscript_version"].strip():
        raise ValueError("報告缺少稿件版本")
    hashes = data.get("hashes")
    if not isinstance(hashes, dict) or set(hashes) != {"manuscript", "ledger"} or any(not is_hash(v) for v in hashes.values()):
        raise ValueError("報告須有稿件及清冊的有效 SHA256")
    findings = data.get("findings")
    if not isinstance(findings, list) or not 7 <= len(findings) <= MAX_ROWS:
        raise ValueError("報告須保留七項人工關卡，總列數不得超過 10,000")
    seen = set()
    gates = set()
    required_text = ("code", "location", "reason", "action", "state", "priority", "review_kind", "human_status", "impact")
    for f in findings:
        if not isinstance(f, dict):
            raise ValueError("報告發現須為物件")
        fid = f.get("id")
        if not isinstance(fid, str) or not re.fullmatch(r"(?:I[0-9]{3,}|H0[1-7])", fid) or int(fid[1:]) == 0:
            raise ValueError("報告問題 ID 格式錯誤")
        if fid in seen:
            raise ValueError("報告問題 ID 重複：" + fid)
        seen.add(fid)
        if type(f.get("axis")) is not int or f["axis"] not in range(1, 8):
            raise ValueError("審查面向須為 1 至 7 的整數：" + fid)
        if any(not isinstance(f.get(k), str) or not f[k].strip() for k in required_text):
            raise ValueError("報告缺少必要的問題文字：" + fid)
        if any(not isinstance(f.get(k), str) for k in ("excerpt", "claim_id")):
            raise ValueError("報告摘錄及主張識別須為文字：" + fid)
        ids = f.get("source_ids")
        if not isinstance(ids, list) or any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != len(ids):
            raise ValueError("報告來源識別陣列錯誤：" + fid)
        if f["human_status"] != "待人工覆核":
            raise ValueError("初篩報告不得預先認證人工覆核：" + fid)
        if not is_hash(f.get("finding_sha256")) or f["finding_sha256"] != fingerprint(f):
            raise ValueError("問題內容摘要與報告不符：" + fid)
        if fid.startswith("H"):
            if f["code"] != "HUMAN_GATE" or f["axis"] != int(fid[1:]):
                raise ValueError("人工關卡與面向不符：" + fid)
            gates.add(fid)
        elif f["code"] == "HUMAN_GATE":
            raise ValueError("人工關卡必須使用 H01 至 H07")
    if gates != {f"H{i:02}" for i in range(1, 8)}:
        raise ValueError("報告遺失七項人工覆核關卡")
    return data


def load_report(path: Path):
    raw = _read_snapshot(path)
    return validate_report(load_json(raw)), raw


def check_inputs(report, manuscript_raw: bytes, ledger_raw: bytes):
    checks = [{"kind": kind, "expected": report["hashes"][kind], "actual": digest(raw),
               "same": digest(raw) == report["hashes"][kind]}
              for kind, raw in (("manuscript", manuscript_raw), ("ledger", ledger_raw))]
    errors = [x["kind"] + " 的 SHA256 與當次報告不同" for x in checks if not x["same"]]
    ledger = load_json(ledger_raw)
    if not isinstance(ledger, dict) or type(ledger.get("schema_version")) is not int or ledger["schema_version"] not in {10, 11}:
        errors.append("來源清冊不是支援的 schema_version 10 或 11")
    elif ledger.get("manuscript_version") != report["manuscript_version"]:
        errors.append("來源清冊的稿件版本與報告不同")
    return checks, errors


def new_binding(report: dict, raw: bytes) -> dict:
    return {
        "schema_version": BINDING_SCHEMA, "binding_id": str(uuid.uuid4()),
        "report_sha256": digest(raw), "manuscript_version": report["manuscript_version"],
        "input_sha256": dict(report["hashes"]),
        "finding_sha256": {f["id"]: fingerprint(f) for f in report["findings"]},
        "decision_columns": BOUND_COLS.copy(), "xlsx_sheet": XLSX_SHEET,
        "xlsx_header_row": XLSX_HEADER_ROW, "xlsx_start_col": XLSX_START_COL,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "human_review_completed": False, "record_complete_is_not_verification": True,
        "note": "摘要碼是內容版本比對，非身分簽章；欄位齊備不認證原文支持或投稿就緒。",
    }


def blank_rows(report: dict, binding: dict) -> list[dict[str, str]]:
    """Return fixed-order, formula-safe string rows for either CSV or XLSX."""
    rows = []
    for f in report["findings"]:
        row = dict.fromkeys(BOUND_COLS, "")
        row.update({
            "finding_id": f["id"], "稿件版本": report["manuscript_version"],
            "問題定位": f["location"], "程式發現": f["reason"], "建議回查": f["action"],
            "binding_id": binding["binding_id"], "report_sha256": binding["report_sha256"],
            "finding_sha256": fingerprint(f), "manuscript_sha256": report["hashes"]["manuscript"],
            "ledger_sha256": report["hashes"]["ledger"], "決策": "待查", "查閱程度": "尚未核實",
            "支持程度": "尚待核實", "問題判定": "待查證", "影響程度": "待判定",
            "處理優先序": f["priority"] if f["priority"] in ENUMS["處理優先序"] else "待判定",
            "完成狀態": "待人工覆核",
        })
        rows.append({key: safe_cell(row[key]) for key in BOUND_COLS})
    return rows


def check_binding(report: dict, raw: bytes, binding) -> list[str]:
    if not isinstance(binding, dict) or binding.get("schema_version") != BINDING_SCHEMA:
        return ["不是 v11 專項決策綁定紀錄"]
    errors = []
    try:
        uid = uuid.UUID(binding["binding_id"])
        if str(uid) != binding["binding_id"] or uid.version != 4:
            raise ValueError()
    except (ValueError, KeyError, AttributeError, TypeError):
        errors.append("binding_id 格式不符")
    expected = {
        "report_sha256": digest(raw), "manuscript_version": report["manuscript_version"],
        "input_sha256": report["hashes"],
        "finding_sha256": {f["id"]: fingerprint(f) for f in report["findings"]},
        "decision_columns": BOUND_COLS, "xlsx_sheet": XLSX_SHEET,
        "xlsx_header_row": XLSX_HEADER_ROW, "xlsx_start_col": XLSX_START_COL,
        "human_review_completed": False, "record_complete_is_not_verification": True,
    }
    for key, value in expected.items():
        if binding.get(key) != value or type(binding.get(key)) is not type(value):
            errors.append("綁定紀錄與指定報告／欄位契約不符：" + key)
    return errors


def rows_from_matrix(matrix):
    if not isinstance(matrix, list) or not matrix or matrix[0] != BOUND_COLS:
        raise ValueError("決策表須保留 v11 的 26 個欄名及順序")
    if len(matrix) > MAX_ROWS + 1:
        raise ValueError("決策表超過 10,000 列")
    rows = []
    for number, values in enumerate(matrix[1:], 2):
        if not isinstance(values, list) or len(values) != len(BOUND_COLS):
            raise ValueError(f"決策表第 {number} 列欄位數不符")
        if any(not isinstance(v, str) for v in values):
            raise ValueError("決策表只接受文字欄位")
        if not any(v.strip() for v in values):
            continue
        for v in values:
            if safe_cell(v) != v:
                raise ValueError(f"決策表第 {number} 列含公式樣式文字，請先加單引號作純文字")
        rows.append(dict(zip(BOUND_COLS, values)))
    return rows


def read_csv_bytes(raw: bytes):
    return rows_from_matrix(list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)))


def read_csv(path: Path):
    return read_csv_bytes(_read_snapshot(path))


def _xml(archive, name):
    raw = archive.read(name)
    if b"\x00" in raw or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("XLSX XML 須為不含 NUL、DTD 或外部實體的文字")
    return ET.fromstring(raw)


def _coordinates(value):
    m = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", value)
    if not m:
        raise ValueError("XLSX 儲存格位址不合規：" + value)
    col = 0
    for char in m[1]:
        col = col * 26 + ord(char) - 64
    row = int(m[2])
    if col > 16384 or row > 1048576:
        raise ValueError("XLSX 儲存格超出 Excel 範圍：" + value)
    return row, col


def read_xlsx_bytes(raw: bytes):
    """Read the B5 human table; other sheets are not considered human decisions."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        names = [m.filename for m in members]
        if len(names) != len(set(names)) or len(names) > MAX_ZIP_ENTRIES:
            raise ValueError("XLSX 有重複或過多壓縮項目")
        if sum(m.file_size for m in members) > MAX_FILE_BYTES:
            raise ValueError("XLSX 超過 50 MB 解壓縮上限")
        if any(n.startswith("/") or "\\" in n or ".." in n.split("/") for n in names):
            raise ValueError("XLSX 內部路徑不合規")
        workbook = _xml(archive, "xl/workbook.xml")
        sheets = [s for s in workbook.findall("s:sheets/s:sheet", NS) if s.attrib.get("name") == XLSX_SHEET]
        if len(sheets) != 1:
            raise ValueError("XLSX 須恰有一張「人工決策」工作表")
        rid = sheets[0].attrib.get("{" + NS["r"] + "}id")
        rels = _xml(archive, "xl/_rels/workbook.xml.rels")
        links = [r for r in rels if r.attrib.get("Id") == rid]
        if (len(links) != 1 or links[0].attrib.get("TargetMode") == "External"
                or links[0].attrib.get("Type") != NS["r"] + "/worksheet"):
            raise ValueError("人工決策工作表關聯不合規")
        target = links[0].attrib.get("Target", "")
        if "\\" in target or ".." in target.split("/") or ":" in target:
            raise ValueError("人工決策工作表目標路徑不合規")
        member = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
        if not re.fullmatch(r"xl/worksheets/[^/]+\.xml", member):
            raise ValueError("人工決策工作表路徑不合規")
        strings = []
        if "xl/sharedStrings.xml" in names:
            strings = ["".join(t.text or "" for t in si.iter("{" + NS["s"] + "}t"))
                       for si in _xml(archive, "xl/sharedStrings.xml")]
        sheet = _xml(archive, member)
        if sheet.findall(".//s:f", NS):
            raise ValueError("人工決策工作表不可含公式；不讀取公式快取作覆核紀錄")
        last_col = XLSX_START_COL + len(BOUND_COLS) - 1
        for merged in sheet.findall("s:mergeCells/s:mergeCell", NS):
            ends = merged.attrib.get("ref", "").split(":")
            if len(ends) != 2:
                raise ValueError("XLSX 合併範圍不合規")
            (r1, c1), (r2, c2) = map(_coordinates, ends)
            if r2 >= XLSX_HEADER_ROW and c1 <= last_col and c2 >= XLSX_START_COL:
                raise ValueError("人工決策表格不可使用合併儲存格")
        values, occupied = {}, set()
        for cell in sheet.findall("s:sheetData/s:row/s:c", NS):
            ref = cell.attrib.get("r", "")
            row, col = _coordinates(ref)
            if (row, col) in occupied:
                raise ValueError("XLSX 有重複儲存格：" + ref)
            occupied.add((row, col))
            kind = cell.attrib.get("t")
            value = cell.findtext("s:v", default="", namespaces=NS)
            if kind == "s":
                try:
                    if not re.fullmatch(r"[0-9]+", value):
                        raise ValueError()
                    value = strings[int(value)]
                except (ValueError, IndexError):
                    raise ValueError("XLSX 共用文字索引不合規：" + ref) from None
            elif kind == "inlineStr":
                value = "".join(t.text or "" for t in cell.findall(".//s:t", NS))
            elif kind == "e":
                raise ValueError("人工決策頁含 Excel 錯誤：" + ref)
            elif kind not in (None, "n", "str") or (value and kind != "str"):
                raise ValueError("人工決策欄位須為文字，不接受數值、日期序號或布林值：" + ref)
            safe_cell(value)  # validates NUL and maximum text length
            if row < XLSX_HEADER_ROW or not value:
                continue
            if not XLSX_START_COL <= col <= last_col or row > XLSX_HEADER_ROW + MAX_ROWS:
                raise ValueError("人工決策頁資料超出 B5:AA10005 的固定範圍：" + ref)
            values[row, col] = value
        last = max((row for row, _ in values), default=0)
        matrix = [[values.get((row, col), "") for col in range(XLSX_START_COL, last_col + 1)]
                  for row in range(XLSX_HEADER_ROW, last + 1)]
        return rows_from_matrix(matrix)


def read_xlsx(path: Path):
    return read_xlsx_bytes(_read_snapshot(path))


def check_record(row: dict[str, str], finding: dict):
    """Return incomplete fields separately from identity/format errors."""
    errors = []
    pending = []
    for key, allowed in ENUMS.items():
        if row[key] not in allowed:
            errors.append("無效的 " + key)
    if errors:
        return errors, ["資料欄位格式未通過"]
    if row["完成狀態"] != "已填覆核紀錄":
        pending.append("尚未登錄覆核紀錄完成")
    if row["決策"] == "待查":
        pending.append("作者決策待查")
    if not substantive(row["決策理由"]):
        pending.append("缺少具體決策理由")
    for key in ("修正或補證方向", "原文定位", "原文摘錄與語境", "審查人", "複查結果"):
        if not substantive(row[key]):
            pending.append("缺少 " + key)
    if row["查閱程度"] == "尚未核實":
        pending.append("來源查閱程度尚未核實")
    if row["支持程度"] == "尚待核實":
        pending.append("引文支持程度尚待核實")
    if row["問題判定"] in {"待查證", "資料不足"}:
        pending.append("問題判定仍待查證或資料不足")
    if row["影響程度"] == "待判定" or row["處理優先序"] == "待判定":
        pending.append("影響或優先序仍待判定")
    if any(row[k] == "不適用" for k in ("查閱程度", "支持程度", "影響程度", "處理優先序")) and row["問題判定"] != "不適用":
        pending.append("查閱、支持、影響或優先序不適用須有不適用判定及具體依據")
    if row["問題判定"] == "不適用":
        if not substantive(row["決策理由"]):
            pending.append("不適用缺少理由")
        if not substantive(row["原文定位"]) or not substantive(row["原文摘錄與語境"]):
            pending.append("不適用仍須提供稿件或研究設計的定位及說明")
    elif (finding["axis"] in {2, 4, 7} or row["支持程度"] == "直接支持") and row["查閱程度"] != "已核原文相關頁段":
        pending.append("支持、獨立性或推論判定尚缺相關原文頁段核讀登錄")
    if row["支持程度"] == "直接支持" and row["問題判定"] == "不適用":
        pending.append("直接支持與不適用判定互相矛盾")
    if row["決策"] in {"接受", "部分接受"} and not substantive(row["修訂稿版本與位置"]):
        pending.append("接受修正尚缺另存修訂稿版本與位置")
    if row["未解事項"] not in {"無", "無未解事項"}:
        pending.append("未解事項尚未明確清空或仍有缺件")
    value = row["覆核日期"]
    if not value:
        pending.append("缺少覆核日期")
    else:
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                raise ValueError()
            date.fromisoformat(value)
        except ValueError:
            errors.append("覆核日期須為有效 YYYY-MM-DD；不猜填日期")
    return errors, list(dict.fromkeys(pending))


def check_decisions(report, raw, binding, rows):
    expected = {r["finding_id"]: r for r in blank_rows(report, binding)}
    findings = {f["id"]: f for f in report["findings"]}
    if not isinstance(rows, list) or any(not isinstance(r, dict) or set(r) != set(BOUND_COLS) or any(not isinstance(v, str) for v in r.values()) for r in rows):
        raise ValueError("決策資料列不符合固定文字欄位契約")
    counts = Counter(row["finding_id"] for row in rows)
    unknown = sorted(set(counts) - set(expected))
    missing = sorted(set(expected) - set(counts))
    duplicates = sorted(fid for fid, n in counts.items() if n != 1)
    errors = []
    for label, ids in (("未知問題 ID", unknown), ("缺少問題 ID", missing), ("重複問題 ID", duplicates)):
        if ids:
            errors.append(label + "：" + ", ".join(ids))
    matched = 0
    results = []
    for row in rows:
        fid = row["finding_id"]
        if fid not in expected or counts[fid] != 1:
            continue
        identity_errors = [key + " 與指定報告或綁定紀錄不同" for key in IMMUTABLE_COLS if row[key] != expected[fid][key]]
        for key, value in row.items():
            if safe_cell(value) != value:
                identity_errors.append(key + " 含未保護的公式樣式文字")
        record_errors, pending = check_record(row, findings[fid])
        errors.extend(fid + "：" + e for e in identity_errors + record_errors)
        identity_ok = not identity_errors
        if identity_ok:
            matched += 1
        complete = not identity_errors and not record_errors and not pending
        results.append({"finding_id": fid, "identity_matches": identity_ok,
                        "status": "BLOCKED" if identity_errors or record_errors else
                                  "MANUAL_PENDING" if pending else "RECORD_COMPLETE_NOT_VERIFIED",
                        "record_fields_complete": complete, "pending_reasons": pending,
                        "format_errors": record_errors})
    return {"errors": errors, "matched_rows": matched, "missing_ids": missing,
            "unknown_ids": unknown, "duplicate_ids": duplicates,
            "complete_records": sum(r["record_fields_complete"] for r in results),
            "pending_count": len(expected) - sum(r["record_fields_complete"] for r in results),
            "row_results": results}


def _csv_bytes(rows):
    handle = io.StringIO(newline="")
    writer = csv.DictWriter(handle, fieldnames=BOUND_COLS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: safe_cell(row[k]) for k in BOUND_COLS})
    return handle.getvalue().encode("utf-8-sig")


def _json_bytes(payload):
    return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def protect_output(out: Path, inputs):
    out = _safe_path(out)
    if out.exists() or out.is_symlink():
        raise ValueError("輸出位置已存在；請指定全新資料夾")
    for source in inputs:
        if source == out or source.is_relative_to(out):
            raise ValueError("輸出資料夾不得包含或取代任何輸入")
    return out


def _publish(out: Path, files: dict[str, bytes], verify_inputs=None):
    """Stage bytes, reserve an absent output directory, then exclusive-write.

    An already-existing output is never replaced.  A failed publication removes
    only files created by this invocation and never reuses a partial run folder.
    The validation receipt is published last.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    _safe_path(out.parent)
    staging = Path(tempfile.mkdtemp(prefix=".integrity-handoff-", dir=out.parent))
    created = []
    fd = None
    out_stat = None
    try:
        for name, raw in files.items():
            with (staging / name).open("xb") as handle:
                handle.write(raw)
        if verify_inputs is not None:
            verify_inputs()
        out.mkdir(exist_ok=False)
        out_stat = out.stat()
        # Use a directory descriptor when the platform provides it.  The
        # fallback retains exclusive creates and checks directory identity.
        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
            fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
            if (os.fstat(fd).st_dev, os.fstat(fd).st_ino) != (out_stat.st_dev, out_stat.st_ino):
                raise ValueError("輸出目錄在發布期間變動")
        for name in files:
            if name == "integrity-reconciliation-v11.json" and verify_inputs is not None:
                verify_inputs()
            if fd is not None:
                target_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=fd)
                created.append(name)
                with os.fdopen(target_fd, "wb") as handle:
                    handle.write((staging / name).read_bytes())
            else:
                _safe_path(out)
                current = out.stat()
                if (current.st_dev, current.st_ino) != (out_stat.st_dev, out_stat.st_ino):
                    raise ValueError("輸出目錄在發布期間變動")
                with (out / name).open("xb") as handle:
                    created.append(name)
                    handle.write((staging / name).read_bytes())
        if verify_inputs is not None:
            verify_inputs()
    except BaseException:
        if fd is not None:
            for name in created:
                try:
                    os.unlink(name, dir_fd=fd)
                except OSError:
                    pass
        if out_stat is not None and not out.is_symlink():
            try:
                current = out.stat()
                if (current.st_dev, current.st_ino) == (out_stat.st_dev, out_stat.st_ino):
                    if fd is None:
                        for name in created:
                            (out / name).unlink(missing_ok=True)
                    out.rmdir()
            except OSError:
                pass
        raise
    finally:
        if fd is not None:
            os.close(fd)
        shutil.rmtree(staging)


def run(args, *, quiet=False):
    if args.mode not in {"prepare", "validate"}:
        raise ValueError("未知作業模式")
    paths = {"report": _safe_path(Path(args.report)), "manuscript": _safe_path(Path(args.manuscript)),
             "ledger": _safe_path(Path(args.ledger))}
    if args.mode == "validate":
        paths.update({"binding": _safe_path(Path(args.binding)), "decisions": _safe_path(Path(args.decisions))})
    if len(set(paths.values())) != len(paths):
        raise ValueError("稿件、清冊、報告與決策檔不得混用同一檔案")
    out = protect_output(Path(args.out), paths.values())
    raw = {key: _read_snapshot(path) for key, path in paths.items()}
    report = validate_report(load_json(raw["report"]))
    checks, errors = check_inputs(report, raw["manuscript"], raw["ledger"])
    payload = {
        "tool_version": "v11", "mode": args.mode, "source_report_sha256": digest(raw["report"]),
        "manuscript_version": report["manuscript_version"], "expected_findings": len(report["findings"]),
        "input_checks": checks, "source_files_sha256": {key: digest(value) for key, value in raw.items()},
        "human_review_completed": False, "independent_reviewer_verified": False,
        "citation_semantic_support_verified": False, "auto_adopted_changes": False,
        "publication_ready": False, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "note": "紀錄完整性僅檢查欄位與版本；核讀、判定及審查人均為登錄，工具沒有獨立查證。",
    }
    files = {}
    if args.mode == "prepare":
        if not errors:
            binding = new_binding(report, raw["report"])
            rows = blank_rows(report, binding)
            files.update({"integrity-review-snapshot.json": raw["report"],
                          "integrity-binding-v11.json": _json_bytes(binding),
                          "integrity-decisions-v11.csv": _csv_bytes(rows)})
            payload.update(binding_id=binding["binding_id"], generated_rows=len(rows),
                           complete_records=0, pending_count=len(rows))
        payload["status"] = "BLOCKED" if errors else "PREPARED_MANUAL_PENDING"
        code = 2 if errors else 0
    else:
        binding = load_json(raw["binding"])
        binding_errors = check_binding(report, raw["report"], binding)
        errors.extend(binding_errors)
        suffix = paths["decisions"].suffix.lower()
        if suffix not in {".csv", ".xlsx"}:
            raise ValueError("決策檔只接受 .csv 或 .xlsx")
        rows = read_xlsx_bytes(raw["decisions"]) if suffix == ".xlsx" else read_csv_bytes(raw["decisions"])
        payload["input_decision_rows"] = len(rows)
        if not errors:
            result = check_decisions(report, raw["report"], binding, rows)
            errors.extend(result.pop("errors"))
            payload.update(result)
        else:
            payload.update(matched_rows=0, complete_records=0, pending_count=None, row_results=[])
        if errors:
            payload.update(status="BLOCKED", trusted_row_count=0)
            code = 2
        else:
            payload["trusted_row_count"] = payload["matched_rows"]
            pending = payload["pending_count"]
            payload["status"] = "STRUCTURE_VALID_MANUAL_PENDING" if pending else "RECORDS_COMPLETE_NOT_VERIFIED"
            code = 4 if pending else 0
            files["checked-integrity-decisions-v11.csv"] = _csv_bytes(rows)
    for key, path in paths.items():
        if digest(_read_snapshot(path)) != digest(raw[key]):
            errors.append("執行期間輸入內容異動：" + key)
    if errors:
        payload.update(status="BLOCKED", trusted_row_count=0)
        code = 2
        files.clear()
    payload["errors"] = errors
    payload["exit_code"] = code
    # Last file is the completion receipt; no existing directory is reused.
    files["integrity-reconciliation-v11.json"] = _json_bytes(payload)
    def verify_sources():
        for key, path in paths.items():
            if digest(_read_snapshot(path)) != digest(raw[key]):
                raise ValueError("發布期間輸入內容異動，未留下完成檔：" + key)
    _publish(out, files, verify_sources)
    if not quiet:
        print(json.dumps({"status": payload["status"], "expected_findings": payload["expected_findings"],
                          "pending_count": payload.get("pending_count"), "complete_records": payload.get("complete_records", 0),
                          "errors": errors, "report": str(out / "integrity-reconciliation-v11.json")}, ensure_ascii=False))
    return code


def configure_parser(parser):
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("prepare", "validate"):
        sub = modes.add_parser(mode)
        for key in ("report", "manuscript", "ledger", "out"):
            sub.add_argument("--" + key, type=Path, required=True)
        if mode == "validate":
            sub.add_argument("--decisions", type=Path, required=True)
            sub.add_argument("--binding", type=Path, required=True)


def execute(args):
    try:
        return run(args)
    except (OSError, ValueError, KeyError, TypeError, csv.Error, zipfile.BadZipFile, ET.ParseError) as exc:
        print("稿證 v11 決策回匯：" + str(exc), file=sys.stderr)
        return 3


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    return execute(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
