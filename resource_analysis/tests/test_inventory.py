import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SUB = "11111111-1111-4111-8111-111111111111"
SCRIPT = (ROOT / "run_resource_analysis.sh").read_text(encoding="utf-8").split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


class InventoryTests(unittest.TestCase):
    def run_inventory(self, root, response):
        groups = root / "resource_groups.resolved.csv"
        with groups.open("w", newline="") as stream:
            csv.writer(stream).writerows([["subscription_id", "resource_group"], [SUB, "rg"]])
        previous = Path.cwd()
        try:
            os.chdir(root)
            with patch.object(sys, "argv", ["-", str(groups)]), \
                    patch("subprocess.run", return_value=response) as run, \
                    contextlib.redirect_stdout(io.StringIO()):
                exec(compile(SCRIPT, str(ROOT / "run_resource_analysis.sh"), "exec"), {})
                return run.call_args.args[0]
        finally:
            os.chdir(previous)

    def test_inventory_uses_explicit_scope_and_writes_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            response = SimpleNamespace(returncode=0, stdout=json.dumps([{
                "id": f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/app",
                "name": "app", "resourceGroup": "rg", "type": "Microsoft.Web/sites", "tags": {},
            }]))
            command = self.run_inventory(root, response)
            self.assertEqual(command[command.index("--subscription") + 1], SUB)
            with (root / "resources.csv").open(newline="") as stream:
                self.assertEqual(list(csv.DictReader(stream))[0]["resource_name"], "app")

    def test_failed_or_invalid_inventory_is_not_success(self):
        responses = [
            SimpleNamespace(returncode=1, stderr="Access denied"),
            SimpleNamespace(returncode=0, stdout="{}"),
        ]
        for response in responses:
            with self.subTest(response=response), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with self.assertRaisesRegex(SystemExit, "Inventory is incomplete"):
                    self.run_inventory(root, response)
                with (root / "resource_analysis_errors.csv").open(newline="") as stream:
                    errors = list(csv.DictReader(stream))
                self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
