import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from resolve_resource_groups import discover_groups, main, read_groups, resolve_groups


SUB = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


class ResolveGroupsTests(unittest.TestCase):
    def test_portal_csv_validates_links_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "portal.csv"
            prefix = "NAME,SUBSCRIPTION,LOCATION,RESOURCE LINK\n"
            link = f"https://portal.azure.com/#resource%2Fsubscriptions%2F{SUB}%2FresourceGroups%2FShared"
            path.write_text(prefix + f"Shared,Production,east,{link}\nShared,Production,east,{link}\n")
            entries = read_groups(path)
            resolved, review = resolve_groups(entries, [
                {"resource_group": "Shared", "subscription_id": SUB, "subscription_name": "Production"},
            ], [])
            self.assertEqual(resolved, [[SUB, "Shared"]])
            self.assertEqual(review[1][4], "Duplicate; already included")
            path.write_text(prefix + f"Different,Production,east,{link}\n")
            with self.assertRaisesRegex(ValueError, "do not match"):
                read_groups(path)
            path.write_text(prefix + f"Shared,Production,east,{link.replace(SUB, 'not-a-uuid')}\n")
            with self.assertRaisesRegex(ValueError, "invalid subscription UUID"):
                read_groups(path)
            path.write_text(prefix + f"Shared,Production,east,{link},extra\n")
            with self.assertRaisesRegex(ValueError, "extra CSV columns"):
                read_groups(path)

    def test_reads_mixed_input_resolves_by_name_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "groups.csv"
            path.write_text(
                f"subscription_id,resource_group\n{SUB},Shared\n\n"
                "shared\tProduction\n,Unique\n,Shared\n,Missing\n",
                encoding="utf-8",
            )
            entries = read_groups(path)
        groups = [
            {"resource_group": "Shared", "subscription_id": SUB, "subscription_name": "Production"},
            {"resource_group": "Shared", "subscription_id": OTHER, "subscription_name": "Development"},
            {"resource_group": "Unique", "subscription_id": OTHER, "subscription_name": "Development"},
        ]
        resolved, review = resolve_groups(entries, groups, [])
        self.assertEqual(resolved, [[SUB, "Shared"], [OTHER, "Unique"]])
        self.assertEqual(review[1][4], "Duplicate; already included")
        self.assertIn("Ambiguous", review[3][4])
        self.assertIn("Not found", review[4][4])

    def test_incomplete_coverage_does_not_create_false_unique_match(self):
        entries = [{
            "line": 2, "resource_group": "Shared", "subscription_id": "", "subscription_name": "",
        }]
        groups = [{"resource_group": "Shared", "subscription_id": SUB, "subscription_name": "Production"}]
        resolved, review = resolve_groups(entries, groups, [(OTHER, "Development", "Forbidden")])
        self.assertEqual(resolved, [])
        self.assertIn("Incomplete", review[0][4])
        entries[0]["subscription_name"] = "Production"
        resolved, _ = resolve_groups(entries, groups, [(OTHER, "Development", "Forbidden")])
        self.assertEqual(resolved, [[SUB, "Shared"]])

    def test_discovery_uses_explicit_subscriptions_and_reports_query_failure(self):
        accounts = [
            {"id": SUB, "name": "Production", "state": "Enabled"},
            {"id": OTHER, "name": "Development", "state": "Enabled"},
        ]
        responses = [
            subprocess.CompletedProcess([], 0, json.dumps(accounts), ""),
            subprocess.CompletedProcess([], 0, '[{"name": "Shared"}]', ""),
            subprocess.CalledProcessError(1, [], stderr="Forbidden"),
        ]
        with patch("resolve_resource_groups.subprocess.run", side_effect=responses) as run:
            groups, failures = discover_groups("az")
        self.assertEqual(groups[0]["subscription_id"], SUB)
        self.assertEqual(failures, [(OTHER, "Development", "Azure CLI failed: Forbidden")])
        self.assertEqual(run.call_args_list[1].args[0][:5], ["az", "group", "list", "--subscription", SUB])

    def test_cli_writes_analysis_ready_csv_and_preserves_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "groups.csv", root / "resolved.csv"
            original = "subscription_id,resource_group\nshared\tProduction\n"
            source.write_text(original, encoding="utf-8")
            groups = [{"resource_group": "Shared", "subscription_id": SUB, "subscription_name": "Production"}]
            with patch("resolve_resource_groups.shutil.which", return_value="az"):
                with patch("resolve_resource_groups.discover_groups", return_value=(groups, [])):
                    self.assertEqual(main(["--input", str(source), "--output", str(output)]), 0)
            with output.open(newline="") as stream:
                self.assertEqual(list(csv.reader(stream)), [
                    ["subscription_id", "resource_group"], [SUB, "Shared"],
                ])
            self.assertTrue(output.with_suffix(".review.csv").is_file())
            self.assertEqual(source.read_text(), original)
            self.assertEqual(main(["--input", str(source), "--output", str(output)]), 1)


if __name__ == "__main__":
    unittest.main()
