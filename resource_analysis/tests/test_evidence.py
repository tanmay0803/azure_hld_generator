import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis import create_report
from evidence import ArmError, caller_type, collect_evidence


SUB = "11111111-1111-4111-8111-111111111111"
VM = f"/subscriptions/{SUB}/resourceGroups/workload/providers/Microsoft.Compute/virtualMachines/vm"
VAULT = f"/subscriptions/{SUB}/resourceGroups/backup/providers/Microsoft.RecoveryServices/vaults/vault"
POLICY = VAULT + "/backupPolicies/daily"
RESOURCE = {"subscription_id": SUB, "resource_group": "workload", "resource_name": "vm",
            "resource_type": "Microsoft.Compute/virtualMachines", "resource_id": VM}


class FakeClient:
    def __init__(self, fail_items=False):
        self.fail_items = fail_items
        self.calls = []

    def request(self, path, *, params=None):
        self.calls.append((path, params))
        if path == VAULT + "/backupconfig/vaultconfig":
            return {"properties": {}}
        raise AssertionError(path)

    def list_items(self, path, *, params):
        self.calls.append((path, params))
        if "/eventtypes/" in path:
            return iter([
                {"resourceId": VM, "eventTimestamp": "2026-11-29T10:00:00Z",
                 "caller": "user@example.invalid", "claims": {"idtyp": "user"},
                 "operationName": {"value": "Microsoft.Compute/virtualMachines/start/action"},
                 "status": {"value": "Succeeded"}},
                {"resourceId": VM + "/extensions/extension", "eventTimestamp": "2026-11-29T11:00:00Z",
                 "caller": "app-id", "claims": {"idtyp": "app"}},
                {"resourceId": VM + "-other", "eventTimestamp": "2026-11-29T12:00:00Z"},
            ])
        if path.endswith("/resources"):
            return iter([{"id": VAULT}])
        if path.endswith("/providers/Microsoft.DataProtection/backupVaults"):
            return iter([])
        if path.endswith("/replicationProtectedItems"):
            return iter([])
        if path.endswith("/backupProtectedItems"):
            if self.fail_items:
                raise ArmError("Azure Resource Manager returned HTTP 403")
            return iter([{"properties": {
                "sourceResourceId": VM, "friendlyName": "vm", "protectionState": "Protected",
                "policyId": POLICY, "lastBackupTime": "2026-11-29T02:00:00Z",
                "lastBackupStatus": "Completed", "lastRecoveryPoint": "2026-11-29T02:00:00Z",
            }}])
        if path.endswith("/backupPolicies"):
            return iter([{"id": POLICY, "properties": {
                "timeZone": "UTC", "schedulePolicy": {"scheduleRunFrequency": "Daily"},
                "retentionPolicy": {"dailySchedule": {"retentionDuration": {"count": 30, "durationType": "Days"}}},
            }}])
        if path.endswith("/backupJobs"):
            return iter([{"id": VAULT + "/backupJobs/job", "properties": {
                "entityFriendlyName": "vm", "operation": "Backup", "status": "Completed",
                "startTime": "2026-11-29T02:00:00Z",
            }}])
        raise AssertionError(path)


class EvidenceTests(unittest.TestCase):
    def test_activity_and_backup_evidence_are_resource_scoped(self):
        client = FakeClient()
        result = collect_evidence([(SUB, "workload")], [RESOURCE], client=client)
        self.assertEqual(len(result["activity"]), 2)
        self.assertEqual(result["activity"][0][3], "Application")
        self.assertEqual(result["activity"][1][3], "User (token claims)")
        update = result["resource_updates"][VM.casefold()]
        self.assertEqual(update["recent_user_activity"], "yes")
        self.assertEqual(update["backup_records_present"], "yes")
        self.assertIn('"scheduleRunFrequency": "Daily"', update["backup_evidence"])
        self.assertIn("Completed", update["backup_evidence"])
        self.assertEqual(len(result["backup_jobs"]), 1)
        self.assertTrue(all(row[2] == "Available" for row in result["coverage"]))

    def test_activity_is_collected_for_non_vm_resources(self):
        resource = {**RESOURCE, "resource_type": "Microsoft.Web/sites", "resource_name": "app"}
        result = collect_evidence([(SUB, "workload")], [resource], client=FakeClient())
        self.assertEqual(len(result["resource_activity"]), 2)
        self.assertEqual(result["activity"], [])
        self.assertIn("2 resource/child management events", result["resource_updates"][VM.casefold()]["usage_evidence"])
        self.assertTrue(any(row[1] == "Resource Activity Log" for row in result["coverage"]))

    def test_child_activity_is_assigned_to_most_specific_inventoried_resource(self):
        child_id = VM + "/extensions/extension"
        child = {**RESOURCE, "resource_id": child_id, "resource_type": "Microsoft.Compute/virtualMachines/extensions"}
        result = collect_evidence([(SUB, "workload")], [RESOURCE, child], client=FakeClient())
        self.assertEqual(len(result["resource_activity"]), 2)
        self.assertEqual(len(result["activity"]), 1)
        self.assertIn("1 resource/child management events", result["resource_updates"][VM.casefold()]["usage_evidence"])
        self.assertIn("1 resource/child management events", result["resource_updates"][child_id.casefold()]["usage_evidence"])

    def test_query_failure_is_not_reported_as_no_backup(self):
        result = collect_evidence([(SUB, "workload")], [RESOURCE], client=FakeClient(fail_items=True))
        self.assertIn("coverage incomplete", result["resource_updates"][VM.casefold()]["backup_evidence"])
        self.assertTrue(any(row[2] == "Unavailable" for row in result["coverage"]))
        self.assertNotIn("backup_records_present", result["resource_updates"][VM.casefold()])

    def test_caller_string_does_not_prove_user_identity(self):
        self.assertEqual(caller_type({"caller": "looks-like-user@example.invalid"}), "Unknown")
        self.assertEqual(caller_type({"claims": {"idtyp": "app",
                         "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn": "user"}}), "Application")
        with self.assertRaisesRegex(ValueError, "between 1 and 90"):
            collect_evidence([], [], client=FakeClient(), days=91)

    def test_live_report_preserves_inputs_and_writes_evidence_sheets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups, resources, output = root / "groups.csv", root / "resources.csv", root / "report.xlsx"
            with groups.open("w", newline="") as stream:
                csv.writer(stream).writerows([["subscription_id", "resource_group"], [SUB, "workload"]])
            with resources.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(RESOURCE))
                writer.writeheader()
                writer.writerow(RESOURCE)
            before = resources.read_bytes()
            result = collect_evidence([(SUB, "workload")], [RESOURCE], client=FakeClient())
            with patch("evidence.collect_evidence", return_value=result):
                create_report(groups, resources, output, collect_live=True)
            self.assertEqual(resources.read_bytes(), before)
            self.assertTrue(output.with_suffix(".evidence.json").is_file())
            book = load_workbook(output)
            self.assertIn("VM activity", book.sheetnames)
            self.assertIn("Evidence coverage", book.sheetnames)
            self.assertEqual(book["Resource assessment"]["K2"].value, "Wait for migration or dependency review")
            self.assertIn("Daily", book["Resource assessment"]["S2"].value)
            self.assertIsNone(book["Resource assessment"]["F2"].value)
            book.close()


if __name__ == "__main__":
    unittest.main()
