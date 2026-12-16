import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.update_manager import (
    QUERIES, build_update_manager_report, collect_update_manager, render_update_manager,
)


ROOT = "/subscriptions/test/resourceGroups/rg/providers"
VM = ROOT + "/Microsoft.Compute/virtualMachines/vm-one"
ARC = ROOT + "/Microsoft.HybridCompute/machines/arc-one"
CONFIG = ROOT + "/Microsoft.Maintenance/maintenanceConfigurations/monthly"


def section(records):
    return {"status": "Collected", "records": records}


def sample_subscription():
    return {
        "display_name": "Production",
        "inventory": {"update_manager": {
            "assessments": section([
                {"id": VM + "/patchAssessmentResults/latest",
                 "properties": {"lastModifiedDateTime": "2026-12-01T10:00:00Z",
                                "availablePatchCountByClassification": {"security": 3},
                                "rebootPending": False}},
                {"id": ARC + "/patchAssessmentResults/latest",
                 "properties": {"lastModifiedDateTime": "2026-12-02T10:00:00Z",
                                "availablePatchCountByClassification": {"critical": 1}}},
            ]),
            "installations": section([
                {"id": VM + "/patchInstallationResults/old",
                 "properties": {"lastModifiedDateTime": "2026-11-01T10:00:00Z", "status": "Failed"}},
                {"id": VM + "/patchInstallationResults/new",
                 "properties": {"lastModifiedDateTime": "2026-12-02T10:00:00Z",
                                "status": "Succeeded", "installedPatchCount": 2}},
                {"id": ARC + "/patchInstallationResults/new",
                 "properties": {"lastModifiedDateTime": "2026-12-03T10:00:00Z", "status": "Failed"}},
            ]),
            "schedules": section([
                {"id": CONFIG, "name": "monthly", "properties": {
                    "maintenanceScope": "InGuestPatch",
                    "maintenanceWindow": {"startDateTime": "2026-12-01 02:00", "timeZone": "UTC",
                                          "recurEvery": "Month", "duration": "03:00"},
                }},
            ]),
            "assignments": section([
                {"name": "direct", "properties": {"maintenanceConfigurationId": CONFIG, "resourceId": VM}},
                {"name": "dynamic", "properties": {
                    "maintenanceConfigurationId": CONFIG,
                    "filter": {"locations": ["eastus"], "osTypes": ["Linux"]},
                }},
                {"name": "external", "properties": {"maintenanceConfigurationId": CONFIG + "-other"}},
            ]),
        }},
    }


class UpdateManagerTests(unittest.TestCase):
    def test_collection_distinguishes_unavailable_and_empty(self):
        values = iter([[], None, [], []])
        evidence = collect_update_manager(lambda query: next(values))
        self.assertEqual(evidence["assessments"]["status"], "Collected")
        self.assertEqual(evidence["installations"]["status"], "Unavailable")
        self.assertEqual(evidence["installations"]["records"], [])
        self.assertEqual(set(evidence), set(QUERIES))

    def test_report_includes_azure_arc_latest_and_dynamic_scope(self):
        report = build_update_manager_report([sample_subscription()])
        self.assertEqual(len(report["assessments"]), 2)
        self.assertIn(["Production", "vm-one", "Azure VM", "2026-12-01T10:00:00Z",
                       "Not reported", "3", "No"], report["assessments"])
        self.assertEqual(report["assessments"][1][2], "Azure Arc")
        self.assertEqual(len(report["installations"]), 2)
        self.assertEqual(report["installations"][0][4], "Succeeded")
        self.assertEqual(report["schedules"][0][4], "Month")
        self.assertEqual(report["assignments"][0][3:5], ["Azure VM", "InGuestPatch"])
        self.assertIn("membership not evaluated", report["assignments"][1][3])
        self.assertIn("Locations: eastus", report["assignments"][1][5])
        self.assertEqual(report["assignments"][2][4], "Scope not verified")

    def test_old_inventory_and_partial_collection_are_not_counted_as_zero(self):
        missing = {"display_name": "Old", "inventory": {}}
        report = build_update_manager_report([sample_subscription(), missing])
        self.assertIn(["Old", "Assessments", "Unavailable", "Not reported"], report["coverage"])
        with tempfile.TemporaryDirectory() as directory:
            with patch("app.update_manager.box") as draw_box:
                path = render_update_manager(report, Path(directory) / "report.docx")
            self.assertIn("1/2 subscriptions collected", draw_box.call_args_list[0].args[2])
            with Image.open(path) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.width, 1600)
            self.assertIsNone(render_update_manager(build_update_manager_report([missing]), Path(directory) / "old.docx"))

    def test_invalid_assessment_record_is_not_silently_discarded(self):
        subscription = sample_subscription()
        subscription["inventory"]["update_manager"]["assessments"]["records"][0]["id"] = "invalid"
        with self.assertRaisesRegex(ValueError, "valid patchAssessmentResults machine ID"):
            build_update_manager_report([subscription])


if __name__ == "__main__":
    unittest.main()
