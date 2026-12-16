import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_batches import create_run, read_groups, run_batches, workspace_lock


SUB = "11111111-1111-4111-8111-111111111111"


class BatchTests(unittest.TestCase):
    def write_groups(self, root, count):
        path = root / "groups.csv"
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["subscription_id", "resource_group"])
            writer.writerows([[SUB, f"rg-{i}"] for i in range(count)])
        return path

    def test_sixty_three_groups_make_thirteen_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = create_run(self.write_groups(root, 63), 5, 90, root)
            manifest = json.loads((run / "manifest.json").read_text())
            self.assertEqual(len(manifest["batches"]), 13)
            self.assertEqual(len(read_groups(run / "batch-013.csv")), 3)

    def test_batches_stop_on_failure_and_resume_only_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = create_run(self.write_groups(root, 11), 5, 90, root)
            manifest = json.loads((run / "manifest.json").read_text())
            self.assertEqual(len(manifest["batches"]), 3)
            self.assertEqual([len(read_groups(run / f"batch-{i:03}.csv")) for i in (1, 2, 3)], [5, 5, 1])
            calls = []

            def execute(command, **kwargs):
                group = Path(command[command.index("--groups") + 1]).name
                calls.append(group)
                if group == "batch-002.csv" and calls.count(group) == 1:
                    return SimpleNamespace(returncode=1)
                output = Path(command[command.index("--output") + 1])
                output.write_text("workbook")
                output.with_suffix(".evidence.json").write_text("{}")
                return SimpleNamespace(returncode=0)

            with patch("run_batches.subprocess.run", side_effect=execute):
                self.assertEqual(run_batches(run, root), 1)
                self.assertTrue((run / "batch-001.completed.json").is_file())
                self.assertFalse((run / "batch-002.completed.json").exists())
                self.assertEqual(run_batches(run, root), 0)
            self.assertEqual(calls, ["batch-001.csv", "batch-002.csv", "batch-002.csv", "batch-003.csv"])
            self.assertEqual(len(list(run.glob("*.completed.json"))), 3)

    def test_changed_batch_or_missing_output_does_not_skip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = create_run(self.write_groups(root, 1), 5, 90, root)
            (run / "batch-001.completed.json").write_text('{"workbook":"missing.xlsx"}')
            with self.assertRaisesRegex(ValueError, "output is missing"):
                run_batches(run, root)
            (run / "batch-001.csv").write_text("modified")
            with self.assertRaisesRegex(ValueError, "input changed"):
                run_batches(run, root)

    def test_success_without_outputs_is_not_checkpointed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = create_run(self.write_groups(root, 1), 5, 90, root)
            with patch("run_batches.subprocess.run", return_value=SimpleNamespace(returncode=0)):
                with self.assertRaisesRegex(ValueError, "workbook or evidence JSON is missing"):
                    run_batches(run, root)
            self.assertFalse((run / "batch-001.completed.json").exists())

    def test_duplicate_groups_rejected_and_workspace_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = self.write_groups(root, 1)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(f"{SUB},RG-0\n")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                read_groups(path)
            with workspace_lock(root):
                with self.assertRaisesRegex(ValueError, "Another batch process"):
                    with workspace_lock(root):
                        pass


if __name__ == "__main__":
    unittest.main()
