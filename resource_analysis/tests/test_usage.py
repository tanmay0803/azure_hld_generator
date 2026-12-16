import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis import create_report, main
from arm_client import ArmError
from usage import collect_alert_contacts, collect_logs, collect_usage, summarize_metric


SUB = "11111111-1111-4111-8111-111111111111"
APP = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/app"
RESOURCE = {"subscription_id": SUB, "resource_group": "rg", "resource_name": "app",
            "resource_type": "Microsoft.Web/sites", "resource_id": APP}


class UsageClient:
    def __init__(self, fail_second_chunk=False):
        self.fail_second_chunk = fail_second_chunk
        self.metric_calls = 0
        self.read_posts = []

    def list_items(self, path, *, params):
        if path.endswith("/metricDefinitions"):
            return iter([{"name": {"value": "Requests"}, "unit": "Count",
                          "supportedAggregationTypes": ["Total"]}])
        if path.endswith("/backups"):
            return iter([{"name": "backup", "properties": {
                "status": "Succeeded", "created": "2026-11-29T00:00:00Z",
                "storageAccountUrl": "SECRET-SAS", "connectionString": "SECRET-CONNECTION",
            }}])
        return iter([])

    def request(self, path, *, params, body=None):
        if body is not None:
            self.read_posts.append(path)
        if path.endswith("/metrics"):
            self.metric_calls += 1
            if self.fail_second_chunk and self.metric_calls == 2:
                raise ArmError("Azure Resource Manager returned HTTP 403")
            return {"interval": "PT1H", "value": [{
                "name": {"value": "Requests"},
                "timeseries": [{"data": [
                    {"timeStamp": "2026-11-29T00:00:00Z", "total": 0},
                    {"timeStamp": "2026-11-29T01:00:00Z", "total": 5},
                    {"timeStamp": "2026-11-29T02:00:00Z", "total": None},
                ]}],
            }]}
        return {"properties": {"state": "Running", "enabled": True,
                               "storageAccountUrl": "SECRET-SAS", "password": "SECRET-PASSWORD",
                               "backupSchedule": {"frequencyInterval": 1, "frequencyUnit": "Day"}}}


class UsageTests(unittest.TestCase):
    def test_alert_contacts_include_exact_and_broad_scopes_without_claiming_ownership(self):
        prefix = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Insights/"
        group_id = prefix + "actionGroups/team"
        alert_id = prefix + "metricAlerts/alert"
        group = {**RESOURCE, "resource_id": group_id, "resource_type": "Microsoft.Insights/actionGroups"}
        alert = {**RESOURCE, "resource_id": alert_id, "resource_type": "Microsoft.Insights/metricAlerts"}

        class Client:
            def request(self, path, *, params):
                if path == group_id:
                    return {"properties": {"enabled": False, "emailReceivers": [
                        {"emailAddress": "team@example.invalid", "secret": "never-export"},
                    ]}}
                return {"properties": {
                    "enabled": True, "scopes": [APP, f"/subscriptions/{SUB}/resourceGroups/rg"],
                    "targetResourceTypes": ["Microsoft.Web/sites"],
                    "actions": [{"actionGroupId": group_id}],
                }}

        rows, coverage = collect_alert_contacts([RESOURCE, group, alert], Client())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], APP)
        self.assertEqual(rows[0][4], "Exact resource")
        self.assertEqual(rows[0][6], "False")
        self.assertEqual(rows[0][7], "team@example.invalid")
        self.assertIn("not verified resource owners", rows[0][8])
        self.assertNotIn("never-export", json.dumps(rows))
        self.assertEqual(len(coverage), 2)

    def test_external_action_group_and_failed_alert_are_reported(self):
        prefix = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Insights/"
        alert = {**RESOURCE, "resource_id": prefix + "metricAlerts/alert", "resource_type": "Microsoft.Insights/metricAlerts"}
        external = f"/subscriptions/{SUB}/resourceGroups/other/providers/Microsoft.Insights/actionGroups/team"
        class Client:
            def request(self, path, *, params):
                return {"properties": {"scopes": [f"/subscriptions/{SUB}/resourceGroups/rg"],
                                       "actions": [{"actionGroupId": external}]}}
        rows, _ = collect_alert_contacts([RESOURCE, alert], Client())
        app_row = next(row for row in rows if row[0] == APP)
        self.assertEqual(app_row[4], "Broader scope; potential match")
        self.assertIn("recipients unknown", app_row[8])
        class FailureClient:
            def request(self, path, *, params):
                raise ArmError("forbidden")
        rows, coverage = collect_alert_contacts([RESOURCE, alert], FailureClient())
        self.assertEqual(rows, [])
        self.assertEqual(coverage[0][2], "Unavailable")

    def test_metrics_and_backup_config_preserve_evidence_without_secrets(self):
        client = UsageClient()
        result = collect_usage([RESOURCE], client=client, days=8)
        row = result["usage_metrics"][0]
        self.assertEqual(row[8:11], [2, 1, 1])
        self.assertEqual(row[14], "Available")
        self.assertIn("Sum of returned totals: 5", row[11])
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertEqual(client.read_posts, [APP + "/config/backup/list"])
        self.assertEqual(result["resource_updates"][APP.casefold()]["usage_metric_nonzero"], "yes")
        self.assertTrue(any(r[1] == "Metric: Http5xx" and r[2] == "Not advertised" for r in result["usage_coverage"]))
        self.assertTrue(any(r[1] == "Guest/application/flow log evidence" and r[2] == "Not collected"
                            for r in result["usage_coverage"]))

    def test_partial_metric_windows_are_not_reported_complete(self):
        result = collect_usage([RESOURCE], client=UsageClient(fail_second_chunk=True), days=8)
        self.assertEqual(result["usage_metrics"][0][14], "Partial")
        self.assertIn("HTTP 403", result["usage_metrics"][0][15])

    def test_missing_values_are_not_zero_and_dimensions_are_rejected(self):
        stats = summarize_metric({"timeseries": [{"data": [
            {"timeStamp": "t1"}, {"timeStamp": "t2", "average": None},
        ]}]}, "Average")
        self.assertEqual(stats, [0, 0, 0, "", "", "", "No data"])
        zero = summarize_metric({"timeseries": [{"data": [{"timeStamp": "t", "average": 0}]}]}, "Average")
        self.assertEqual(zero[:3], [1, 1, 0])
        with self.assertRaisesRegex(ArmError, "dimensioned"):
            summarize_metric({"timeseries": [{"metadatavalues": [{"name": "instance"}]}]}, "Total")

    def test_report_adds_checklist_and_live_usage_without_changing_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "result.xlsx"
            with groups.open("w", newline="") as stream:
                csv.writer(stream).writerows([["subscription_id", "resource_group"], [SUB, "rg"]])
            with resources.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=[*RESOURCE, "confirmed_owner", "usage_evidence"])
                writer.writeheader()
                writer.writerow({**RESOURCE, "confirmed_owner": "Team A", "usage_evidence": "Export evidence"})
            before = resources.read_bytes()
            usage = collect_usage([RESOURCE], client=UsageClient(), days=1)
            usage["alert_contacts"] = [[APP, RESOURCE["resource_type"], "alert", "True", "Exact resource",
                                        "group", "True", "=unsafe@example.invalid", "contact only"]]
            evidence = {
                "activity": [], "backups": [], "backup_jobs": [], "coverage": [],
                "resource_updates": {}, "recovery_configuration": [],
            }
            plan = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/serverfarms/plan"
            dependencies = {"edges": [[SUB, APP, "Microsoft.Web/sites", "app", "Hosting plan",
                                       "properties.serverFarmId", plan, "Microsoft.Web/serverfarms",
                                       "plan", "Returned by Azure Resource Graph"]], "coverage": []}
            with patch("usage.collect_usage", return_value=usage), \
                    patch("evidence.collect_evidence", return_value=evidence), \
                    patch("dependencies.collect_dependencies", return_value=dependencies):
                self.assertEqual(main(["--groups", str(groups), "--resources", str(resources),
                                       "--output", str(output), "--collect-evidence", "--collect-dependencies",
                                       "--collect-usage", "--days", "1"]), 0)
            self.assertEqual(resources.read_bytes(), before)
            book = load_workbook(output)
            self.assertEqual(book["Decision checklist"]["D2"].value, "Team A")
            self.assertIn("migration_approval", book["Decision checklist"]["N2"].value)
            self.assertIn("Export evidence", book["Resource assessment"]["Q2"].value)
            self.assertIn("Requests", book["Resource assessment"]["Q2"].value)
            self.assertEqual(book["Resource assessment"]["K2"].value, "Wait for migration or dependency review")
            self.assertIn("Service configuration", book.sheetnames)
            self.assertEqual(book["Dependencies"]["I2"].value, "plan")
            self.assertIn("configured arm references", book["RG summary"]["H2"].value.casefold())
            self.assertEqual(book["Usage metrics"].max_row, 2)
            self.assertEqual(book["Alert contacts"]["H2"].value, "'=unsafe@example.invalid")
            self.assertEqual(book["Resource type coverage"]["B2"].value, 1)
            self.assertEqual(book["Resource type coverage"]["D2"].value, 1)
            self.assertEqual(book["RG summary"]["A2"].fill.fgColor.rgb, "00C6EFCE")
            self.assertIn("Hold", book["RG summary"]["F2"].value)
            self.assertIn("App backup schedule", book["RG summary"]["I2"].value)
            review = list(book["Decommission assessment"].values)[1]
            self.assertIn("Hold", review[2])
            self.assertIn("Usage checks:", review[7])
            self.assertIn("Requested usage window:", review[7])
            self.assertIn("Export evidence", review[1])
            book.close()
            snapshot = json.loads(output.with_suffix(".evidence.json").read_text())
            self.assertEqual(snapshot["usage_metrics"], usage["usage_metrics"])
            self.assertEqual(snapshot["alert_contacts"][0][7], "=unsafe@example.invalid")
            self.assertEqual(snapshot["dependencies"], dependencies["edges"])
            self.assertIn("recovery_configuration", snapshot)

    def test_storage_service_usage_rolls_up_to_parent_account(self):
        account = {
            **RESOURCE, "resource_type": "Microsoft.Storage/storageAccounts",
            "resource_id": f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/store",
        }

        class StorageClient(UsageClient):
            def list_items(self, path, *, params):
                if path.endswith("/metricDefinitions"):
                    return iter([{"name": {"value": "Transactions"}, "unit": "Count",
                                  "supportedAggregationTypes": ["Total"]}])
                return iter([])

            def request(self, path, *, params, body=None):
                response = super().request(path, params=params, body=body)
                if path.endswith("/metrics"):
                    response["value"][0]["name"]["value"] = "Transactions"
                return response

        result = collect_usage([account], client=StorageClient(), days=1)
        update = result["resource_updates"][account["resource_id"].casefold()]
        self.assertIn("blobservices", update["usage_evidence"])
        self.assertIn("fileservices", update["usage_evidence"])
        self.assertEqual(update["usage_metric_nonzero"], "yes")

    def test_invalid_workspace_fails_before_network_calls(self):
        client = UsageClient()
        with patch.object(client, "list_items") as request:
            with self.assertRaises(ValueError):
                collect_usage([RESOURCE], client=client, workspaces=["invalid-workspace"])
        request.assert_not_called()

    def test_existing_logs_keep_missing_tables_and_empty_results_distinct(self):
        result = {"log_evidence": []}
        coverage_rows = []
        rows = [{"ResourceId": APP, "Events": 3, "Latest": "2026-11-29T00:00:00Z"}]
        replies = [SimpleNamespace(stdout=json.dumps(rows)), SimpleNamespace(stdout="[]")]
        replies.extend([OSError("table unavailable")] * 6)
        with patch("shutil.which", return_value="az"):
            with patch("usage.subprocess.run", side_effect=replies) as run:
                collect_logs([SUB], [RESOURCE], 90, result, lambda *row: coverage_rows.append(row))
        self.assertEqual(result["log_evidence"][0][2:5], [APP, 3, rows[0]["Latest"]])
        self.assertEqual([row[2] for row in coverage_rows], ["Available", "Available"] + ["Unavailable"] * 6)
        self.assertIn(APP.casefold(), run.call_args_list[0].args[0][7])

    def test_recovery_records_survive_report_and_require_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "result.xlsx"
            with groups.open("w", newline="") as stream:
                csv.writer(stream).writerows([["subscription_id", "resource_group"], [SUB, "rg"]])
            with resources.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=RESOURCE)
                writer.writeheader()
                writer.writerow(RESOURCE)
            evidence = {
                "activity": [], "backups": [], "backup_jobs": [], "coverage": [],
                "resource_updates": {APP.casefold(): {"data_protection_evidence": "Daily retained recovery points",
                                                    "backup_records_present": "yes"}},
                "recovery_configuration": [{"kind": "site_recovery_item", "source_id": APP,
                                             "vault_id": "vault", "id": "replica"}],
            }
            with patch("evidence.collect_evidence", return_value=evidence):
                create_report(groups, resources, output, collect_live=True)
            book = load_workbook(output)
            self.assertEqual(book["Recovery configuration"]["C2"].value, APP)
            self.assertIn("Daily retained", book["Resource assessment"]["S2"].value)
            self.assertIn("ASR", book["Resource assessment"]["L2"].value)
            self.assertEqual(book["Resource assessment"]["K2"].value, "Wait for migration or dependency review")
            book.close()
            self.assertEqual(json.loads(output.with_suffix(".evidence.json").read_text())["recovery_configuration"],
                             evidence["recovery_configuration"])

    def test_log_workspace_requires_usage_flag(self):
        with self.assertRaises(SystemExit) as error:
            main(["--log-workspace", SUB])
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
