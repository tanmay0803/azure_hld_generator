import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from PIL import Image, ImageDraw

from app.diagrams import (
    dependency_summary, render_dependencies, render_standard_network,
    network_topology, render_network_topology, render_management_hierarchy,
)
from app.discovery.management_groups import get_management_group
from app.discovery.client import ArmError
from app.reference_diagrams import DIAGRAMS, render_reference_diagram
from app.azure_icons import azure_icon


ROOT = Path(__file__).resolve().parents[1]
ONE = "0e4fc522-01e3-48fb-83ef-785404238539"
TWO = "c302010d-d497-4b79-9db4-31a348913403"


def shell_path(path):
    value = str(path).replace("\\", "/")
    return f"/{value[0].lower()}{value[2:]}" if os.name == "nt" else value


def find_bash():
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    candidate = Path(git).parent.parent / "bin" / "bash.exe" if git else None
    return str(candidate) if candidate and candidate.exists() else None


STUB_CODE = r'''
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["AZ_TEST_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
if args[:2] == ["account", "list"]:
    result = [
        {"id": os.environ["AZ_TEST_ONE"], "name": "Chosen subscription", "state": "Enabled"},
        {"id": os.environ["AZ_TEST_TWO"], "name": "Other subscription", "state": "Enabled"},
    ]
elif args[:2] == ["account", "show"]:
    result = {"name": "Chosen subscription", "tenantId": "test-tenant", "state": "Enabled"}
elif args[:3] == ["network", "vnet", "list"] and os.environ.get("AZ_TEST_VNET"):
    result = json.loads(os.environ["AZ_TEST_VNET"])
elif args[:3] == ["network", "nic", "list"] and os.environ.get("AZ_TEST_NIC"):
    result = json.loads(os.environ["AZ_TEST_NIC"])
elif args[:2] == ["vmss", "list"] and os.environ.get("AZ_TEST_VMSS"):
    result = json.loads(os.environ["AZ_TEST_VMSS"])
elif args[:2] == ["graph", "query"]:
    query = args[args.index("-q") + 1]
    sid = args[args.index("--subscriptions") + 1] if "--subscriptions" in args else os.environ["AZ_TEST_ONE"]
    update_data = json.loads(os.environ.get("AZ_TEST_UPDATE_DATA", "{}"))
    update_key = next((key for key, prefix in (
        ("assessments", "PatchAssessmentResources"),
        ("installations", "PatchInstallationResources"),
        ("schedules", "Resources | where type =~ 'microsoft.maintenance/maintenanceconfigurations'"),
        ("assignments", "MaintenanceResources"),
    ) if query.startswith(prefix)), None)
    if update_key and update_data.get(update_key) == "unavailable":
        sys.exit(1)
    elif update_key:
        result = {"data": update_data.get(update_key, [])}
    elif "\n" in query:
        result = {"data": [{"id": f"/subscriptions/{sid}/providers/Microsoft.Network/virtualNetworks/wrong",
                            "type": "microsoft.network/virtualnetworks"}]}
    elif "'microsoft.compute/disks'" in query or "'microsoft.keyvault/vaults'" in query or "'microsoft.apimanagement/service'" in query:
        resource_type = next(t for t in ("microsoft.compute/disks", "microsoft.keyvault/vaults", "microsoft.apimanagement/service") if f"'{t}'" in query)
        result = {"data": [{"id": f"/subscriptions/{sid}/resourceGroups/test/providers/{resource_type}/test",
                            "type": resource_type, "name": "test", "resourceGroup": "test",
                            "location": "eastus", "properties": {}, "sku": {}}]}
    else:
        result = {"data": []}
elif args and args[0] == "login":
    sys.exit(1)
else:
    result = []
print(json.dumps(result), flush=True)
'''


@unittest.skipUnless(find_bash(), "Bash is required")
class CliGeneratorTests(unittest.TestCase):
    def run_generator(self, directory, reuse, selected=ONE, hierarchy_available=True, vmss=None,
                      ai=None, vnet=None, nic=None, ollama_port=None, update_data=None):
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        stub = root / "az_stub.py"
        stub.write_text(STUB_CODE, encoding="utf-8")
        hierarchy = root / "hierarchy.json"
        hierarchy.write_text(json.dumps({
            "status": "available" if hierarchy_available else "unavailable",
            "error": "" if hierarchy_available else "Azure Resource Manager returned HTTP 403",
            "requested_management_group": "test-mg",
            "tree": {
                "name": "test-mg", "type": "Microsoft.Management/managementGroups",
                "properties": {"children": [{"name": TWO, "type": "/subscriptions", "displayName": "Hierarchy subscription"}]},
            },
        }), encoding="utf-8")
        environment = os.environ.copy()
        az = bin_dir / "az"
        az.write_text(
            '#!/bin/sh\nexec "$AZ_TEST_PYTHON" "$AZ_TEST_STUB" "$@"\n',
            encoding="utf-8",
        )
        az.chmod(0o755)
        if os.name == "nt":
            (bin_dir / "az.cmd").write_text(
                '@"%AZ_TEST_PYTHON%" "%AZ_TEST_STUB%" %*\n',
                encoding="utf-8",
            )
        environment.update({
            "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "AZ_TEST_PYTHON": sys.executable,
            "AZ_TEST_STUB": str(stub),
            "AZ_TEST_LOG": str(root / "az.log"),
            "AZ_TEST_ONE": ONE,
            "AZ_TEST_TWO": TWO,
            "HLD_PYTHON": sys.executable,
            "HLD_TEMP_DIR": str(root / "temp"),
            "HLD_MG_HIERARCHY_FILE": str(hierarchy),
            "TEST_SCRIPT": shell_path(ROOT / "generate_evidences.sh"),
            "MG_STRUCTURE_FILE": "absent.txt",
            "MG_STRUCTURE_IMAGE": "absent.png",
        })
        environment.pop("APPLICATIONINSIGHTS_CONNECTION_STRING", None)
        if vmss is not None:
            environment["AZ_TEST_VMSS"] = json.dumps(vmss)
        if vnet is not None:
            environment["AZ_TEST_VNET"] = json.dumps(vnet)
        if nic is not None:
            environment["AZ_TEST_NIC"] = json.dumps(nic)
        if ollama_port is not None:
            environment["OLLAMA_PORT"] = str(ollama_port)
        if update_data is not None:
            environment["AZ_TEST_UPDATE_DATA"] = json.dumps(update_data)
        (root / ".env").write_text(
            "DISCOVERY_ENABLED=0\n"
            "MODEL_ENRICHMENT_ENABLED=1\n"
            "FOUNDRY_IMAGE_GENERATION_ENABLED=1\n"
            f"SUBSCRIPTION_IDS={TWO}\n"
            f"REUSE_INVENTORY={reuse}\n"
            + ("APPLICATIONINSIGHTS_CONNECTION_STRING=must-not-send-imported-data\n" if reuse == "1" else "")
            + "DISCOVERY_TENANT_ID=other-tenant\n",
            encoding="utf-8",
        )
        command = 'exec bash "$TEST_SCRIPT" "$@"'
        result = subprocess.run(
            [
                find_bash(), "-c", command, "--", "test-mg",
                str(ROOT / "template_lld.docx"), "report.docx",
                "--inventory-only" if reuse == "1" else "--account-visible", selected,
            ] + ([] if ai is None else [ai]),
            cwd=root,
            env=environment,
            text=True,
            capture_output=True,
            timeout=180,
        )
        return result

    def test_explicit_ai_enrichment_adds_local_review_to_report(self):
        requests = []
        statuses = [200]

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if statuses[0] != 200:
                    self.send_response(statuses[0])
                    self.end_headers()
                    return
                review = (
                    {"possible_usage": "May support application workloads.",
                     "based_on_resource_types": ["Unknown"]}
                    if len(requests) == 1 else
                    {"possible_usage": "May support application workloads.",
                     "based_on_resource_types": ["Microsoft.Network/networkInterfaces"]}
                )
                body = json.dumps({
                    "done": True, "done_reason": "stop",
                    "response": json.dumps(review),
                }).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                vnet_id = f"/subscriptions/{ONE}/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/test"
                result = self.run_generator(
                    directory, "0", ai="1", ollama_port=server.server_port,
                    vnet=[{
                        "id": vnet_id, "name": "test", "location": "eastus",
                        "addressSpace": {"addressPrefixes": ["10.0.0.0/16"]},
                        "subnets": [{"id": vnet_id + "/subnets/app", "name": "app"}],
                    }],
                    nic=[{
                        "id": vnet_id + "/networkInterfaces/nic",
                        "name": "nic",
                        "type": "Microsoft.Network/networkInterfaces",
                        "ipConfigurations": [{
                            "subnet": {"id": vnet_id + "/subnets/app"},
                        }],
                    }],
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(requests), 2)
                self.assertIn("Retrying (2/3)", result.stdout)
                self.assertEqual(requests[0]["model"], "gemma3:1b")
                self.assertNotIn(vnet_id, requests[0]["prompt"])
                self.assertNotIn("/subscriptions/", requests[0]["prompt"])
                document = Document(Path(directory) / "temp" / "report.docx")
                text = "\n".join(paragraph.text for paragraph in document.paragraphs)
                self.assertIn("May support application workloads.", text)
                self.assertIn("Possible usage", text)
                self.assertIn("test", text)
                self.assertIn("app", text)
                self.assertIn("Microsoft.Network/networkInterfaces", text)
                self.assertNotIn(vnet_id, text)
                self.assertNotIn("/subscriptions/", text)
            statuses[0] = 503
            with tempfile.TemporaryDirectory() as directory:
                result = self.run_generator(
                    directory, "0", ai="1", ollama_port=server.server_port,
                    vnet=[{
                        "id": vnet_id, "name": "test",
                        "subnets": [{"id": vnet_id + "/subnets/app", "name": "app"}],
                    }],
                    nic=[{
                        "id": vnet_id + "/networkInterfaces/nic",
                        "name": "nic",
                        "type": "Microsoft.Network/networkInterfaces",
                        "ipConfigurations": [{
                            "subnet": {"id": vnet_id + "/subnets/app"},
                        }],
                    }],
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Ollama returned HTTP 503", result.stderr)
                self.assertFalse((Path(directory) / "temp" / "report.docx").exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def assert_report(self, root, result, hierarchy=True):
        log_path = root / "az.log"
        log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn("[AI] DISABLED", result.stdout)
        self.assertIn("[Image] Disabled", result.stdout)
        self.assertIn("Subscriptions included: 1", result.stdout)
        document = Document(root / "temp" / "report.docx")
        document_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        self.assertIn("Azure As-Is LLD Document", document_text)
        self.assertNotIn("High Level Design Document", document_text)
        self.assertEqual(document.core_properties.title, "Azure As-Is LLD Document")
        update_diagram = root / "temp" / "report.update-manager.png"
        self.assertEqual(len(document.inline_shapes), (9 if hierarchy else 8) + int(update_diagram.exists()))
        self.assertTrue((root / "temp" / "report.standard-network.png").is_file())
        self.assertEqual((root / "temp" / "report.management-groups-1.png").is_file(), hierarchy)
        self.assertFalse((root / "temp" / "report.dependencies-1.png").exists())
        expected_sections = {
            "Governance and Subscription Design": ("subscriptions", "governance"),
            "Network and Connectivity": ("network",),
            "Compute, Applications, and Data": ("compute", "applications-data"),
            "Identity and Security": ("identity-security",),
            "Backup, Resilience, and Disaster Recovery": ("backup-dr",),
            "Monitoring and Operations": ("monitoring-operations",),
        }
        expected_images = {}
        for heading, sections in expected_sections.items():
            for section in sections:
                suffix = ".standard-network.png" if section == "network" else f".reference-{section}.png"
                expected_images[(root / "temp" / "report.docx").with_suffix(suffix).read_bytes()] = heading
        current_heading = ""
        found = set()
        for paragraph in document.paragraphs:
            if paragraph.style.name.startswith("Heading"):
                current_heading = paragraph.text
            for blip in paragraph._p.xpath(".//wp:inline//a:blip"):
                self.assertEqual(paragraph.alignment, WD_ALIGN_PARAGRAPH.CENTER)
                image = document.part.related_parts[blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")].blob
                if image in expected_images:
                    self.assertEqual(current_heading, expected_images[image])
                    found.add(image)
        self.assertEqual(found, set(expected_images))
        self.assertNotIn(
            "Observed Azure resource configuration references",
            "\n".join(paragraph.text for paragraph in document.paragraphs),
        )
        self.assertFalse((root / "report.docx").exists())
        self.assertFalse((root / "inventory.json").exists())
        self.assertFalse((root / "resources.json").exists())
        self.assertFalse((root / "discovery.json").exists())
        cells = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
        self.assertIn("Chosen subscription", cells)
        self.assertNotIn("Other subscription", cells)
        calls = [
            json.loads(line)
            for line in log.splitlines()
        ]
        self.assertFalse(any(call and call[0] == "login" for call in calls))
        self.assertFalse(any(call[:2] == ["account", "management-group"] for call in calls))

    def test_fresh_discovery_uses_selected_account_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_generator(directory, "0")
            self.assert_report(root, result)
            inventory = json.loads((root / "temp" / "inventory.json").read_text(encoding="utf-8"))
            self.assertTrue((root / "temp" / "resources.json").is_file())
            self.assertTrue((root / "temp" / "discovery.json").is_file())
            self.assertEqual([item["subscription_id"] for item in inventory["subscriptions"]], [ONE])
            self.assertEqual(inventory["discovery_scope"], "account_visible_fallback")
            resources = inventory["subscriptions"][0]["inventory"]
            for key, expected_type in (
                ("disks", "microsoft.compute/disks"),
                ("key_vaults", "microsoft.keyvault/vaults"),
                ("apim_services", "microsoft.apimanagement/service"),
            ):
                self.assertEqual(len(resources[key]), 1)
                self.assertEqual(resources[key][0]["type"], expected_type)

    def test_update_manager_evidence_in_report_and_offline_inventory(self):
        prefix = f"/subscriptions/{ONE}/resourceGroups/rg/providers"
        vm = prefix + "/Microsoft.Compute/virtualMachines/vm-one"
        arc = prefix + "/Microsoft.HybridCompute/machines/arc-one"
        config = prefix + "/Microsoft.Maintenance/maintenanceConfigurations/monthly"
        update_data = {
            "assessments": [{
                "id": arc + "/patchAssessmentResults/latest",
                "properties": {"lastModifiedDateTime": "2026-12-01T10:00:00Z",
                               "availablePatchCountByClassification": {"security": 3}},
            }],
            "installations": [{
                "id": vm + "/patchInstallationResults/run",
                "properties": {"status": "Succeeded", "installedPatchCount": 2,
                               "lastModifiedDateTime": "2026-12-02T10:00:00Z"},
            }],
            "schedules": [{
                "id": config, "name": "monthly",
                "properties": {"maintenanceWindow": {"recurEvery": "Month", "timeZone": "UTC"}},
            }],
            "assignments": [{
                "id": vm + "/providers/Microsoft.Maintenance/configurationAssignments/monthly",
                "name": "monthly", "properties": {"resourceId": vm, "maintenanceConfigurationId": config},
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_generator(directory, "0", update_data=update_data)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            document = Document(root / "temp" / "report.docx")
            text = "\n".join(p.text for p in document.paragraphs)
            cells = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
            for value in ("Azure Update Manager", "Latest update assessments", "Maintenance assignments"):
                self.assertIn(value, text)
            for value in ("arc-one", "Azure Arc", "vm-one", "Succeeded", "monthly", "InGuestPatch"):
                self.assertIn(value, cells)
            self.assertTrue((root / "temp" / "report.update-manager.png").is_file())
            inventory = json.loads((root / "temp" / "inventory.json").read_text())
            self.assertEqual(inventory["subscriptions"][0]["inventory"]["update_manager"]["assessments"]["status"], "Collected")
            with tempfile.TemporaryDirectory() as offline_directory:
                offline = Path(offline_directory)
                (offline / "temp").mkdir()
                (offline / "temp" / "inventory.json").write_text(json.dumps(inventory), encoding="utf-8")
                offline_result = self.run_generator(offline_directory, "1")
                self.assertEqual(offline_result.returncode, 0, offline_result.stdout + offline_result.stderr)
                offline_document = Document(offline / "temp" / "report.docx")
                offline_cells = "\n".join(cell.text for table in offline_document.tables for row in table.rows for cell in row.cells)
                self.assertIn("arc-one", offline_cells)
                self.assertTrue((offline / "temp" / "report.update-manager.png").is_file())
                self.assertFalse((offline / "az.log").exists())

    def test_update_manager_query_failure_is_reported_as_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_generator(directory, "0", update_data={"installations": "unavailable"})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("evidence is unavailable", result.stderr)
            inventory = json.loads((root / "temp" / "inventory.json").read_text())
            section = inventory["subscriptions"][0]["inventory"]["update_manager"]["installations"]
            self.assertEqual(section["status"], "Unavailable")
            document = Document(root / "temp" / "report.docx")
            rows = [[cell.text for cell in row.cells] for table in document.tables for row in table.rows]
            self.assertTrue(any(row[:3] == ["Chosen subscription", "Installations", "Unavailable"] for row in rows))

    def test_reuses_inventory_and_overrides_env_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inventory = {
                "management_group_id": "test-mg",
                "discovery_scope": "account_visible_fallback",
                "subscriptions": [
                    {"subscription_id": ONE, "display_name": "Chosen subscription", "inventory": {}},
                    {"subscription_id": TWO, "display_name": "Other subscription", "inventory": {}},
                ],
            }
            (root / "temp").mkdir()
            (root / "temp" / "inventory.json").write_text(json.dumps(inventory), encoding="utf-8")
            result = self.run_generator(directory, "1")
            self.assert_report(root, result, hierarchy=False)
            paragraphs = "\n".join(p.text for p in Document(root / "temp" / "report.docx").paragraphs)
            self.assertIn("No NVA or firewall candidates were identified", paragraphs)
            self.assertFalse((root / "az.log").exists(), "Offline reuse must not call az at all.")
            self.assertIn("no Azure query", result.stdout)
            self.assertEqual(json.loads((root / "temp" / "inventory.json").read_text()), inventory)

    def test_reports_firewall_candidates_and_azure_firewall_from_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "temp").mkdir()
            inventory = {
                "management_group_id": "test-mg",
                "subscriptions": [{
                    "subscription_id": ONE,
                    "display_name": "Chosen subscription",
                    "inventory": {
                        "vms": [
                            {"name": "prod-fw-01", "os_type": "Linux"},
                            {"name": "fw01", "os_type": "Linux"},
                            {"name": "web-01", "tags": {"Role": "Firewall"}},
                            {"name": "security-01", "image": {"publisher": "sophos"}},
                            {"name": "app-01", "os_type": "Linux"},
                            {"name": "officework", "os_type": "Windows"},
                        ],
                        "vm_scale_sets": [{
                            "name": "inspection-pool",
                            "tags": {"Purpose": "nva"},
                            "properties": {"virtualMachineProfile": {
                                "storageProfile": {"imageReference": {"publisher": "fortinet"}}
                            }},
                        }],
                        "firewalls": [{"name": "azure-fw", "sku": {}}],
                    },
                }],
            }
            path = root / "temp" / "inventory.json"
            path.write_text(json.dumps(inventory), encoding="utf-8")
            result = self.run_generator(directory, "1")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            document = Document(root / "temp" / "report.docx")
            paragraphs = "\n".join(p.text for p in document.paragraphs)
            cells = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
            self.assertIn("Network Virtual Appliance and Firewall Candidates", paragraphs)
            for value in ("prod-fw-01", "fw01", "web-01", "inspection-pool", "Fortinet", "Sophos", "VM scale set", "azure-fw"):
                self.assertIn(value, cells)
            candidate_tables = [
                table for table in document.tables
                if any(cell.text == "Detection Sources" for cell in table.rows[0].cells)
            ]
            candidate_cells = "\n".join(
                cell.text for table in candidate_tables for row in table.rows for cell in row.cells
            )
            self.assertNotIn("officework", candidate_cells)
            self.assertNotIn("app-01", candidate_cells)
            self.assertIn("low", candidate_cells)
            self.assertIn("Linux", candidate_cells)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), inventory)

    def test_fresh_discovery_collects_scale_set_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            scale_set = {
                "name": "security-pool",
                "virtualMachineProfile": {"storageProfile": {
                    "imageReference": {"publisher": "fortinet"}
                }},
            }
            result = self.run_generator(directory, "0", vmss=[scale_set])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            root = Path(directory)
            inventory = json.loads((root / "temp" / "inventory.json").read_text(encoding="utf-8"))
            self.assertEqual(inventory["subscriptions"][0]["inventory"]["vm_scale_sets"], [scale_set])
            document = Document(root / "temp" / "report.docx")
            cells = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
            self.assertIn("security-pool", cells)
            self.assertIn("Fortinet", cells)

    def test_fresh_discovery_includes_all_selected_subscriptions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_generator(directory, "0", f"{ONE},{TWO}")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            inventory = json.loads((root / "temp" / "inventory.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {item["subscription_id"] for item in inventory["subscriptions"]},
                {ONE, TWO},
            )

    def test_reuse_imported_customer_and_saved_hierarchy_without_azure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "temp").mkdir()
            imported_id = "9961487e-7de8-4e50-8b84-e9cf8ae61a38"
            inventory = {
                "management_group_id": "customer-mg",
                "management_group_hierarchy": {
                    "status": "available", "requested_management_group": "customer-mg",
                    "tree": {"name": "customer-mg", "type": "Microsoft.Management/managementGroups", "properties": {"children": []}},
                },
                "subscriptions": [{"subscription_id": imported_id, "display_name": "Imported customer", "inventory": {}}],
            }
            path = root / "temp" / "inventory.json"
            path.write_text(json.dumps(inventory), encoding="utf-8")
            (root / "temp" / "discovery.json").write_text('{"requested_management_group":"old-customer"}', encoding="utf-8")
            result = self.run_generator(directory, "1", selected=imported_id)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((root / "az.log").exists())
            self.assertNotIn("[App Insights] Telemetry configured", result.stdout)
            document = Document(root / "temp" / "report.docx")
            self.assertEqual(len(document.inline_shapes), 9)
            self.assertIn("Saved inventory hierarchy snapshot", "\n".join(p.text for p in document.paragraphs))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), inventory)

    def test_reuse_rejects_missing_selected_subscription(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inventory = {
                "management_group_id": "test-mg",
                "subscriptions": [{
                    "subscription_id": TWO,
                    "display_name": "Other subscription",
                    "inventory": {},
                }],
            }
            (root / "temp").mkdir()
            (root / "temp" / "inventory.json").write_text(json.dumps(inventory), encoding="utf-8")
            result = self.run_generator(directory, "1")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SUBSCRIPTION_IDS contains subscriptions not found", result.stderr)
            self.assertFalse((root / "temp" / "report.docx").exists())

    def test_missing_management_group_access_is_reported_without_fake_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "temp").mkdir()
            (root / "temp" / "inventory.json").write_text(json.dumps({
                "management_group_id": "test-mg", "discovery_scope": "account_visible_fallback",
                "subscriptions": [{"subscription_id": ONE, "display_name": "Chosen subscription", "inventory": {}}],
            }), encoding="utf-8")
            result = self.run_generator(directory, "1", hierarchy_available=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            document = Document(root / "temp" / "report.docx")
            self.assertEqual(len(document.inline_shapes), 8)
            self.assertIn("Management Group hierarchy unavailable", "\n".join(p.text for p in document.paragraphs))
            self.assertFalse((root / "temp" / "report.management-groups-1.png").exists())


class ResourceGraphTests(unittest.TestCase):
    def setUp(self):
        script = (ROOT / "generate_evidences.sh").read_text(encoding="utf-8")
        discovery = script.split("import json, os, shutil, subprocess, sys", 1)[1].split("\nPY", 1)[0]
        tree = ast.parse(discovery)
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in {"arg_query", "arg_disks_for_sub", "arg_key_vaults_for_sub"}
        ]
        self.process = Mock()
        self.namespace = {
            "json": json, "sys": sys, "subprocess": self.process, "azure_cli": "resolved-az",
        }
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(ROOT / "generate_evidences.sh"), "exec"), self.namespace)

    def response(self, data, **extra):
        return Mock(returncode=0, stdout=json.dumps({"data": data, **extra}))

    def resource(self, index=0, sid=ONE, resource_type="microsoft.compute/disks"):
        return {"id": f"/subscriptions/{sid}/providers/{resource_type}/{index}", "type": resource_type}

    def test_preserves_filters_and_subscription_with_single_line_query(self):
        self.process.run.return_value = self.response([self.resource()])
        for function in ("arg_disks_for_sub", "arg_key_vaults_for_sub"):
            resource_type = "microsoft.compute/disks" if function == "arg_disks_for_sub" else "microsoft.keyvault/vaults"
            self.process.run.return_value = self.response([self.resource(resource_type=resource_type)])
            self.namespace[function](ONE)
            command = self.process.run.call_args.args[0]
            query = command[command.index("-q") + 1]
            self.assertNotIn("\n", query)
            self.assertIn(f"where type =~ '{resource_type}'", query)
            self.assertEqual(command[command.index("--subscriptions") + 1], ONE)

    def test_fetches_more_than_one_thousand_resources(self):
        self.process.run.side_effect = [
            self.response([self.resource(i) for i in range(1000)], skip_token="next", total_records=1001),
            self.response([self.resource(1000)], skip_token=None, total_records=1001),
        ]
        result = self.namespace["arg_disks_for_sub"](ONE)
        self.assertEqual(len(result), 1001)
        self.assertEqual(self.process.run.call_args.args[0][-2:], ["--skip-token", "next"])

    def test_rejects_wrong_type_and_wrong_subscription(self):
        for resource, message in (
            (self.resource(resource_type="microsoft.network/virtualnetworks"), "unexpected resource type"),
            (self.resource(sid=TWO), "outside the requested subscription"),
        ):
            self.process.run.return_value = self.response([resource])
            with self.assertRaisesRegex(RuntimeError, message):
                self.namespace["arg_disks_for_sub"](ONE)

    def test_rejects_truncated_result(self):
        self.process.run.return_value = self.response([self.resource()], total_records=2)
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            self.namespace["arg_disks_for_sub"](ONE)


class DiagramTests(unittest.TestCase):
    def test_all_section_diagrams_render_offline_with_real_icons(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.docx"
            with patch("socket.socket", side_effect=AssertionError("Diagrams must render offline")):
                for section in (*DIAGRAMS, "network"):
                    with self.subTest(section=section):
                        path, title = render_reference_diagram(section, output)
                        self.assertTrue(title)
                        with Image.open(path) as image:
                            self.assertEqual(image.format, "PNG")
                            self.assertEqual(image.width, 1600)
                        self.assertGreater(len(azure_icon("virtual-machine").getcolors(maxcolors=100000)), 10)

    def test_missing_azure_icon_is_not_silently_replaced(self):
        with self.assertRaises(FileNotFoundError):
            azure_icon("missing-icon")

    def test_hierarchy_get_requests_real_children_and_checks_root(self):
        client = Mock()
        client.request.return_value = {"name": "test-mg", "type": "Microsoft.Management/managementGroups"}
        self.assertEqual(get_management_group(client, "test-mg"), client.request.return_value)
        client.request.assert_called_once_with(
            "/providers/Microsoft.Management/managementGroups/test-mg",
            params={"api-version": "2020-05-01", "$expand": "children", "$recurse": "true"},
        )
        client.request.return_value["name"] = "wrong-mg"
        with self.assertRaises(ArmError):
            get_management_group(client, "test-mg")

    def test_hierarchy_accepts_cli_and_arm_shapes_but_does_not_fabricate_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.docx"
            self.assertEqual(render_management_hierarchy({"status": "unavailable"}, output), [])
            for children_field in ("properties", "children"):
                tree = {"name": "test-mg", "type": "Microsoft.Management/managementGroups"}
                children = [{"name": "child-mg", "type": "Microsoft.Management/managementGroups",
                             "children": [{"name": ONE, "displayName": "Subscription", "type": "/subscriptions"}]}]
                tree.update({"properties": {"children": children}} if children_field == "properties" else {"children": children})
                evidence = {"status": "available", "requested_management_group": "test-mg", "tree": tree}
                self.assertEqual(len(render_management_hierarchy(evidence, output)), 2)
            evidence["requested_management_group"] = "wrong-mg"
            with self.assertRaises(ValueError):
                render_management_hierarchy(evidence, output)

    def test_network_uses_peerings_not_names_and_excludes_ip_labels(self):
        prefix = f"/subscriptions/{ONE}/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/"
        hub, spoke, isolated = prefix + "central", prefix + "workload", prefix + "hub-in-name-only"
        inventory = {
            "vnets": [
                {"id": hub, "name": "central-10.0.0.1", "subnets": [{"id": hub + "/subnets/app"}]},
                {"id": spoke, "name": "workload"},
                {"id": isolated, "name": "hub-in-name-only"},
            ],
            "peerings": [
                {"id": hub + "/virtualNetworkPeerings/to-spoke", "remoteVirtualNetwork": {"id": spoke}, "peeringState": "Connected"},
                {"id": spoke + "/virtualNetworkPeerings/to-central", "remoteVirtualNetwork": {"id": hub}, "peeringState": "Connected"},
            ],
            "private_endpoints": [{"id": "pe-id", "subnet": {"id": spoke + "/subnets/data"}}],
        }
        nodes, edges = network_topology([{"inventory": inventory}])
        self.assertEqual(len(edges), 1)
        self.assertEqual(len(next(iter(edges.values()))["directions"]), 2)
        self.assertNotIn(isolated.lower(), {identifier for pair in edges for identifier in pair})
        self.assertEqual(len(nodes[spoke.lower()]["services"]["Private endpoints"]), 1)
        with tempfile.TemporaryDirectory() as directory:
            original_text = ImageDraw.ImageDraw.text
            with patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=original_text) as text_calls, \
                 patch("app.diagrams.azure_icon", wraps=azure_icon) as icons:
                paths = render_network_topology([{"inventory": inventory}], Path(directory) / "report.docx")
            self.assertEqual(len(paths), 2)
            self.assertEqual({call.args[0] for call in icons.call_args_list}, {"virtual-networks", "private-link"})
            rendered_text = "\n".join(call.args[2] for call in text_calls.call_args_list)
            self.assertNotIn("10.0.0.1", rendered_text)
            self.assertNotIn("/subscriptions/", rendered_text)

    def test_maps_only_collected_references_and_deduplicates_resources(self):
        vnet = f"/subscriptions/{ONE}/resourceGroups/acme-company/providers/Microsoft.Network/virtualNetworks/acme-company-10.0.0.1"
        subnet = vnet + "/subnets/workload"
        nic = f"/subscriptions/{ONE}/resourceGroups/acme-company/providers/Microsoft.Network/networkInterfaces/nic"
        inventory = {
            "vnets": [{"id": vnet, "subnets": [{"id": subnet}]}],
            "subnets": [{"id": subnet}],
            "network_interfaces": [{
                "id": nic,
                "ipConfigurations": [{"subnet": {"id": subnet}}, {"subnet": {"id": subnet}}],
                "tags": {"untrusted": vnet},
                "missing": vnet + "/subnets/not-collected",
            }],
            "duplicate": [{"id": nic}],
        }
        counts, edges = dependency_summary([{"inventory": inventory}])
        self.assertEqual(sum(counts.values()), 3)
        self.assertEqual(edges, {
            ("microsoft.network/virtualnetworks", "microsoft.network/virtualnetworks/subnets"): 1,
            ("microsoft.network/networkinterfaces", "microsoft.network/virtualnetworks/subnets"): 1,
        })
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.docx"
            original_text = ImageDraw.ImageDraw.text
            with patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=original_text) as text_calls:
                paths = [
                    *render_dependencies([{"inventory": inventory}], output),
                    render_standard_network(output),
                ]
            rendered_text = "\n".join(call.args[2] for call in text_calls.call_args_list)
            self.assertNotIn("10.0.0.1", rendered_text)
            self.assertNotIn("acme-company", rendered_text.lower())
            self.assertNotIn("/subscriptions/", rendered_text)
            for path in paths:
                with Image.open(path) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertEqual(image.width, 1600)
                    self.assertFalse(image.info)

    def test_empty_inventory_does_not_invent_relationships(self):
        counts, edges = dependency_summary([{"inventory": {}}])
        self.assertFalse(counts)
        self.assertFalse(edges)
        with tempfile.TemporaryDirectory() as directory:
            paths = render_dependencies([{"inventory": {}}], Path(directory) / "report.docx")
            self.assertEqual(len(paths), 1)
            self.assertTrue(paths[0].is_file())


class HeadingNumberingTests(unittest.TestCase):
    def test_word_numbering_is_not_duplicated_in_heading_text(self):
        script = (ROOT / "generate_evidences.sh").read_text(encoding="utf-8")
        source = script.split("python3 - <<'PY'\n", 1)[1].split("\nPY", 1)[0]
        function = next(
            node for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef) and node.name == "add_heading"
        )
        document = Document(ROOT / "template_lld.docx")
        namespace = {"re": re, "doc": document}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<heading>", "exec"), namespace)
        for text, level, expected in (
            ("6. Identity and Access Management", 1, "Identity and Access Management"),
            ("6.1 Entra ID / RBAC", 2, "Entra ID / RBAC"),
            ("8.1.1. Microsoft Sentinel Overview", 3, "Microsoft Sentinel Overview"),
            ("Backup Solutions and Disaster Recovery", 1, "Backup Solutions and Disaster Recovery"),
        ):
            with self.subTest(text=text):
                heading = namespace["add_heading"](text, level)
                self.assertEqual(heading.text, expected)
                self.assertEqual(heading.style.name, f"Heading {level}")
        self.assertIsNotNone(document.styles["Heading 1"].element.pPr.numPr)


if __name__ == "__main__":
    unittest.main()
