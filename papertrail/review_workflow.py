"""Run both offline reviews on a single snapshot and publish one bound handoff."""
from argparse import Namespace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import uuid

from .integrity_review_v11 import MAX_INPUT_BYTES, run as integrity_run
from .reconcile_integrity_v11 import _safe_path, run as reconcile
from .review import _review_native as native_review


def digest(path):
    with _safe_path(path, must_exist=True).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(project, files):
    """Only copy material the native loader reads, never unrelated project files."""
    names = ("project.json", "references.json", "measurements.csv")
    paths = []
    for item in project.rglob("*"):
        # Enforce the same no-symlink rule throughout the research directory.
        path = _safe_path(item)
        relative = path.relative_to(project)
        if relative.as_posix() in names or (
                relative.parts[0] == "notes" and path.suffix.lower() in {".md", ".txt"}):
            paths.append(path)
    result = {"project/" + p.relative_to(project).as_posix(): digest(p)
              for p in sorted(paths) if p.is_file()}
    if "project/project.json" not in result:
        raise ValueError("研究材料目錄缺少 project.json")
    result.update({name: digest(p) for name, p in files.items() if p is not None})
    return result


def freeze(project, files, before, folder):
    """Copy and rehash each input, including optional files outside the project."""
    frozen_project = folder / "project"
    frozen = {name: None for name in files}
    for name, expected in before.items():
        if name.startswith("project/"):
            source = project / name.removeprefix("project/")
            target = folder / name
        else:
            source = files[name]
            target = folder / name / source.name
            frozen[name] = target
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_safe_path(source, must_exist=True), target)
        if digest(target) != expected:
            raise ValueError("建立審查副本時輸入已變動")
    return frozen_project, frozen


def prepare_handoff(report, manuscript, ledger, out):
    args = Namespace(mode="prepare", report=report, manuscript=manuscript, ledger=ledger, out=out)
    if reconcile(args, quiet=True):
        raise ValueError("稿件或清冊與專項報告不符，無法建立人工覆核表")


def review(manuscript, project, ledger, out, protocol=None, claims=None, journal=None):
    project, out = _safe_path(project), _safe_path(out)
    files = {"manuscript": manuscript, "ledger": ledger, "protocol": protocol, "claims": claims}
    files = {key: _safe_path(p, must_exist=True) if p is not None else None
             for key, p in files.items()}
    manuscript, ledger = files["manuscript"], files["ledger"]
    if manuscript.samefile(ledger):
        raise ValueError("原稿及清冊須為不同檔案")
    if max(manuscript.stat().st_size, ledger.stat().st_size) > MAX_INPUT_BYTES:
        raise ValueError("稿件或清冊超過 32 MiB 上限")
    if any(p is not None and p.is_relative_to(out) for p in files.values()):
        raise ValueError("輸出不得包含輸入檔案")
    package = Path(__file__).resolve().parent
    protected = [project, package]
    if (package.parent / "pyproject.toml").is_file():
        protected.extend(package.parent / name for name in ("templates", "examples", "tests"))
    if any(out.is_relative_to(p) or p.is_relative_to(out) for p in protected):
        raise ValueError("輸出不得與研究材料、程式或範例目錄重疊")
    before = inventory(project, files)
    out.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".v11-review-", dir=_safe_path(out)))
    try:
        frozen_project, frozen = freeze(project, files, before, staging / ".inputs")
        native = native_review(frozen["manuscript"], frozen_project, staging / "native",
                               frozen["protocol"], frozen["claims"], journal)
        native_report = native / "review.json"
        native_data = json.loads(native_report.read_text(encoding="utf-8"))
        expected = {k: before[k] for k in ("manuscript", "protocol", "claims") if k in before}
        expected["project"] = before["project/project.json"]
        materials = {k.removeprefix("project/"): v for k, v in before.items() if k.startswith("project/")}
        if (native_data.get("input_sha256") != expected or
                native_data.get("material_sha256") != materials):
            raise ValueError("稿件審查報告與本次輸入不符")

        special = integrity_run(frozen["manuscript"], frozen["ledger"], staging / "integrity")
        report = special / "integrity-review.json"
        special_data = json.loads(report.read_text(encoding="utf-8"))
        if special_data.get("hashes") != {k: before[k] for k in ("manuscript", "ledger")}:
            raise ValueError("七項檢核的原稿或清冊版本不符")
        handoff = staging / "handoff"
        prepare_handoff(report, manuscript, ledger, handoff)
        binding = handoff / "integrity-binding-v11.json"
        decisions = handoff / "integrity-decisions-v11.csv"
        snapshot = handoff / "integrity-review-snapshot.json"
        if not all(p.is_file() for p in (binding, decisions, snapshot)):
            raise ValueError("人工覆核表或報告綁定紀錄不完整")
        report_hash = digest(report)
        if (json.loads(binding.read_text(encoding="utf-8")).get("report_sha256") != report_hash
                or digest(snapshot) != report_hash):
            raise ValueError("人工覆核表未綁定本次專項報告")
        if inventory(frozen_project, frozen) != before:
            raise ValueError("審查副本在處理期間變動，取消輸出")
        shutil.rmtree(staging / ".inputs")
        receipt = {
            "status": "REVIEW_CREATED_MANUAL_PENDING", "schema_version": 11,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "native_review": native_report.relative_to(staging).as_posix(),
            "integrity_review": report.relative_to(staging).as_posix(),
            "handoff": "handoff", "input_sha256": before,
            "manual_original_source_review_verified": False,
            "manuscript_changed": False, "frozen_inputs_used": True,
            "note": "兩份報告採同一份稿件。請回查原文，確認引文支持程度及來源獨立性。",
        }
        (staging / "workflow.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        final = out / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-v11-" + uuid.uuid4().hex)
        if inventory(project, files) != before:
            raise ValueError("稿件、清冊或研究材料在審查期間變動，取消輸出")
        staging.rename(final)
        return final
    finally:
        if staging.exists():
            shutil.rmtree(staging)
