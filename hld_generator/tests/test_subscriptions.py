import unittest
from unittest.mock import Mock

from app.discovery.client import ArmError
from app.discovery.subscriptions import (
    Subscription,
    list_subscriptions,
    list_inventory_subscriptions,
    select_subscriptions,
)


ID_ONE = "0e4fc522-01e3-48fb-83ef-785404238539"
ID_TWO = "c302010d-d497-4b79-9db4-31a348913403"
ID_UNKNOWN = "9961487e-7de8-4e50-8b84-e9cf8ae61a38"


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.list_items.return_value = iter([
            {"subscriptionId": ID_ONE, "displayName": "One", "state": "Enabled"},
            {"subscriptionId": ID_TWO, "displayName": "Two", "state": "Enabled"},
        ])

    def test_list_subscriptions_and_select_all_or_subset(self):
        available = list_subscriptions(self.client)
        self.assertEqual(len(available), 2)
        self.client.list_items.assert_called_once_with(
            "/subscriptions", params={"api-version": "2022-12-01"}
        )
        self.assertEqual(select_subscriptions(available, []), available)
        self.assertEqual(
            select_subscriptions(available, [ID_TWO.upper()]),
            [Subscription(ID_TWO, "Two", "Enabled")],
        )

    def test_unavailable_or_invalid_selection_is_rejected(self):
        available = list_subscriptions(self.client)
        with self.assertRaisesRegex(ValueError, "not available"):
            select_subscriptions(available, [ID_UNKNOWN])
        with self.assertRaisesRegex(ValueError, "UUID"):
            select_subscriptions(available, ["not-a-subscription"])

    def test_invalid_or_duplicate_subscription_response_is_rejected(self):
        self.client.list_items.return_value = iter([{"displayName": "One"}])
        with self.assertRaisesRegex(ArmError, "invalid subscription"):
            list_subscriptions(self.client)
        item = {"subscriptionId": ID_ONE, "displayName": "One", "state": "Enabled"}
        self.client.list_items.return_value = iter([item, item])
        with self.assertRaisesRegex(ArmError, "duplicate subscription"):
            list_subscriptions(self.client)

    def test_inventory_subscription_ids_are_validated_without_azure(self):
        item = {"subscription_id": ID_ONE.upper(), "display_name": "Customer", "state": "Enabled"}
        self.assertEqual(list_inventory_subscriptions({"subscriptions": [item]}),
                         [Subscription(ID_ONE, "Customer", "Enabled")])
        for data in ({}, {"subscriptions": []}, {"subscriptions": [item, item]},
                     {"subscriptions": [{"subscription_id": "invalid"}]}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                list_inventory_subscriptions(data)


if __name__ == "__main__":
    unittest.main()
