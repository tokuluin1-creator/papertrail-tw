"""Offline seven-axis triage with explicit limits on temporal and source inference.

Input schemas 10 and 11 are accepted; every output is schema 11.  All source
metadata, reading status and support relations are declarations, not verified
facts.  The program has no network access, misconduct classifier or manuscript
editing function.  ``versions`` and ``used_*`` values are compared literally;
their units, semantics and correctness remain for a human with the originals.
"""

import argparse
import copy
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import tempfile
import unicodedata
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

AXES = {
    1: ("文獻真實性與書目正確性", "核出版原件、署名角色、題名、卷期頁、DOI與網址；存在性與核讀程度分記。"),
    2: ("正文與引文對應", "逐句核原文頁段、語境、限制及雙向引註；書目、摘要及自述核讀均不替代原文。"),
    3: ("資料時序與版本", "核事件、資料期間、版本、出版、檢索及稿件歷程；對照各版樣本、數值及結論。"),
    4: ("來源獨立性與重複計算", "比對轉載、版本、資料集與圖片的原始來源；文獻識別與證據獨立性分開核。"),
    5: ("分析架構與研究程序", "核概念、指標、文獻頁段、材料、編碼、反例及研究類型適用程序。"),
    6: ("研究缺口與貢獻", "核最直接相關研究、反例與新增貢獻；檢索不足不等於沒有研究。"),
    7: ("推論層級與全文一致性", "核雙語摘要、正文、圖表與結論；區分事實、意圖、反應、相關、因果及模擬。"),
}
READ = {"未核實", "僅核書目", "僅核摘要", "已核原文相關頁段"}
REL = {"直接支持", "部分支持", "背景用途", "無法支持", "尚待核實"}
LEVELS = {"背景", "觀察事實", "意圖推論", "事後觀察", "受眾反應", "相關關係", "因果效果", "模型輸出", "模擬結果", "人類決策", "政策意涵"}
POST = {"事後觀察", "受眾反應", "因果效果"}
SCOPES = {"pre_event", "context", "event", "post_event", "unspecified"}
KINDS = {"document", "dataset", "image", "webpage", "other"}
DATE_KEYS = ("publication_date", "retrieval_date", "data_start", "data_end", "version_date", "early_version_date", "reference_publication_date")
TIMELINE_KEYS = ("submitted", "accepted", "published", "review_date")
BIB_KEYS = ("title", "authors", "role", "year", "volume", "issue", "pages", "doi")
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_DOCUMENT_XML_BYTES = 16 * 1024 * 1024
DOI_RE = re.compile(r"10\.\d{4,9}/\S+")
HEX_RE = re.compile(r"[0-9a-f]{64}")


def sha(value):
    return hashlib.sha256(value).hexdigest()


def canon(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 重複鍵：" + key)
        result[key] = value
    return result


def read_json(raw):
    def reject_constant(value):
        raise ValueError("JSON 不接受非有限數值：" + value)
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=reject_constant)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("清冊不是可讀的 UTF-8 JSON") from exc


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def doi(value):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", str(value).strip(), flags=re.I).casefold()


def canonical_url(value):
    """Candidate URL identity; retain scheme, nondefault port and query order.

    Only an explicit allowlist of tracking parameters and fragments is removed.
    Equal URLs remain bibliographic candidates and never certify equal evidence.
    """
    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
            return ""
        port = parsed.port
        if ":" in host:
            host = "[" + host + "]"
        if port is not None and not (scheme == "https" and port == 443 or scheme == "http" and port == 80):
            host += ":" + str(port)
        query = urlencode([(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                           if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}])
        return scheme + "://" + host + (parsed.path or "/") + (("?" + query) if query else "")
    except (ValueError, TypeError, AttributeError):
        return ""


def idmap(rows, label):
    if not isinstance(rows, list):
        raise ValueError(label + " 必須為陣列")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]+", row["id"]) or row["id"] in result:
            raise ValueError(label + " ID 無效或重複")
        result[row["id"]] = row
    return result


def _string_fields(row, keys, label, nullable=False):
    for key in keys:
        if key in row and not (isinstance(row[key], str) or nullable and row[key] is None):
            raise ValueError(label + "." + key + " 須為文字" + ("或 null" if nullable else ""))


def _enum(row, key, values, label, default=None):
    value = row.get(key, default)
    if not isinstance(value, str) or value not in values:
        raise ValueError(label + "." + key + " 選項無效")


def _count(row, key, label):
    value = row.get(key)
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError(label + "." + key + " 須為非負整數或 null")


def _metrics(row, key, label):
    if key not in row:
        return
    value = row[key]
    if not isinstance(value, dict):
        raise ValueError(label + "." + key + " 須為指標名稱與數值的物件")
    for name, number in value.items():
        valid = number is None or isinstance(number, str) or type(number) in (int, float)
        if not nonempty(name) or not valid or type(number) is float and not math.isfinite(number):
            raise ValueError(label + "." + key + " 指標須有名稱且值為有限數值、文字或 null")


def _bibliography(row, label):
    _string_fields(row, ("title", "role", "doi", "pages"), label, nullable=True)
    authors = row.get("authors")
    if authors is not None and (not isinstance(authors, list) or any(not nonempty(a) for a in authors)):
        raise ValueError(label + ".authors 須為姓名文字陣列或 null")
    for key in ("year", "volume", "issue"):
        value = row.get(key)
        if value is not None and not (isinstance(value, str) or type(value) is int):
            raise ValueError(label + "." + key + " 須為文字、整數或 null")


def validate(data):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] not in (10, 11):
        raise ValueError("須為整數 schema_version=10 或 11；小數及布林值不接受")
    if not nonempty(data.get("manuscript_version")):
        raise ValueError("須登錄 manuscript_version")
    sources = idmap(data.get("sources"), "來源")
    claims = idmap(data.get("claims"), "主張")
    for key in ("timeline", "procedure"):
        if not isinstance(data.get(key, {}), dict):
            raise ValueError(key + " 須為物件")
    _string_fields(data.get("timeline", {}), TIMELINE_KEYS, "timeline", nullable=True)
    _string_fields(data.get("procedure", {}), ("method", "gap", "consistency", "counterevidence"), "procedure", nullable=True)
    for sid, row in sources.items():
        _string_fields(row, DATE_KEYS, sid, nullable=True)
        _string_fields(row, ("url", "origin_id", "study_id", "evidence_unit_id", "content_sha256", "locator", "version", "version_record", "original_locator", "conclusion"), sid)
        _bibliography(row, sid)
        _enum(row, "reading_status", READ, sid, "未核實")
        _enum(row, "source_kind", KINDS, sid, "document")
        if row.get("content_sha256") and not re.fullmatch(r"[a-fA-F0-9]{64}", row["content_sha256"]):
            raise ValueError(sid + ".content_sha256 格式錯誤")
        original = row.get("original_metadata", {})
        if not isinstance(original, dict):
            raise ValueError(sid + ".original_metadata 須為物件")
        _bibliography(original, sid + ".original_metadata")
        _count(row, "sample_size", sid)
        _metrics(row, "metrics", sid)
        versions = row.get("versions", [])
        if not isinstance(versions, list):
            raise ValueError(sid + ".versions 須為陣列")
        seen = set()
        for version in versions:
            if not isinstance(version, dict) or not nonempty(version.get("version")) or version["version"] in seen:
                raise ValueError(sid + ".versions 須有不重複的版本名稱")
            seen.add(version["version"])
            _string_fields(version, ("conclusion",), sid + ".versions")
            _string_fields(version, ("version_date",), sid + ".versions", nullable=True)
            _count(version, "sample_size", sid + ".versions")
            _metrics(version, "metrics", sid + ".versions")
    for cid, row in claims.items():
        if not nonempty(row.get("statement")) or not nonempty(row.get("locator")):
            raise ValueError(cid + " 缺主張文字或定位")
        _enum(row, "level", LEVELS, cid)
        _enum(row, "temporal_scope", SCOPES, cid, "unspecified")
        _string_fields(row, ("event_date",), cid, nullable=True)
        _count(row, "asserted_independent_count", cid)
        if not isinstance(row.get("sources"), list):
            raise ValueError(cid + ".sources 須為陣列")
        seen = set()
        for link in row["sources"]:
            if not isinstance(link, dict) or not isinstance(link.get("id"), str) or link["id"] not in sources or link["id"] in seen:
                raise ValueError(cid + " 存在未知或重複來源")
            seen.add(link["id"])
            _enum(link, "relation", REL, cid + "/" + link["id"])
            _string_fields(link, ("locator", "used_version", "used_conclusion"), cid)
            _count(link, "used_sample_size", cid)
            _metrics(link, "used_metrics", cid)
        if any(key in row for key in ("used_version", "used_sample_size", "used_metrics", "used_conclusion")):
            raise ValueError(cid + " 的 used_* 須逐筆填在 sources 連結，避免多來源版本誤配")
    # This also rejects non-JSON custom values and NaN hidden in unassessed fields.
    try:
        canon(data)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("清冊須為有限數值及 JSON 可序列化資料") from exc
    return sources, claims


class _Groups:
    def __init__(self, ids):
        self.parent = {sid: sid for sid in ids}

    def root(self, sid):
        while self.parent[sid] != sid:
            self.parent[sid] = self.parent[self.parent[sid]]
            sid = self.parent[sid]
        return sid

    def union(self, first, second):
        first, second = self.root(first), self.root(second)
        if first != second:
            self.parent[max(first, second)] = min(first, second)


def audit(data, text, hashes=None, coverage="僅傳入字串與登錄清冊；全文涵蓋未知"):
    sources, claims = validate(data)
    if not isinstance(text, str) or not isinstance(coverage, str):
        raise ValueError("text/coverage 須為文字")
    if hashes is not None and (not isinstance(hashes, dict) or any(k not in hashes or not isinstance(hashes[k], str) or not HEX_RE.fullmatch(hashes[k]) for k in ("manuscript", "ledger"))):
        raise ValueError("hashes 須含兩輸入的 64 位小寫 SHA256")
    issues, evidence, counts = [], [], []

    def flag(axis, code, location, reason, action, *, source_ids=(), claim_id="", priority="P2", state="待查證", excerpt="", observed="登錄欄位的規則結果；原件與語意未核實"):
        item = {"id": f"I{len(issues)+1:03}", "axis": axis, "code": code, "location": location,
                "claim_id": claim_id, "source_ids": list(source_ids), "excerpt": excerpt, "reason": reason,
                "action": action, "priority": priority, "state": state,
                "review_kind": "資料完整性初篩" if state == "資料不足" else "程式初篩",
                "human_status": "待人工覆核", "impact": "核心或主要結論須優先核對" if priority == "P1" else "可追溯性或局部論證待核",
                "machine_observation": observed}
        item["finding_sha256"] = sha(canon(item))
        issues.append(item)

    def dt(value, location, field, source_ids=(), claim_id=""):
        if value is None or value == "":
            return None
        try:
            if re.fullmatch(r"\d{4}(?:-\d{2})?", value):
                # Validate partial dates as partial, without inventing a day.
                date.fromisoformat(value + ("-01-01" if len(value) == 4 else "-01"))
                flag(3, "DATE_PRECISION", location, field + " 僅有年或月精度，不能作日序比較", "保留原精度；補可追溯日期才比較日序", source_ids=source_ids, claim_id=claim_id, state="資料不足")
                return None
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError()
            return date.fromisoformat(value)
        except ValueError:
            flag(3, "DATE_INVALID", location, field + " 不是有效 ISO 日期", "回查原件及日期格式；不自動猜補", source_ids=source_ids, claim_id=claim_id, state="資料不足")
            return None

    timeline = {key: dt(data.get("timeline", {}).get(key), "稿件時序", key) for key in TIMELINE_KEYS}
    for left, right in (("submitted", "accepted"), ("accepted", "published"), ("submitted", "published")):
        if timeline[left] and timeline[right] and timeline[left] > timeline[right]:
            flag(3, "MANUSCRIPT_ORDER", "稿件時序", left + " 晚於 " + right, "回查投稿、採用與出版版本紀錄", priority="P1")
    if not sources:
        flag(1, "SOURCE_SCOPE_EMPTY", "清冊涵蓋範圍", "未登錄任何來源；沒有可檢核來源", "補來源清冊；零提示不得當作書目通過", state="資料不足")
    if not claims:
        flag(2, "CLAIM_SCOPE_EMPTY", "清冊涵蓋範圍", "未登錄任何主張；沒有可檢核引證關係", "逐段建立主張與來源連結；全稿涵蓋未知", state="資料不足")

    dates, version_dates, keys = {}, {}, defaultdict(list)
    evidence_groups, biblio_groups = _Groups(sources), _Groups(sources)
    for sid, row in sources.items():
        loc = row.get("locator") or "來源登錄 " + sid
        kw = {"source_ids": [sid]}
        ds = {key: dt(row.get(key), loc, key, [sid]) for key in DATE_KEYS}
        dates[sid] = ds
        pub, ret, start, end = (ds[key] for key in ("publication_date", "retrieval_date", "data_start", "data_end"))
        if pub is None or ret is None:
            flag(3, "DATE_MISSING", loc, "出版或檢索日期不足以比較完整日序", "回查日期與精度；無法比較保留未知", state="資料不足", **kw)
        if pub and ret and ret < pub:
            early = ds["early_version_date"]
            if early and early <= ret and nonempty(row.get("version_record")):
                flag(3, "EARLY_VERSION_VERIFY", loc, "檢索早於出版；有早期版本登錄但未核原件", "比對早期版本存檔及實際使用的資料", **kw)
            else:
                flag(3, "RETRIEVAL_BEFORE_PUBLICATION", loc, f"登錄檢索日比出版日早 {(pub-ret).days} 天", "查預印本、典藏與誤植；此差異不判不端", priority="P1", **kw)
        if ret and timeline["accepted"] and ret > timeline["accepted"]:
            flag(3, "AFTER_ACCEPTANCE", loc, "登錄檢索日晚於採用日期", "分辨重查、校稿與新增證據，回查修訂紀錄", **kw)
        if ret and timeline["review_date"] and ret > timeline["review_date"]:
            flag(3, "FUTURE_RETRIEVAL", loc, "登錄檢索日晚於審查基準日", "回查實際檢索紀錄及基準日期", **kw)
        if start and end and start > end:
            flag(3, "DATA_ORDER", loc, "登錄資料蒐集起日晚於迄日", "核原始資料期間；不繼續作正向時序判定", priority="P1", **kw)
        if bool(start) != bool(end):
            flag(3, "DATA_RANGE_INCOMPLETE", loc, "資料期間缺一個完整端點", "補起迄日與精度；單一端點不代表全期順序", state="資料不足", **kw)
        if pub and end and pub < end:
            updated = ds["version_date"] and ds["version_date"] >= end and nonempty(row.get("version_record"))
            flag(3, "UPDATED_VERSION_VERIFY" if updated else "PUBLICATION_BEFORE_DATA_END", loc,
                 "登錄出版日早於資料蒐集迄日" + ("；另有後續版本紀錄" if updated else ""),
                 "確認初版、更新版及實際引用版；後版資料不可無記錄套入早版", priority="P1", **kw)
        if ds["version_date"] and ret and ds["version_date"] > ret:
            flag(3, "VERSION_AFTER_RETRIEVAL", loc, "登錄使用版本日期晚於檢索日", "核實際存取版本與後續修訂紀錄", **kw)
        if ds["early_version_date"] and pub and ds["early_version_date"] > pub:
            flag(3, "EARLY_VERSION_ORDER", loc, "登錄早期版本日晚於出版日", "核對版本名稱及日期用途", **kw)
        if not nonempty(row.get("version")):
            flag(3, "VERSION_MISSING", loc, "未登錄實際使用版本", "補正式版、預印本或修訂版識別", state="資料不足", **kw)
        version_dates[sid] = {}
        for version in row.get("versions", []):
            vd = dt(version.get("version_date"), loc, "versions/" + version["version"] + "/version_date", [sid])
            version_dates[sid][version["version"]] = vd
            if version["version"] == row.get("version") and vd:
                if ret and vd > ret and vd != ds["version_date"]:
                    flag(3, "VERSION_AFTER_RETRIEVAL", loc, "版本對照表的使用版日期晚於檢索日", "核實際取得的版本；未使用的後續版本不作此比較", **kw)
                if ds["version_date"] and vd != ds["version_date"]:
                    flag(3, "VERSION_DATE_MISMATCH", loc, "來源使用版與版本對照表的同版日期不同", "回查原件及修訂紀錄，區分初刊與更新日期", **kw)
        if row.get("versions") and row.get("version") not in {v["version"] for v in row["versions"]}:
            flag(3, "SOURCE_VERSION_NOT_REGISTERED", loc, "來源使用版未出現在版本對照表", "補使用版的樣本與數值；不猜用最新版本", state="資料不足", **kw)
        url, dv = canonical_url(row.get("url", "")), doi(row.get("doi") or "")
        if row.get("url") and not url:
            flag(1, "URL_FORMAT", loc, "登錄網址格式異常或含身分資訊", "補正式出版或典藏網址", **kw)
        if url:
            u = urlsplit(url)
            if u.hostname in {"chatgpt.com", "www.chatgpt.com", "chat.openai.com"} and re.match(r"/(?:c|share)/", u.path):
                flag(1, "AI_CONVERSATION_URL", loc, "對話網址不能作出版原件識別", "找可核原件與引用頁段；此欄不推定文獻虛構", priority="P1", **kw)
        if dv and not DOI_RE.fullmatch(dv):
            flag(1, "DOI_FORMAT", loc, "登錄 DOI 格式異常", "核正式出版紀錄；格式合法也未證實存在", **kw)
        if not nonempty(row.get("title")) or not row.get("authors"):
            flag(1, "BIB_MISSING", loc, "題名或署名資料缺漏", "補出版書目與作者角色", state="資料不足", **kw)
        original = row.get("original_metadata", {})
        for key in BIB_KEYS:
            a, b = row.get(key), original.get(key)
            if a in (None, "", []) or b in (None, "", []):
                continue
            compare = lambda value: tuple(norm(x) for x in value) if isinstance(value, list) else doi(value) if key == "doi" else norm(value)
            if compare(a) != compare(b):
                flag(1, "METADATA_MISMATCH", loc, key + " 與另行登錄的比對書目不同", "人工核原件、署名角色及版次；兩組登錄資料皆未經程式核證", **kw)
        if original and not nonempty(row.get("original_locator")):
            flag(1, "METADATA_PROVENANCE", loc, "比對書目沒有原出版定位", "補原頁、正式識別或典藏紀錄", state="資料不足", **kw)
        if ds["reference_publication_date"] and pub and ds["reference_publication_date"] != pub:
            flag(1, "PUBLICATION_MISMATCH", loc, "兩筆登錄出版日期不同", "區分出版、更新與網頁日期並核原件", **kw)
        if row.get("reading_status", "未核實") == "已核原文相關頁段" and not nonempty(row.get("original_locator")):
            flag(2, "READ_LOCATOR_MISSING", loc, "自述已核原文卻未提供定位", "補實讀頁段與紀錄；程式不採認為已核", state="資料不足", **kw)
        for kind, value in (("origin_id", row.get("origin_id")), ("study_id", row.get("study_id")),
                            ("evidence_unit_id", row.get("evidence_unit_id")), ("doi", dv if DOI_RE.fullmatch(dv) else ""),
                            ("url", url), ("content_sha256", row.get("content_sha256", "").lower())):
            if nonempty(value):
                keys[(kind, value)].append(sid)

    for (kind, _), ids in sorted(keys.items()):
        if len(ids) < 2:
            continue
        loc = "來源 " + ", ".join(ids)
        if kind in {"origin_id", "study_id", "evidence_unit_id"}:
            for sid in ids[1:]:
                evidence_groups.union(ids[0], sid)
            flag(4, "DEPENDENT_KEYS", loc, "共同 " + kind + " 顯示登錄的研究或原始證據相依", "核原始資料與版本鏈；合併群是待核上限，非獨立性認證", source_ids=ids)
        else:
            for sid in ids[1:]:
                biblio_groups.union(ids[0], sid)
            explicit_sets = [{sources[sid].get(key) for sid in ids if nonempty(sources[sid].get(key))}
                             for key in ("origin_id", "study_id", "evidence_unit_id")]
            conflict = any(len(values) > 1 for values in explicit_sets) or len({sources[sid].get("source_kind", "document") for sid in ids}) > 1
            flag(4, "SHARED_IDENTIFIER_AMBIGUOUS" if conflict else "BIBLIOGRAPHIC_DUPLICATE_CANDIDATE", loc,
                 "共同 " + kind + ("，但來源型態或證據識別不同" if conflict else "；可能為重複書目、版本或共用載體"),
                 "逐筆核文獻與證據單位；共同 DOI、URL 或檔案不自動扣減證據數", source_ids=ids)
    titles = defaultdict(list)
    for sid, row in sources.items():
        if nonempty(row.get("title")):
            titles[norm(row["title"])].append(sid)
    for ids in titles.values():
        if len(ids) > 1 and len({evidence_groups.root(sid) for sid in ids}) > 1:
            flag(4, "TITLE_CANDIDATE", "來源 " + ", ".join(ids), "規範化題名相同；尚未確認同一文獻或證據", "核署名、日期、DOI與原始證據；不自動合併", source_ids=ids)

    cited = set()
    for cid, claim in claims.items():
        loc = claim["locator"]
        kw = {"claim_id": cid, "excerpt": claim["statement"]}
        event = dt(claim.get("event_date"), loc, "event_date", claim_id=cid)
        scope = claim.get("temporal_scope", "unspecified")
        if scope == "unspecified" and claim["level"] in POST:
            scope = "post_event"
        if claim["statement"] not in text:
            flag(2, "CLAIM_NOT_FOUND", loc, "登錄原句未在抽取正文精確找到", "回查版本、文字分段及抽取範圍；不判定原稿沒有此意", **kw)
        if claim["level"] in POST and scope in {"pre_event", "context"}:
            flag(3, "LEVEL_SCOPE_CONFLICT", loc, "登錄的事後推論層級與背景／事前範圍不一致", "核主張實際時間層級；不能用範圍標籤跳過時序核對", priority="P1", **kw)
            scope = "post_event"
        needs_time = scope in {"event", "post_event"} or (claim["level"] == "觀察事實" and claim.get("event_date") and scope == "unspecified")
        if claim["level"] == "觀察事實" and claim.get("event_date") and scope == "unspecified":
            flag(3, "TEMPORAL_SCOPE_UNSPECIFIED", loc, "觀察事實已登錄事件日期，但未說明是背景、事件或事後事實", "人工判讀原句後填 temporal_scope；程式不猜語意", state="資料不足", **kw)
        if needs_time and event is None:
            flag(3, "EVENT_DATE_MISSING", loc, "時間相關主張缺完整事件日期", "補事件日期與日期精度", state="資料不足", **kw)
        direct_sources = []
        for link in claim["sources"]:
            sid = link["id"]
            cited.add(sid)
            row, ds = sources[sid], dates[sid]
            direct = link["relation"] == "直接支持"
            temporal = "未作事件時序判定：背景、範圍未指定或非支持用途"
            relevant = link["relation"] in {"直接支持", "部分支持"}
            start, end, pub = ds["data_start"], ds["data_end"], ds["publication_date"]
            if needs_time and relevant:
                temporal = "未知：事件或資料日期不足"
                if event:
                    if start and end and start > end:
                        temporal = "未知：資料期逆序，停止適用性判定"
                    elif end and end < event:
                        temporal = "登錄資料全早於事件；支持用途待核"
                        flag(3, "PRE_EVENT_DATA", loc, "登錄支持資料迄日早於事件；不能據此確認事件或事後觀察", "核主張時間語意；如僅作基線或背景須明列並補適用證據", source_ids=[sid], priority="P1", **kw)
                    elif start and end and start < event <= end:
                        temporal = "登錄資料期跨事件；未拆分事前事後"
                        flag(3, "CROSS_EVENT_DATA", loc, "登錄資料期間跨事件；混合期間不等於事後效果", "分拆事前與事後樣本、觀察及識別設計", source_ids=[sid], priority="P1", **kw)
                    elif start is None or end is None:
                        flag(3, "OBSERVATION_DATE_MISSING", loc, "缺完整資料起迄日；出版日期不能代替觀察期間", "補原始資料期間與精度；結果保留未知", source_ids=[sid], state="資料不足", **kw)
                    elif scope == "post_event" and start == event:
                        temporal = "同日或自事件日開始；日精度不能確認先後"
                        flag(3, "SAME_DAY_TIMING", loc, "事件與資料起日同日；無法確認先於或晚於事件", "核事件時刻與資料取得時刻；不直接宣稱事前或事後", source_ids=[sid], **kw)
                    else:
                        temporal = "已比較登錄日期，未見起迄逆序；資料適用性仍待原文覆核"
                    if pub and pub < event:
                        flag(3, "PRE_EVENT_PUBLICATION", loc, "登錄出版日期早於事件，而連結宣稱支持時間相關主張", "核是否後續更新、事前預期或僅背景；不可由出版日推定資料期", source_ids=[sid], priority="P1", **kw)
            if not nonempty(link.get("locator")):
                flag(2, "LINK_LOCATOR_MISSING", loc, "未登錄主張所涉原文頁段", "補實際頁節、表格或資料列", source_ids=[sid], state="資料不足", **kw)
            if direct and (row.get("reading_status", "未核實") != "已核原文相關頁段" or not nonempty(row.get("original_locator"))):
                flag(2, "DIRECT_SUPPORT_UNVERIFIED", loc, "直接支持只是登錄；缺已核相關原文及可追溯定位的完整自述", "核原文語境、限制與支持程度；自述完整仍非程式認證", source_ids=[sid], priority="P1", **kw)
            if direct:
                direct_sources.append(sid)
            versions = {v["version"]: v for v in row.get("versions", [])}
            used_version = link.get("used_version") or row.get("version", "")
            selected = versions.get(used_version) if versions else (row if not link.get("used_version") or used_version == row.get("version") else None)
            supplied_values = any(k in link for k in ("used_sample_size", "used_metrics", "used_conclusion"))
            selected_date = version_dates[sid].get(used_version)
            if used_version != row.get("version") and selected_date and ds["retrieval_date"] and selected_date > ds["retrieval_date"]:
                flag(3, "VERSION_AFTER_RETRIEVAL", loc, "主張連結使用版的登錄日期晚於來源檢索日", "核主張實際使用版及其檢索紀錄", source_ids=[sid], **kw)
            if selected is None:
                flag(3, "VERSION_NOT_REGISTERED", loc, "連結使用版未列入來源版本對照表", "核引用版本並補該版資料；不自行改用最新版", source_ids=[sid], state="資料不足", **kw)
            if len(versions) > 1 and supplied_values and not nonempty(link.get("used_version")):
                flag(3, "VERSION_SELECTION_MISSING", loc, "有多個來源版本及使用數值，但主張連結未明列使用版", "逐連結填 used_version；預設來源版不能代替人工核對", source_ids=[sid], state="資料不足", **kw)
            if selected is not None:
                if "used_sample_size" in link and link["used_sample_size"] is None:
                    flag(3, "VERSION_VALUE_UNAVAILABLE", loc, "連結使用樣本數明列為未知", "補主張所用樣本數與所選版原文定位；null 不代表零或相同", source_ids=[sid], state="資料不足", **kw)
                if link.get("used_sample_size") is not None:
                    expected = selected.get("sample_size")
                    if expected is None:
                        flag(3, "VERSION_VALUE_UNAVAILABLE", loc, "使用樣本數有登錄，所選版樣本數未知", "補所選版原文樣本數與分析樣本範圍", source_ids=[sid], state="資料不足", **kw)
                    elif link["used_sample_size"] != expected:
                        others = [name for name, version in versions.items() if name != used_version and version.get("sample_size") == link["used_sample_size"]]
                        reason = f"連結宣稱使用 {used_version}，但使用樣本數 {link['used_sample_size']} 與該版登錄 {expected} 不同"
                        if others:
                            reason += "；使用值與其他版「" + "、".join(others) + "」相同"
                        flag(3, "VERSION_SAMPLE_MISMATCH", loc, reason, "核版本與分析樣本定義；數值不同本身不代表不端", source_ids=[sid], priority="P1", **kw)
                for name, value in link.get("used_metrics", {}).items():
                    expected = selected.get("metrics", {}).get(name)
                    if value is None or expected is None:
                        flag(3, "VERSION_VALUE_UNAVAILABLE", loc, "指標「" + name + "」的使用值或所選版值未知", "核原文指標定義、單位及分母；未知不當作相同", source_ids=[sid], state="資料不足", **kw)
                    elif type(value) is not type(expected) and not (type(value) in (int, float) and type(expected) in (int, float)) or value != expected:
                        flag(3, "VERSION_METRIC_MISMATCH", loc, "指標「" + name + "」的使用值與所選版登錄值不同", "核版本、單位、分母、四捨五入及分析組；程式不作語意換算", source_ids=[sid], priority="P1", **kw)
                if nonempty(link.get("used_conclusion")):
                    if not nonempty(selected.get("conclusion")):
                        flag(3, "VERSION_VALUE_UNAVAILABLE", loc, "使用結論有登錄，但所選版結論未提供", "補所選版原文頁段", source_ids=[sid], state="資料不足", **kw)
                    elif norm(link["used_conclusion"]) != norm(selected["conclusion"]):
                        flag(3, "VERSION_CONCLUSION_TEXT_DIFF", loc, "使用結論與所選版登錄文字不同；語意是否矛盾未知", "人工逐句核對原文，允許合理摘要或改述", source_ids=[sid], **kw)
            evidence.append({"claim_id": cid, "manuscript_locator": loc, "statement": claim["statement"], "level": claim["level"],
                             "source_id": sid, "source_locator": link.get("locator", ""), "relation_declared": link["relation"],
                             "reading_declared": row.get("reading_status", "未核實"), "reading_verification": "僅登錄人員自述；工具未親讀",
                             "group": evidence_groups.root(sid), "bibliographic_group": biblio_groups.root(sid),
                             "temporal_scope_declared": claim.get("temporal_scope", "unspecified"), "temporal": temporal,
                             "used_version": used_version, "used_sample_size": link.get("used_sample_size"), "used_metrics": copy.deepcopy(link.get("used_metrics", {})),
                             "human_support": "尚待核實"})
        if not direct_sources and (claim["level"] != "背景" or not claim["sources"]):
            flag(2, "NO_DIRECT_SUPPORT", loc, "未登錄直接支持來源；部分或背景來源未計入直接支持", "補證或限縮主張；人工判斷是否需要直接證據", priority="P1", **kw)
        groups = {evidence_groups.root(sid) for sid in direct_sources}
        asserted = claim.get("asserted_independent_count")
        if asserted is not None and asserted > len(groups):
            flag(4, "COUNT_OVERSTATED", loc, f"宣稱 {asserted} 個獨立證據，依直接支持登錄及原始來源群至多 {len(groups)} 群", "核共同資料及獨立性；程式上限並非確認可用數", source_ids=direct_sources, priority="P1", **kw)
        counts.append({"claim_id": cid, "linked_source_count": len(claim["sources"]), "direct_declared_count": len(direct_sources),
                       "partial_declared_count": sum(link["relation"] == "部分支持" for link in claim["sources"]),
                       "background_declared_count": sum(link["relation"] == "背景用途" for link in claim["sources"]),
                       "candidate_group_upper_bound": len(groups), "asserted_independent_count": asserted,
                       "confirmed_independent_count": None, "count_status": "登錄相依群上限；語意、原件與獨立性未確認"})
        if claim["level"] in {"因果效果", "受眾反應", "人類決策", "政策意涵"}:
            flag(7, "INFERENCE_REVIEW", loc, "登錄含較高層級推論；程式無法確認設計及證據充分性", "核原始受眾資料、反例、因果識別與外推；模擬不得直接套為真實效果", priority="P1", **kw)

    for sid in sorted(set(sources) - cited):
        flag(2, "UNLINKED_REFERENCE", sources[sid].get("locator") or sid, "來源未連到任何已登錄主張", "雙向比對全文、註腳及圖表；未登錄不代表原稿必然未引用", source_ids=[sid])
    for axis, key in ((5, "method"), (6, "gap"), (7, "consistency"), (7, "counterevidence")):
        if not nonempty(data.get("procedure", {}).get(key)):
            flag(axis, "PROCEDURE_MISSING", "研究程序/" + key, "未登錄相關材料或說明", "補適用依據或不適用理由，人工核其內容", state="資料不足")
    for axis, (_, action) in AXES.items():
        item = {"id": f"H{axis:02}", "axis": axis, "code": "HUMAN_GATE", "location": "全稿／七項固定審查",
                "claim_id": "", "source_ids": [], "excerpt": "", "reason": "程式未核實原件與語意；必須保留原文人工覆核",
                "action": action, "priority": "P1" if axis in (2, 3, 4, 7) else "P2", "state": "待查證",
                "review_kind": "原文人工覆核", "human_status": "待人工覆核", "impact": "依人工核對與研究類型判定",
                "machine_observation": "未執行原文人工覆核"}
        item["finding_sha256"] = sha(canon(item))
        issues.append(item)
    rows = [{**copy.deepcopy(row), "source_id": sid, "candidate_group": evidence_groups.root(sid),
             "evidence_group": evidence_groups.root(sid), "bibliographic_group": biblio_groups.root(sid),
             "reading_verification": "自述狀態；工具未親讀原件"} for sid, row in sources.items()]
    return {"schema_version": 11, "input_schema_version": data["schema_version"], "mode": "OFFLINE_TRIAGE_MANUAL_PENDING",
            "manuscript_version": data["manuscript_version"], "hashes": copy.deepcopy(hashes or {}), "coverage": coverage,
            "summary": {"source_records": len(sources), "candidate_groups": len({evidence_groups.root(sid) for sid in sources}),
                        "bibliographic_candidate_groups": len({biblio_groups.root(sid) for sid in sources}), "confirmed_independent_sources": None,
                        "claims_registered": len(claims), "assessed_registered_claims": len(claims), "assessed_registered_sources": len(sources),
                        "manuscript_claim_total": None, "full_manuscript_coverage_percent": None,
                        "coverage_status": "僅檢核已登錄範圍；未登錄主張與全文涵蓋未知",
                        "rule_flags": sum(item["code"] != "HUMAN_GATE" for item in issues), "human_gates": 7,
                        "original_source_verified_by_tool": 0, "semantic_verification_completed": False,
                        "release_status": "尚待原文人工覆核；零規則提示不代表通過"},
            "axes": [{"axis": axis, "name": AXES[axis][0], "rule_flags": sum(item["axis"] == axis and item["code"] != "HUMAN_GATE" for item in issues),
                      "human_status": "待人工覆核"} for axis in AXES],
            "sources": rows, "claims": copy.deepcopy(list(claims.values())), "claim_counts": counts,
            "evidence": evidence, "findings": issues,
            "reviewer_questions": [
                {"question": "事件或事後效果的資料何時取得，跨事件樣本有無拆分？", "reason": "出版日期與資料蒐集日期不同，完整日期也不能證明因果", "retrieve": "原始資料期間、事件紀錄、分期樣本及識別設計"},
                {"question": "多個書目是否是同一研究、轉載或共享資料？", "reason": "共同 DOI、網頁、圖片或資料集可能只是共同載體", "retrieve": "各版全文、原始資料 ID、證據單位及轉載鏈"},
                {"question": "主張所用版本、樣本、數值及結論是否與原文相符，足以支持研究架構與貢獻？", "reason": "各版更新不可混用；程式未親讀，也未裁定語意、程序或推論充分性", "retrieve": "各版原文表格、樣本定義、分母、單位、修訂紀錄、反例、相關研究、雙語摘要及結論"}],
            "limitations": ["完全離線，未聯網核證，未判定研究不端、造假或 AI 代寫。",
                            "核讀狀態、支持關係與比較書目均為人員登錄；程式不宣稱親讀或查證原件。",
                            "日期與版本規則只比較欄位；未知日期、語意、單位及分析樣本須人工核對。",
                            "共同 DOI、URL 或內容雜湊只建立書目候選群；登錄原始資料或研究 ID 建立待核證據相依群。",
                            "同一研究可能含多個分析，來源群上限不是實際獨立證據認證。",
                            "僅處理已登錄主張；全文、註腳、圖像及未登錄主張涵蓋未知。",
                            "直接 API audit 可不供輸入雜湊；正式 run 輸出強制綁定兩輸入位元組。",
                            "不自動改稿、不接受決策；七項原文人工覆核不因零規則提示而關閉。"]}


def _text_from_bytes(raw, suffix):
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("稿件超過離線抽取大小上限")
    if suffix.lower() in {".md", ".txt"}:
        try:
            return raw.decode("utf-8-sig"), "UTF-8 文字抽取；已登錄主張比對；全稿引證涵蓋未知"
        except UnicodeError as exc:
            raise ValueError("稿件須為 UTF-8 文字") from exc
    if suffix.lower() == ".docx":
        try:
            with ZipFile(io.BytesIO(raw)) as archive:
                entries = [entry for entry in archive.infolist() if entry.filename == "word/document.xml"]
                if len(entries) != 1 or entries[0].file_size > MAX_DOCUMENT_XML_BYTES:
                    raise ValueError("DOCX 主文 XML 缺漏、重複或過大")
                xml = archive.read(entries[0])
                if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                    raise ValueError("DOCX XML 不接受 DTD 或實體宣告")
                root = ET.fromstring(xml)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            text = "\n".join("".join(node.text or "" for node in para.findall(".//w:t", ns)) for para in root.findall(".//w:p", ns))
            return text, "DOCX 主文與表格段落；不涵蓋註腳、圖像、頁碼、修訂語意；全稿引證涵蓋未知"
        except (BadZipFile, KeyError, ET.ParseError, RuntimeError) as exc:
            raise ValueError("DOCX 不是可抽取的 OOXML 稿件") from exc
    raise ValueError("僅接受 .md/.txt/.docx")


def text_of(path):
    path = Path(path)
    return _text_from_bytes(path.read_bytes(), path.suffix)


def cell(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, allow_nan=False)
    value = "" if value is None else str(value)
    lead = re.sub(r"^[\s\x00-\x1f\ufeff]+", "", value)
    return "'" + value if lead.startswith(("=", "+", "-", "@")) else value


def csv_out(path, rows, cols):
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(cols)
        writer.writerows([cell(row.get(key)) for key in cols] for row in rows)


def _safe_path(value):
    # Check lexical ancestors before resolve() can hide a symlink.
    path = Path(value).absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("輸入與輸出路徑及上層目錄不可為符號連結")
    return path.resolve()


def _snapshot(path):
    if not path.is_file():
        raise ValueError("輸入須為一般檔案")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("輸入超過 32 MiB 上限")
    raw = path.read_bytes()
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("輸入超過 32 MiB 上限")
    return raw


def run(manuscript, ledger, out):
    """Read immutable byte snapshots; publish a complete, fresh run atomically."""
    manuscript_path, ledger_path, output = (_safe_path(value) for value in (manuscript, ledger, out))
    if manuscript_path == ledger_path or any(path.is_relative_to(output) for path in (manuscript_path, ledger_path)):
        raise ValueError("輸出不得包含來源；稿件與清冊須為不同檔案")
    manuscript_raw, ledger_raw = _snapshot(manuscript_path), _snapshot(ledger_path)
    before = {"manuscript": sha(manuscript_raw), "ledger": sha(ledger_raw)}
    data = read_json(ledger_raw)
    text, coverage = _text_from_bytes(manuscript_raw, manuscript_path.suffix)
    if not text.strip():
        raise ValueError("稿件無可抽取文字")
    report = audit(data, text, before, coverage)
    output.mkdir(parents=True, exist_ok=True)
    _safe_path(output)
    stage = Path(tempfile.mkdtemp(prefix=".v11-staging-", dir=output))
    try:
        body = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        with (stage / "integrity-review.json").open("x", encoding="utf-8") as handle:
            handle.write(body)
        digest = sha(body.encode("utf-8"))
        rows = [{**finding, "review_sha256": digest, "manuscript_version": report["manuscript_version"],
                 "human_locator": "", "human_evidence": "", "human_support": "尚待核實", "human_decision": "待查", "reviewer": "", "recheck": ""}
                for finding in report["findings"]]
        csv_out(stage / "findings.csv", rows, ["id", "axis", "code", "location", "claim_id", "source_ids", "excerpt", "reason", "action", "state", "priority", "impact", "review_kind", "human_status", "machine_observation", "manuscript_version", "review_sha256", "finding_sha256", "human_locator", "human_evidence", "human_support", "human_decision", "reviewer", "recheck"])
        csv_out(stage / "claim-evidence.csv", report["evidence"], ["claim_id", "manuscript_locator", "statement", "level", "source_id", "source_locator", "relation_declared", "reading_declared", "reading_verification", "group", "bibliographic_group", "temporal_scope_declared", "temporal", "used_version", "used_sample_size", "used_metrics", "human_support"])
        csv_out(stage / "source-groups.csv", report["sources"], ["source_id", "title", "authors", "publication_date", "retrieval_date", "data_start", "data_end", "version", "reading_status", "reading_verification", "source_kind", "origin_id", "study_id", "evidence_unit_id", "url", "doi", "candidate_group", "bibliographic_group", "original_locator"])
        # Recheck after every staged write; a failed run leaves no visible report.
        for value in (manuscript, ledger, out):
            _safe_path(value)
        if before != {"manuscript": sha(_snapshot(manuscript_path)), "ledger": sha(_snapshot(ledger_path))}:
            raise ValueError("輸入在處理期間變動；取消發布")
        target = output / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-v11-" + uuid.uuid4().hex)
        if target.exists() or target.is_symlink():
            raise FileExistsError("輸出已存在；拒絕覆寫")
        os.rename(stage, target)
        return target
    finally:
        if stage.exists():
            shutil.rmtree(stage)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manuscript", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        print(run(args.manuscript, args.ledger, args.out))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
