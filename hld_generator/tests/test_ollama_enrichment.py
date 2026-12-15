import json
import unittest
from unittest.mock import Mock, patch

from app.ollama_enrichment import (
    _format_points,
    _model_evidence,
    _network_evidence,
    _request_review,
    enrich_network,
)


SUBSCRIPTION = "0e4fc522-01e3-48fb-83ef-785404238539"
VNET = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/"
    "Microsoft.Network/virtualNetworks/workload-vnet"
)
SPOKE = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/"
    "Microsoft.Network/virtualNetworks/data-vnet"
)
SUBNET = VNET + "/subnets/app"
PEERING = VNET + "/virtualNetworkPeerings/to-data"
NSG = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/Microsoft.Network/networkSecurityGroups/app-nsg"
ROUTE_TABLE = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/Microsoft.Network/routeTables/app-routes"
VM = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/app-vm"
NIC = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/Microsoft.Network/networkInterfaces/app-nic"


def sample_subscriptions():
    return [{
        "subscription_id": SUBSCRIPTION,
        "display_name": "Production",
        "inventory": {
            "vnets": [
                {
                    "id": VNET,
                    "name": "workload-vnet",
                    "resourceGroup": "rg",
                    "location": "eastus",
                    "addressSpace": {"addressPrefixes": ["10.1.0.0/16"]},
                    "subnets": [{"id": SUBNET, "name": "app"}],
                },
                {
                    "id": SPOKE,
                    "name": "data-vnet",
                    "resourceGroup": "rg",
                    "location": "eastus",
                },
            ],
            "subnets": [{
                "id": SUBNET,
                "name": "app",
                "address_prefixes": ["10.1.1.0/24"],
                "nsg_id": NSG,
                "route_table_id": ROUTE_TABLE,
            }],
            "nsgs": [{"id": NSG, "name": "app-nsg"}],
            "route_tables": [{"id": ROUTE_TABLE, "name": "app-routes"}],
            "network_interfaces": [{
                "id": NIC,
                "name": "app-nic",
                "type": "Microsoft.Network/networkInterfaces",
                "ipConfigurations": [{"subnet": {"id": SUBNET}}],
            }],
            "vms": [{
                "id": VM,
                "name": "app-vm",
                "type": "Microsoft.Compute/virtualMachines",
                "network_interfaces": [{"subnet_ids": [SUBNET]}],
            }],
            "peerings": [
                {
                    "id": PEERING,
                    "remoteVirtualNetwork": {"id": SPOKE},
                    "peeringState": "Connected",
                    "allowForwardedTraffic": True,
                    "allowGatewayTransit": False,
                    "useRemoteGateways": False,
                },
                {
                    "id": SPOKE + "/virtualNetworkPeerings/to-workload",
                    "remoteVirtualNetwork": {"id": VNET},
                    "peeringState": "Connected",
                },
            ],
        },
    }]


class OllamaEnrichmentTests(unittest.TestCase):
    def test_builds_one_customer_friendly_bundle_per_vnet(self):
        bundles = list(_network_evidence(sample_subscriptions()))
        self.assertEqual(len(bundles), 2)
        workload = next(bundle for bundle in bundles if bundle["name"] == "workload-vnet")
        self.assertEqual(workload["subnets"][0]["address_prefixes"], ["10.1.1.0/24"])
        self.assertEqual(workload["subnets"][0]["nsg"], "app-nsg")
        self.assertEqual(workload["subnets"][0]["route_table"], "app-routes")
        self.assertEqual(workload["associated_resources"]["Microsoft.Compute/virtualMachines"]["names"], ["app-vm"])
        self.assertEqual(workload["associated_resources"]["Microsoft.Network/networkInterfaces"]["count"], 1)
        self.assertEqual(workload["peerings"][0]["remote_name"], "data-vnet")
        self.assertEqual(workload["peerings"][0]["direction"], "Bidirectional in collected inventory")

    def test_customer_points_do_not_contain_resource_ids_or_recommendations(self):
        workload = next(
            bundle for bundle in _network_evidence(sample_subscriptions())
            if bundle["name"] == "workload-vnet"
        )
        points = _format_points(workload)
        rendered = "\n".join(points)
        self.assertIn("workload-vnet", rendered)
        self.assertIn("app-vm", rendered)
        self.assertIn("Microsoft.Compute/virtualMachines", rendered)
        self.assertIn("app-nsg", rendered)
        self.assertIn("Bidirectional in collected inventory", rendered)
        self.assertNotIn("/subscriptions/", rendered)
        self.assertNotIn("recommend", rendered.lower())
        self.assertNotIn('"resource_id"', rendered)

    @patch("app.ollama_enrichment.http.client.HTTPConnection")
    def test_local_request_returns_possible_usage_and_validates_evidence_types(self, connection):
        response = Mock(status=200)
        response.read.return_value = json.dumps({
            "done": True,
            "done_reason": "stop",
            "response": json.dumps({
                "possible_usage": "May support application workloads.",
                "based_on_resource_types": ["Microsoft.Compute/virtualMachines"],
            }),
        }).encode()
        connection.return_value.getresponse.return_value = response
        bundle = next(
            bundle for bundle in _network_evidence(sample_subscriptions())
            if bundle["name"] == "workload-vnet"
        )
        result = _request_review(_model_evidence(bundle))
        connection.assert_called_once_with("127.0.0.1", 11434, timeout=180)
        payload = json.loads(connection.return_value.request.call_args.args[2])
        self.assertEqual(payload["model"], "gemma3:1b")
        self.assertEqual(payload["format"]["properties"]["based_on_resource_types"]["items"]["enum"],
                         list(bundle["associated_resources"]))
        self.assertNotIn(VNET, payload["prompt"])
        self.assertNotIn("/subscriptions/", payload["prompt"])
        self.assertIn("Do not give recommendations", payload["prompt"])
        self.assertEqual(result["possible_usage"], "May support application workloads.")

    @patch("app.ollama_enrichment.http.client.HTTPConnection")
    def test_duplicate_valid_citations_are_deduplicated(self, connection):
        response = Mock(status=200)
        response.read.return_value = json.dumps({
            "done": True,
            "response": json.dumps({
                "possible_usage": "May support application workloads.",
                "based_on_resource_types": ["Virtual machines", "Virtual machines"],
            }),
        }).encode()
        connection.return_value.getresponse.return_value = response
        review = _request_review({
            "vnet": "test",
            "associated_resource_types": [{"type": "Virtual machines", "count": 1}],
        })
        self.assertEqual(review["based_on_resource_types"], ["Virtual machines"])
        self.assertEqual(connection.call_count, 1)

    @patch("app.ollama_enrichment.http.client.HTTPConnection")
    def test_invalid_summary_is_retried_and_successful_retry_is_used(self, connection):
        response = Mock(status=200)
        response.read.side_effect = [
            json.dumps({"done": True, "response": "not JSON"}).encode(),
            json.dumps({
                "done": True,
                "response": json.dumps({
                    "possible_usage": "May support application workloads.",
                    "based_on_resource_types": ["Virtual machines"],
                }),
            }).encode(),
        ]
        connection.return_value.getresponse.return_value = response
        with patch("builtins.print") as warning:
            review = _request_review({
                "vnet": "test",
                "associated_resource_types": [{"type": "Virtual machines", "count": 1}],
            })
        self.assertEqual(review["based_on_resource_types"], ["Virtual machines"])
        self.assertEqual(connection.call_count, 2)
        self.assertIn("Retrying (2/3)", warning.call_args.args[0])
        request_calls = connection.return_value.request.call_args_list
        retry = json.loads(request_calls[1].args[2])
        self.assertIn("previous response failed validation", retry["prompt"])
        self.assertIn("invalid summary JSON", retry["prompt"])

    @patch("app.ollama_enrichment.http.client.HTTPConnection")
    def test_invalid_summaries_exhaust_retries_with_reason(self, connection):
        response = Mock(status=200)
        response.read.return_value = json.dumps({
            "done": True,
            "response": json.dumps({
                "possible_usage": "May support application workloads.",
                "based_on_resource_types": ["Unknown"],
            }),
        }).encode()
        connection.return_value.getresponse.return_value = response
        with patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "after 3 attempts.*resource types"):
                _request_review({
                    "vnet": "test",
                    "associated_resource_types": [{"type": "Virtual machines", "count": 1}],
                })
        self.assertEqual(connection.call_count, 3)

    @patch("app.ollama_enrichment.http.client.HTTPConnection")
    def test_enrichment_returns_descriptive_points_for_each_vnet(self, connection):
        response = Mock(status=200)
        response.read.return_value = json.dumps({
            "done": True,
            "done_reason": "stop",
            "response": json.dumps({
                "possible_usage": "May support application workloads.",
                "based_on_resource_types": ["Microsoft.Compute/virtualMachines"],
            }),
        }).encode()
        connection.return_value.getresponse.return_value = response
        result = enrich_network(sample_subscriptions())
        self.assertEqual(len(result["vnet_summaries"]), 2)
        workload = next(
            item for item in result["vnet_summaries"]
            if item["name"] == "workload-vnet"
        )
        self.assertIn("May support application workloads.", workload["possible_usage"])
        self.assertIn("Microsoft.Compute/virtualMachines", workload["possible_usage"])
        self.assertIn("app-vm", "\n".join(workload["points"]))

    @patch("app.ollama_enrichment.http.client.HTTPConnection")
    def test_rejects_failed_or_out_of_scope_model_responses(self, connection):
        response = Mock(status=200)
        connection.return_value.getresponse.return_value = response
        evidence = {
            "vnet": "workload-vnet",
            "region": "eastus",
            "address_spaces": [],
            "subnet_count": 1,
            "associated_resource_types": [{"type": "Virtual machines", "count": 1}],
        }
        for data in (
            {"done": False, "response": "{}"},
            {"done": True, "done_reason": "length", "response": "{}"},
            {"done": True, "response": '{"possible_usage": "Maybe", "based_on_resource_types": ["Unknown"]}'},
            {"done": True, "response": '{"possible_usage": "You should deploy more VNets.", "based_on_resource_types": ["Virtual machines"]}'},
        ):
            response.read.return_value = json.dumps(data).encode()
            with self.subTest(data=data), self.assertRaises(RuntimeError):
                _request_review(evidence)
        response.status = 404
        with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
            _request_review(evidence)

    def test_rejects_invalid_port_and_oversized_model_evidence(self):
        with patch.dict("os.environ", {"OLLAMA_PORT": "invalid"}):
            with self.assertRaisesRegex(ValueError, "OLLAMA_PORT"):
                _request_review({"vnet": "test", "associated_resource_types": []})
        with patch.dict("os.environ", {"OLLAMA_PORT": "11434"}):
            with self.assertRaisesRegex(ValueError, "too large"):
                _request_review({
                    "vnet": "x" * 2501,
                    "associated_resource_types": [{"type": "x", "count": 1}],
                })

    def test_skips_model_call_when_no_associated_types_exist(self):
        with patch("app.ollama_enrichment._request_review") as request:
            result = enrich_network([{
                "display_name": "Empty",
                "inventory": {"vnets": [{"id": VNET, "name": "empty-vnet"}]},
            }])
        request.assert_not_called()
        self.assertEqual(
            result["vnet_summaries"][0]["possible_usage"],
            "Not clear from the collected resource types.",
        )


if __name__ == "__main__":
    unittest.main()
