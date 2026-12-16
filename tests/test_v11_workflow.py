"""Exercise the integrated review, handoff and CLI with the fictional library study."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from papertrail import review_workflow as workflow
from papertrail.cli import main


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "integrity-v11"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class V11WorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="papertrail-v11-workflow-")
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name).resolve()
        self.fixture = self.temp / "教學 資料"
        shutil.copytree(EXAMPLE, self.fixture)
        self.project = self.fixture / "native_project"
        self.manuscript = self.fixture / "manuscript.md"
        self.ledger = self.fixture / "ledger.json"
        self.out = self.temp / "results"
        self.initial = self.inputs()

    def inputs(self):
        return {p: sha(p) for p in self.fixture.rglob("*") if p.is_file()}

    def run_review(self, **overrides):
        args = dict(manuscript=self.manuscript, project=self.project, ledger=self.ledger,
                    out=self.out, protocol=self.project / "review-protocol.json",
                    claims=self.project / "claims.json")
        args.update(overrides)
        return workflow.review(**args)

    def cli(self, expected, *args):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = main(list(map(str, args)))
        self.assertEqual(code, expected, error.getvalue() or output.getvalue())
        return output.getvalue().strip()

    def validate(self, report, binding, decisions, name, expected=4):
        out = self.temp / name
        self.cli(expected, "reconcile", "validate", "--report", report,
                 "--manuscript", self.manuscript, "--ledger", self.ledger,
                 "--binding", binding, "--decisions", decisions, "--out", out)
        result = read(out / "integrity-reconciliation-v11.json")
        self.assertFalse(result["publication_ready"])
        self.assertFalse(result["citation_semantic_support_verified"])
        return result

    def assert_no_publish(self):
        self.assertFalse(self.out.exists() and list(self.out.iterdir()))

    def test_same_frozen_manuscript_in_both_reports_and_binding(self):
        folder = self.run_review()
        receipt = read(folder / "workflow.json")
        native = read(folder / receipt["native_review"])
        report = folder / receipt["integrity_review"]
        integrity = read(report)
        handoff = folder / receipt["handoff"]
        binding = read(handoff / "integrity-binding-v11.json")
        self.assertEqual(native["input_sha256"]["manuscript"], sha(self.manuscript))
        self.assertEqual(native["input_sha256"]["claims"], sha(self.project / "claims.json"))
        self.assertEqual(native["input_sha256"]["protocol"], sha(self.project / "review-protocol.json"))
        self.assertEqual(integrity["hashes"]["manuscript"], sha(self.manuscript))
        self.assertEqual(integrity["hashes"]["ledger"], sha(self.ledger))
        self.assertEqual(binding["input_sha256"], integrity["hashes"])
        self.assertEqual(binding["report_sha256"], sha(report))
        self.assertTrue((handoff / "integrity-decisions-v11.csv").is_file())
        self.assertFalse(receipt["manual_original_source_review_verified"])
        self.assertFalse((folder / ".inputs").exists())
        self.assertEqual(self.inputs(), self.initial)

    def test_cli_review_and_csv_round_trip(self):
        folder = Path(self.cli(0, "review", self.manuscript, "--project", self.project,
                               "--ledger", self.ledger, "--out", self.out))
        flow = read(folder / "workflow.json")
        report = folder / flow["integrity_review"]
        handoff = folder / flow["handoff"]
        result = self.validate(report, handoff / "integrity-binding-v11.json",
                               handoff / "integrity-decisions-v11.csv", "csv")
        self.assertEqual(result["status"], "STRUCTURE_VALID_MANUAL_PENDING")
        self.assertEqual(result["pending_count"], len(read(report)["findings"]))
        self.assertEqual(result["complete_records"], 0)
        self.assertEqual(self.inputs(), self.initial)

    def test_cli_journal_overrides_project_and_preserves_guide(self):
        config = self.project / "project.json"
        meta = read(config)
        meta["journal"] = "通識學報"
        config.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        folder = Path(self.cli(0, "review", self.manuscript, "--project", self.project,
                               "--ledger", self.ledger, "--journal", "陸軍雙月刊",
                               "--out", self.out))
        report = folder / read(folder / "workflow.json")["native_review"]
        journal = read(report)["journal"]
        self.assertEqual(journal["name"], "陸軍學術雙月刊")
        self.assertEqual(journal["sha256"], sha(report.parent / "journal.md"))
        self.assertEqual(read(config), meta)

    def test_without_ledger_cli_keeps_legacy_layout(self):
        folder = Path(self.cli(0, "review", self.manuscript, "--project", self.project,
                               "--out", self.out))
        self.assertTrue((folder / "review.json").is_file())
        self.assertFalse((folder / "workflow.json").exists())

    def test_packaged_excel_is_bound_to_demo_and_requires_human_review(self):
        demo = self.fixture / "demo"
        report = demo / "integrity-review-snapshot.json"
        result = self.validate(report, demo / "integrity-binding-v11.json",
                               demo / "稿證_v11_證據與人工覆核清冊.xlsx", "xlsx")
        self.assertEqual(result["status"], "STRUCTURE_VALID_MANUAL_PENDING")
        self.assertEqual(result["matched_rows"], len(read(report)["findings"]))
        self.assertEqual(result["pending_count"], result["matched_rows"])
        self.assertEqual(self.inputs(), self.initial)

    def test_changed_manuscript_blocks_cli_reimport(self):
        folder = self.run_review()
        flow = read(folder / "workflow.json")
        handoff = folder / flow["handoff"]
        self.manuscript.write_bytes(self.manuscript.read_bytes() + b"\nChanged.\n")
        result = self.validate(folder / flow["integrity_review"],
                               handoff / "integrity-binding-v11.json",
                               handoff / "integrity-decisions-v11.csv", "blocked", expected=2)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["trusted_row_count"], 0)
        self.assertFalse((self.temp / "blocked/checked-integrity-decisions-v11.csv").exists())

    def test_repeat_run_gets_distinct_directories_and_bindings(self):
        first = self.run_review()
        before = sha(first / "workflow.json")
        second = self.run_review()
        self.assertNotEqual(first, second)
        self.assertEqual(sha(first / "workflow.json"), before)
        binding = "handoff/integrity-binding-v11.json"
        self.assertNotEqual(read(first / binding)["binding_id"], read(second / binding)["binding_id"])

    def test_manuscript_cannot_be_its_own_ledger(self):
        # Valid both as text and as JSON, so failure cannot rely on a parse error.
        self.manuscript.write_bytes(self.ledger.read_bytes())
        with self.assertRaises(ValueError):
            self.run_review(ledger=self.manuscript)
        self.assert_no_publish()

    def test_output_inside_project_rejected(self):
        with self.assertRaises(ValueError):
            self.run_review(out=self.project / "results")
        self.assertEqual(self.inputs(), self.initial)

    def test_output_ancestor_of_inputs_rejected(self):
        with self.assertRaises(ValueError):
            self.run_review(out=self.temp)

    def test_output_symlink_rejected(self):
        self.out.mkdir()
        link = self.temp / "link"
        link.symlink_to(self.out, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.run_review(out=link / "run")
        self.assert_no_publish()

    def test_project_symlink_rejected(self):
        (self.project / "alias.json").symlink_to(self.ledger)
        with self.assertRaises(ValueError):
            self.run_review()
        self.assert_no_publish()

    def test_core_failure_does_not_publish_partial_run(self):
        with patch.object(workflow, "integrity_run", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(OSError):
                self.run_review()
        self.assert_no_publish()
        self.assertEqual(self.inputs(), self.initial)

    def test_invalid_journal_does_not_publish_partial_run(self):
        with self.assertRaises(ValueError):
            self.run_review(journal="未收錄之虛構測試期刊")
        self.assert_no_publish()

    def test_changed_input_during_run_is_blocked(self):
        prepare = workflow.prepare_handoff
        for path in (self.manuscript, self.ledger, self.project / "references.json"):
            with self.subTest(path=path.name):
                before = path.read_bytes()

                def mutate_after_prepare(*args, **kwargs):
                    prepare(*args, **kwargs)
                    path.write_bytes(before + b"\n")

                with patch.object(workflow, "prepare_handoff", side_effect=mutate_after_prepare):
                    with self.assertRaises(ValueError):
                        self.run_review()
                self.assert_no_publish()
                self.assertEqual(path.read_bytes(), before + b"\n")
                path.write_bytes(before)

    def test_success_without_handoff_is_rejected(self):
        with patch.object(workflow, "prepare_handoff", return_value=None):
            with self.assertRaises(ValueError):
                self.run_review()
        self.assert_no_publish()


if __name__ == "__main__":
    unittest.main()
