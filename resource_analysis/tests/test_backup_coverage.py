import io
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from http.client import InvalidURL
from unittest.mock import patch

from test_evidence import FakeClient, RESOURCE, SUB, VAULT, VM
from evidence import ArmError, backup_job_filter_time, collect_evidence
from arm_client import ArmClient


DP = f"/subscriptions/{SUB}/resourceGroups/backup/providers/Microsoft.DataProtection/backupVaults/dp"
POLICY = DP + "/backupPolicies/daily"


class CoverageClient(FakeClient):
    def __init__(self, fail_chunk=None, fail_source=None):
        super().__init__()
        self.fail_chunk = fail_chunk
        self.fail_source = fail_source
        self.chunks = 0

    def request(self, path, *, params=None):
        self.calls.append((path, params))
        if path != VAULT + "/backupconfig/vaultconfig":
            raise AssertionError(path)
        if self.fail_source == "vaultconfig":
            raise ArmError("HTTP 403")
        return {"properties": {"softDeleteFeatureState": "AlwaysON",
                               "softDeleteRetentionPeriodInDays": 45,
                               "enhancedSecurityState": "Enabled",
                               "secret": "DO_NOT_SAVE"}}

    def list_items(self, path, *, params):
        if path.endswith("/resources"):
            self.calls.append((path, params))
            return iter([{"id": VAULT, "properties": {"securitySettings": {
                "softDeleteSettings": {"softDeleteState": "Enabled",
                                       "softDeleteRetentionPeriodInDays": 30,
                                       "enhancedSecurityState": "Enabled",
                                       "secret": "DO_NOT_SAVE"},
                "immutabilitySettings": {"state": "Locked", "secret": "DO_NOT_SAVE"},
            }}}])
        if path.endswith("/providers/Microsoft.DataProtection/backupVaults"):
            self.calls.append((path, params))
            if self.fail_source == "discovery":
                raise ArmError("HTTP 403")
            return iter([{"id": DP, "properties": {"securitySettings": {
                "softDeleteSettings": {"state": "On", "retentionDurationInDays": 14, "secret": "DO_NOT_SAVE"},
                "immutabilitySettings": {"state": "Locked", "configuration": {"type": "Duration", "durationInDays": 30}},
                "encryptionSettings": {"key": "DO_NOT_SAVE"},
            }}}])
        if path.startswith(DP):
            self.calls.append((path, params))
            if path.endswith("/backupInstances"):
                if self.fail_source == "instances":
                    raise ArmError("HTTP 403")
                return iter([{"id": DP + "/backupInstances/i", "properties": {
                    "dataSourceInfo": {"resourceID": VM, "secret": "DO_NOT_SAVE"},
                    "policyInfo": {"policyId": POLICY}, "protectionStatus": {"status": "Protected"},
                    "datasourceAuthCredentials": {"password": "DO_NOT_SAVE"},
                }}])
            if path.endswith("/backupPolicies"):
                return iter([{"id": POLICY, "properties": {"policyRules": [
                    {"name": "daily", "trigger": {"schedule": {"repeatingTimeIntervals": ["R/2026-01-01T00:00:00Z/P1D"]}}},
                    {"name": "retention", "lifecycles": [{"deleteAfter": {"duration": "P30D", "secret": "DO_NOT_SAVE"}}]},
                ], "password": "DO_NOT_SAVE"}}])
            if path.endswith("/backupJobs"):
                return iter([{"id": DP + "/backupJobs/j", "properties": {
                    "startTime": (datetime.now().astimezone() - timedelta(minutes=1)).isoformat(),
                    "operation": "Backup", "status": "Completed", "secret": "DO_NOT_SAVE",
                }}])
        if path.endswith("/replicationProtectedItems"):
            self.calls.append((path, params))
            if self.fail_source == "asr":
                raise ArmError("HTTP 403")
            return iter([{"id": VAULT + "/replicationProtectedItems/r", "properties": {
                "friendlyName": "vm", "protectionState": "Protected",
                "replicationHealth": "Normal", "providerSpecificDetails": {
                    "fabricObjectId": VM, "password": "DO_NOT_SAVE",
                },
            }}])
        if path == VAULT + "/backupJobs":
            self.calls.append((path, params))
            self.chunks += 1
            if self.fail_chunk == self.chunks:
                raise ArmError("HTTP 400")
            return iter([{"id": VAULT + "/backupJobs/j", "properties": {"operation": "Backup"}}])
        return super().list_items(path, params=params)


class BackupCoverageTests(unittest.TestCase):
    def test_job_filter_dates_use_utc_and_english_am_pm(self):
        cases = [
            (datetime(2026, 11, 30, 0, 7, 46, tzinfo=timezone.utc), "2026-11-30 12:07:46 AM"),
            (datetime(2026, 11, 30, 12, 7, 46, tzinfo=timezone.utc), "2026-11-30 12:07:46 PM"),
            (datetime(2026, 11, 30, 15, 7, 46, tzinfo=timezone.utc), "2026-11-30 03:07:46 PM"),
            (datetime(2026, 12, 1, 2, 15, tzinfo=timezone(timedelta(hours=5, minutes=30))),
             "2026-11-30 08:45:00 PM"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(backup_job_filter_time(value), expected)
        with self.assertRaisesRegex(ValueError, "must have a timezone"):
            backup_job_filter_time(datetime(2026, 11, 30))

    def test_chunks_cover_window_and_duplicate_jobs_are_removed(self):
        client = CoverageClient()
        result = collect_evidence([(SUB, "workload")], [RESOURCE], client, days=15)
        calls = [params for path, params in client.calls if path == VAULT + "/backupJobs"]
        self.assertEqual(len(calls), 3)
        intervals = []
        for params in calls:
            parts = re.fullmatch(r"startTime eq '([^']+)' and endTime eq '([^']+)'", params["$filter"])
            self.assertIsNotNone(parts)
            self.assertRegex(parts[1], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (AM|PM)$")
            intervals.append(tuple(
                datetime.strptime(p, "%Y-%m-%d %I:%M:%S %p").replace(tzinfo=timezone.utc)
                for p in parts.groups()
            ))
        self.assertEqual(intervals[0][0].isoformat().replace("+00:00", "Z"), result["window_start_utc"])
        self.assertEqual(intervals[-1][1].isoformat().replace("+00:00", "Z"), result["window_end_utc"])
        self.assertTrue(all(b - a <= timedelta(days=7) for a, b in intervals))
        self.assertTrue(all(intervals[i][1] == intervals[i + 1][0] for i in range(len(intervals) - 1)))
        self.assertEqual(len(result["backup_jobs"]), 1)

    def test_failed_chunk_is_partial_and_not_zero(self):
        result = collect_evidence([(SUB, "workload"), (SUB, "backup")], [RESOURCE],
                                  CoverageClient(fail_chunk=2), days=8)
        row = next(r for r in result["coverage"] if r[0] == VAULT and r[1] == "backupJobs")
        self.assertEqual(row[2], "Partial")
        self.assertIn("HTTP 400", row[5])
        self.assertIn("not a complete count", result["resource_updates"][VAULT.casefold()]["usage_evidence"])
        self.assertEqual(len(result["backup_jobs"]), 1)

    def test_all_jobs_unavailable_does_not_report_zero(self):
        result = collect_evidence([(SUB, "workload"), (SUB, "backup")], [RESOURCE],
                                  CoverageClient(fail_chunk=1), days=1)
        row = next(r for r in result["coverage"] if r[0] == VAULT and r[1] == "backupJobs")
        self.assertEqual(row[2], "Unavailable")
        self.assertIn("not a complete count", result["resource_updates"][VAULT.casefold()]["usage_evidence"])

    def test_safe_configuration_and_failure_coverage(self):
        result = collect_evidence([(SUB, "workload")], [RESOURCE], CoverageClient(), days=1)
        records = result["recovery_configuration"]
        self.assertEqual({r["kind"] for r in records}, {"site_recovery_item", "data_protection_vault",
            "data_protection_instance", "data_protection_policy", "data_protection_job",
            "recovery_services_vault"})
        self.assertNotIn("DO_NOT_SAVE", str(result))
        vault = next(r for r in records if r["kind"] == "data_protection_vault")
        self.assertEqual((vault["soft_delete_state"], vault["immutability_state"]), ("On", "Locked"))
        self.assertIn("P30D", str(records))
        self.assertEqual(result["resource_updates"][VM.casefold()]["backup_records_present"], "yes")
        failed = collect_evidence([(SUB, "workload")], [RESOURCE], CoverageClient(fail_source="instances"), days=1)
        self.assertTrue(any(r[1] == "Data Protection backupInstances" and r[2] == "Unavailable" for r in failed["coverage"]))
        failed = collect_evidence([(SUB, "workload")], [RESOURCE], CoverageClient(fail_source="asr"), days=1)
        self.assertTrue(any(r[1] == "ASR replicationProtectedItems" and r[2] == "Unavailable" for r in failed["coverage"]))
        failed = collect_evidence([(SUB, "workload")], [RESOURCE], CoverageClient(fail_source="discovery"), days=1)
        self.assertIn("incomplete", failed["resource_updates"][VM.casefold()]["data_protection_evidence"])

    def test_recovery_services_vault_security_and_failed_config(self):
        client = CoverageClient()
        result = collect_evidence([(SUB, "workload")], [RESOURCE], client, days=1)
        vault = next(r for r in result["recovery_configuration"] if r["kind"] == "recovery_services_vault")
        self.assertEqual(vault, {
            "kind": "recovery_services_vault", "vault_id": VAULT,
            "vault_soft_delete_state": "Enabled", "vault_soft_delete_retention_days": 30,
            "vault_enhanced_security_state": "Enabled", "immutability_state": "Locked",
            "backup_soft_delete_feature_state": "AlwaysON", "backup_soft_delete_retention_days": 45,
            "backup_enhanced_security_state": "Enabled",
        })
        self.assertIn((VAULT + "/backupconfig/vaultconfig", {"api-version": "2025-08-01"}), client.calls)
        self.assertNotIn("DO_NOT_SAVE", str(result))
        failed = collect_evidence([(SUB, "workload")], [RESOURCE], CoverageClient(fail_source="vaultconfig"), days=1)
        vault = next(r for r in failed["recovery_configuration"] if r["kind"] == "recovery_services_vault")
        self.assertEqual(vault["immutability_state"], "Locked")
        self.assertEqual(vault["backup_soft_delete_feature_state"], "Unavailable")
        self.assertTrue(any(r[1] == "Recovery Services backupconfig/vaultconfig" and r[2] == "Unavailable"
                            for r in failed["coverage"]))

    def test_recovery_services_missing_security_is_not_disabled(self):
        result = collect_evidence([(SUB, "workload")], [RESOURCE], FakeClient(), days=1)
        vault = next(r for r in result["recovery_configuration"] if r["kind"] == "recovery_services_vault")
        self.assertEqual(vault["immutability_state"], "Not returned")
        self.assertEqual(vault["backup_soft_delete_feature_state"], "Not returned")

    def test_arm_pagination_and_mid_page_failure_retains_partial_jobs(self):
        client = CoverageClient()
        arm = ArmClient(lambda: "unused")
        def request(path, *, params=None):
            if "page=2" in path:
                raise ArmError("HTTP 403")
            return {"value": [{"id": VAULT + "/backupJobs/j", "properties": {"operation": "Backup"}}],
                    "nextLink": "https://management.azure.com/next?page=2"}
        original = client.list_items
        def list_items(path, *, params):
            if path == VAULT + "/backupJobs":
                return arm.list_items(path, params=params)
            return original(path, params=params)
        with patch.object(arm, "request", side_effect=request), patch.object(client, "list_items", side_effect=list_items):
            result = collect_evidence([(SUB, "workload")], [RESOURCE], client, days=1)
        self.assertEqual(len(result["backup_jobs"]), 1)
        self.assertTrue(any(r[1] == "backupJobs" and r[2] == "Partial" for r in result["coverage"]))

    def test_arm_pagination_reads_all_job_pages(self):
        client = CoverageClient()
        arm = ArmClient(lambda: "unused")
        def request(path, *, params=None):
            if "page=2" in path:
                return {"value": [{"id": VAULT + "/backupJobs/second", "properties": {}}]}
            return {"value": [{"id": VAULT + "/backupJobs/first", "properties": {}}],
                    "nextLink": "https://management.azure.com/next?page=2"}
        original = client.list_items
        def list_items(path, *, params):
            if path == VAULT + "/backupJobs":
                return arm.list_items(path, params=params)
            return original(path, params=params)
        with patch.object(arm, "request", side_effect=request), patch.object(client, "list_items", side_effect=list_items):
            result = collect_evidence([(SUB, "workload")], [RESOURCE], client, days=1)
        self.assertEqual(len(result["backup_jobs"]), 2)

    def test_invalid_data_protection_job_page_retains_partial_evidence(self):
        client = CoverageClient()
        arm = ArmClient(lambda: "unused")
        job_id = DP + "/backupJobs/first"
        first_page = {
            "value": [{"id": job_id, "properties": {
                "startTime": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                "operation": "Backup", "status": "Completed",
            }}],
            "nextLink": "https://management.azure.com/next?$skiptoken=first second",
        }
        original = client.list_items

        def list_items(path, *, params):
            if path == DP + "/backupJobs":
                return arm.list_items(path, params=params)
            return original(path, params=params)

        with patch.object(client, "list_items", side_effect=list_items), \
                patch.object(arm.opener, "open", side_effect=[
                    io.BytesIO(json.dumps(first_page).encode()), InvalidURL("PRIVATE-CONTINUATION-TOKEN"),
                ]):
            result = collect_evidence([(SUB, "workload")], [RESOURCE], client, days=1)
        coverage = next(row for row in result["coverage"] if row[1] == "Data Protection backupJobs")
        self.assertEqual(coverage[2], "Partial")
        self.assertTrue(any(row.get("id") == job_id for row in result["recovery_configuration"]))
        self.assertEqual(len(result["activity"]), 2)
        self.assertNotIn("PRIVATE-CONTINUATION-TOKEN", str(result))


if __name__ == "__main__":
    unittest.main()
