import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis import create_report, main, read_table


SUB = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows(rows)


class AnalysisTests(unittest.TestCase):
    def test_cli_defaults_to_resolved_groups_without_reading_legacy_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_csv(root / "resource_groups.resolved.csv", [
                ["subscription_id", "resource_group"], [SUB, "resolved-rg"],
            ])
            (root / "resource_groups.csv").write_text("invalid legacy input", encoding="utf-8")
            (root / "resource_groups.example.csv").write_text("invalid example input", encoding="utf-8")
            write_csv(root / "resources.csv", [
                ["subscription_id", "resource_group", "resource_name", "resource_type"],
                [SUB, "resolved-rg", "app", "Microsoft.Web/sites"],
                [SUB, "unselected-rg", "other-app", "Microsoft.Web/sites"],
            ])
            with patch("analysis.ROOT", root):
                self.assertEqual(main([]), 0)
            book = load_workbook(root / "resource_assessment.xlsx")
            self.assertEqual(book["Resource assessment"].max_row, 2)
            self.assertEqual(book["Resource assessment"]["B2"].value, "resolved-rg")
            book.close()

    def test_scoped_report_flags_shared_resources_and_unknowns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            write_csv(groups, [
                ["Subscription ID", "Resource group"],
                [SUB, "Example-RG"], [SUB, "No-Export"], [OTHER, "Example-RG"],
            ])
            write_csv(resources, [
                ["Subscription ID", "Resource group", "Name", "Type", "Owner", "Tags", "Migration status",
                 "What it does", "Usage evidence", "Last activity"],
                [SUB, "example-rg", "vnet", "Microsoft.Network/virtualNetworks", "Team A",
                 '{"ApplicationOwner":"Team B"}', "Completed", "Shared connectivity",
                 "Peering recorded in export", "2026-11-01: flow report"],
                [SUB, "Example-RG", "=unsafe", "Microsoft.Compute/virtualMachines", "", "", "In progress"],
                [OTHER, "Example-RG", "app", "Microsoft.Web/sites", "", "", ""],
                [OTHER, "Not-selected", "excluded", "Microsoft.Web/sites", "", "", ""],
            ])
            self.assertEqual(create_report(groups, resources, output), (3, 3))
            book = load_workbook(output)
            detail = list(book["Resource assessment"].values)
            summary = list(book["RG summary"].values)
            metrics = list(book["RG metrics"].values)
            self.assertEqual(book.sheetnames[0], "RG summary")
            self.assertEqual(summary[0], ("RG", "What it does", "Usage evidence", "Last activity", "Subscription ID"))
            self.assertIn("vnet: Shared connectivity", summary[1][1])
            self.assertIn("=unsafe: Microsoft.Compute/virtualMachines (purpose not supplied)", summary[1][1])
            self.assertIn("vnet: Peering recorded in export", summary[1][2])
            self.assertIn("Not supplied for 1 of 2 resource(s).", summary[1][2])
            self.assertIn("vnet: 2026-11-01: flow report", summary[1][3])
            self.assertEqual(summary[1][4], SUB)
            self.assertEqual(summary[3][4], OTHER)
            self.assertIn("no matching resources", summary[2][1])
            self.assertIn("Not supplied for 1 of 1 resource(s).", summary[3][3])
            self.assertEqual(detail[1][5:7], ("Team A; Team B", "Owner column; Tag: ApplicationOwner"))
            self.assertEqual(detail[1][10], "Wait for migration or dependency review")
            self.assertIn("Multiple owner candidates", detail[1][11])
            self.assertEqual(detail[2][2], "'=unsafe")
            self.assertIn("Migration is marked incomplete", detail[2][11])
            self.assertEqual(detail[3][10], "Needs investigation")
            self.assertEqual(metrics[2][2], 0)
            self.assertIn("No matching resources", metrics[2][6])
            self.assertEqual(metrics[3][2], 1)
            self.assertNotIn("safe for immediate", str(detail).lower())
            book.close()

    def test_xlsx_input_and_reject_formula(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "groups.xlsx"
            book = Workbook()
            book.active.append(["subscription_id", "resource_group"])
            book.active.append([SUB, "example"])
            book.save(path)
            self.assertEqual(len(read_table(path, {"subscription_id", "resource_group"})), 1)
            book.active["B2"] = "=1+1"
            book.save(path)
            with self.assertRaisesRegex(ValueError, "formulas"):
                read_table(path, {"subscription_id", "resource_group"})

    def test_long_resource_group_summary_points_to_full_resource_details(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "large-rg"]])
            evidence = "x" * 100
            write_csv(resources, [
                ["subscription_id", "resource_group", "resource_name", "resource_type", "usage_evidence"],
                *[[SUB, "large-rg", f"vm-{index}", "Microsoft.Compute/virtualMachines", evidence]
                  for index in range(400)],
            ])

            self.assertEqual(create_report(groups, resources, output), (1, 400))
            book = load_workbook(output)
            summary = book["RG summary"]["C2"].value
            detail = book["Resource assessment"]
            self.assertIn("exceeds Excel's 32,767-character cell limit", summary)
            self.assertEqual(detail["Q2"].value, evidence)
            self.assertEqual(detail["Q401"].value, evidence)
            book.close()

    def test_dependency_discovery_adds_edges_without_changing_assessment_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            resource_id = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm"
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "rg"]])
            write_csv(resources, [
                ["subscription_id", "resource_group", "resource_name", "resource_type", "resource_id"],
                [SUB, "rg", "vm", "Microsoft.Compute/virtualMachines", resource_id],
            ])
            edge = [
                SUB, resource_id, "Microsoft.Compute/virtualMachines", "vm",
                "Network interface association", "properties.networkProfile.networkInterfaces[0].id",
                resource_id + "/networkInterfaces/nic", "Microsoft.Network/networkInterfaces",
                "nic", "Returned by Azure Resource Graph",
            ]
            collected = {
                "edges": [edge],
                "coverage": [[SUB, "Azure Resource Graph", "Available", 2, 1, "References scanned."]],
            }

            with patch("dependencies.collect_dependencies", return_value=collected):
                self.assertEqual(
                    create_report(groups, resources, output, collect_dependencies_live=True),
                    (1, 1),
                )

            book = load_workbook(output)
            self.assertEqual(
                list(book["Resource assessment"].values)[0][8],
                "Dependency notes",
            )
            self.assertIn("1 outbound, 0 inbound", book["Resource assessment"]["I2"].value)
            self.assertEqual(book["Dependencies"]["A2"].value, SUB)
            self.assertEqual(book["Dependency coverage"]["D2"].value, 2)
            book.close()
            snapshot = json.loads(output.with_suffix(".evidence.json").read_text())
            self.assertEqual(snapshot["dependencies"], [edge])

    def test_decommission_sheet_explains_network_subnet_references_and_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            vnet = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/hub"
            nic = f"/subscriptions/{SUB}/resourceGroups/workload/providers/Microsoft.Network/networkInterfaces/nic"
            vm = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm"
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "rg"], [OTHER, "empty"]])
            write_csv(resources, [
                ["subscription_id", "resource_group", "resource_name", "resource_type", "resource_id"],
                [SUB, "rg", "hub", "Microsoft.Network/virtualNetworks", vnet],
                [SUB, "rg", "vm", "Microsoft.Compute/virtualMachines", vm],
            ])
            edge = [SUB, nic, "Microsoft.Network/networkInterfaces", "nic", "Subnet association",
                    "properties.ipConfigurations[0].subnet.id", vnet + "/subnets/app", "", "",
                    "Not returned (unindexed or inaccessible)"]
            collected = {"edges": [edge], "coverage": [
                [SUB, "Azure Resource Graph", "Available", 2, 1, "References scanned."],
                [OTHER, "Azure Resource Graph", "Unavailable", 0, 0, "Access denied."],
            ]}
            with patch("dependencies.collect_dependencies", return_value=collected):
                create_report(groups, resources, output, collect_dependencies_live=True)
            book = load_workbook(output)
            rows = list(book["Decommission assessment"].values)
            self.assertEqual(rows[0][:3], ("Infrastructure area", "Finding", "Assessment"))
            self.assertIn("Subnet reference: Subnet association - nic", rows[1][1])
            self.assertIn("Hold", rows[1][2])
            self.assertIn("do not establish traffic", rows[1][1])
            self.assertIn("No configured references found", rows[2][1])
            self.assertIn("Insufficient evidence", rows[2][2])
            self.assertIn("external consumers", rows[2][7])
            self.assertIn("No matching resources", rows[3][1])
            self.assertIsNone(rows[1][9])
            book.close()

    def test_decommission_sheet_offline_does_not_infer_disuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "rg"]])
            write_csv(resources, [
                ["subscription_id", "resource_group", "resource_name", "resource_type", "usage_evidence"],
                [SUB, "rg", "=firewall", "Microsoft.Network/networkSecurityGroups", "No metrics supplied"],
            ])
            create_report(groups, resources, output)
            book = load_workbook(output)
            row = list(book["Decommission assessment"].values)[1]
            self.assertEqual(row[0], "'=firewall")
            self.assertIn("not established", row[1])
            self.assertIn("No metrics supplied", row[1])
            self.assertIn("Insufficient evidence", row[2])
            self.assertIn("not collected", row[7])
            book.close()

    def test_rejects_mismatched_id_and_invalid_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "rg"]])
            rows = [
                ["subscription_id", "resource_group", "resource_name", "resource_type", "resource_id", "tags"],
                [SUB, "rg", "vm", "Microsoft.Compute/virtualMachines",
                 f"/subscriptions/{OTHER}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm", ""],
            ]
            write_csv(resources, rows)
            with self.assertRaisesRegex(ValueError, "resource_id does not match"):
                create_report(groups, resources, output)
            rows[1][4] = ""
            rows[1][5] = "not json"
            write_csv(resources, rows)
            with self.assertRaisesRegex(ValueError, "tags must be a JSON object"):
                create_report(groups, resources, output)

    def test_placeholder_and_existing_output_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            write_csv(groups, [["subscription_id", "resource_group"], ["REPLACE_WITH_SUBSCRIPTION_ID", "rg"]])
            write_csv(resources, [["subscription_id", "resource_group", "resource_name", "resource_type"],
                                  [SUB, "rg", "vm", "Microsoft.Compute/virtualMachines"]])
            with self.assertRaisesRegex(ValueError, "subscription_id must be a UUID"):
                create_report(groups, resources, output)
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "rg"]])
            output.write_bytes(b"existing")
            with self.assertRaisesRegex(ValueError, "already exists"):
                create_report(groups, resources, output)
            self.assertEqual(output.read_bytes(), b"existing")

    def test_cli_writes_workbook_from_csv_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            write_csv(groups, [["subscription_id", "resource_group"], [SUB, "rg"]])
            write_csv(resources, [["subscription_id", "resource_group", "resource_name", "resource_type"],
                                  [SUB, "rg", "vault", "Microsoft.RecoveryServices/vaults"]])
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "analysis.py"),
                 "--groups", str(groups), "--resources", str(resources), "--output", str(output)],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("1 resource groups, 1 matching resources", result.stdout)
            book = load_workbook(output)
            self.assertEqual(book["Resource assessment"]["K2"].value, "Wait for migration or dependency review")
            book.close()


if __name__ == "__main__":
    unittest.main()
