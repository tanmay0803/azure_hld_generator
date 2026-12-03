import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from arm_client import ArmClient, ArmError
from dependencies import collect_dependencies


SUB = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
VNET = f"/subscriptions/{SUB}/resourceGroups/network/providers/Microsoft.Network/virtualNetworks/hub"
REMOTE_VNET = f"/subscriptions/{OTHER}/resourceGroups/network/providers/Microsoft.Network/virtualNetworks/spoke"
NIC = f"/subscriptions/{SUB}/resourceGroups/workload/providers/Microsoft.Network/networkInterfaces/nic"
VM = f"/subscriptions/{SUB}/resourceGroups/workload/providers/Microsoft.Compute/virtualMachines/vm"
NSG = f"/subscriptions/{SUB}/resourceGroups/network/providers/Microsoft.Network/networkSecurityGroups/nsg"
EXTENSION = VM + "/extensions/agent"


class FakeGraphClient:
    def list_resource_graph(self, subscription):
        return iter([
            {
                "id": VNET, "name": "hub", "type": "Microsoft.Network/virtualNetworks",
                "properties": {
                    "virtualNetworkPeerings": [{
                        "properties": {"remoteVirtualNetwork": {"id": REMOTE_VNET}},
                    }],
                    "subnets": [{
                        "properties": {"networkSecurityGroup": {"id": NSG}},
                    }],
                },
            },
            {
                "id": NIC, "name": "nic", "type": "Microsoft.Network/networkInterfaces",
                "properties": {
                    "virtualMachine": {"id": VM},
                    "ipConfigurations": [{
                        "properties": {"subnet": {"id": VNET + "/subnets/app"}},
                    }],
                },
            },
            {
                "id": VM, "name": "vm", "type": "Microsoft.Compute/virtualMachines",
                "properties": {"networkProfile": {"networkInterfaces": [{"id": NIC}]}},
            },
            {
                "id": NSG, "name": "nsg", "type": "Microsoft.Network/networkSecurityGroups",
                "properties": {},
            },
            {
                "id": EXTENSION, "name": "agent",
                "type": "Microsoft.Compute/virtualMachines/extensions", "properties": {},
            },
        ])


class DependencyTests(unittest.TestCase):
    def test_discovers_network_references_peering_and_parent_child_edges(self):
        result = collect_dependencies([SUB], client=FakeGraphClient())
        edges = result["edges"]
        relationships = {(row[3], row[4], row[6], row[9]) for row in edges}

        self.assertIn(("hub", "Virtual network peering", REMOTE_VNET, "Outside queried subscriptions"), relationships)
        self.assertIn(("nic", "Virtual machine association", VM, "Returned by Azure Resource Graph"), relationships)
        self.assertIn(("vm", "Network interface association", NIC, "Returned by Azure Resource Graph"), relationships)
        self.assertIn(("agent", "Parent-child containment", VM, "Returned by Azure Resource Graph"), relationships)
        self.assertTrue(any(row[4] == "Subnet association" for row in edges))
        self.assertEqual(result["coverage"][0][2], "Available")
        self.assertEqual(result["coverage"][0][3], 5)
        self.assertEqual(result["coverage"][0][4], len(edges))

    def test_resource_graph_paginates_with_skip_token(self):
        client = ArmClient(lambda: "token")
        first_page = [{"id": f"resource-{index}"} for index in range(1000)]
        last_page = [{"id": "resource-1000"}]
        pages = [
            {
                "data": first_page, "count": 1000, "totalRecords": 1001,
                "resultTruncated": "false", "$skipToken": "next-page",
            },
            {
                "data": last_page, "count": 1, "totalRecords": 1001,
                "resultTruncated": "false",
            },
        ]
        with patch.object(client, "request", side_effect=pages) as request:
            self.assertEqual(
                list(client.list_resource_graph(SUB)),
                first_page + last_page,
            )
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[0].kwargs["body"]["subscriptions"], [SUB])
        self.assertEqual(request.call_args_list[1].kwargs["body"]["options"]["$skipToken"], "next-page")

    def test_resource_graph_rejects_truncated_results_without_next_page(self):
        client = ArmClient(lambda: "token")
        for flag in (True, "true"):
            with self.subTest(resultTruncated=flag):
                with patch.object(client, "request", return_value={
                    "data": [{"id": "partial"}], "resultTruncated": flag,
                }):
                    with self.assertRaisesRegex(ArmError, "truncated results"):
                        list(client.list_resource_graph(SUB))

    def test_resource_graph_rejects_missing_rows_after_pagination(self):
        client = ArmClient(lambda: "token")
        pages = [
            {"data": [{"id": "first"}], "totalRecords": 3, "$skipToken": "next-page"},
            {"data": [{"id": "second"}], "count": 1, "totalRecords": 3},
        ]
        with patch.object(client, "request", side_effect=pages):
            with self.assertRaisesRegex(ArmError, "truncated results"):
                list(client.list_resource_graph(SUB))


if __name__ == "__main__":
    unittest.main()
