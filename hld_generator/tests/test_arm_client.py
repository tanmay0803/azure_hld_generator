import io
import json
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

from app.discovery.client import ArmClient, ArmError


class Response(io.BytesIO):
    def __init__(self, data):
        super().__init__(json.dumps(data).encode("utf-8"))


class ArmClientTests(unittest.TestCase):
    def setUp(self):
        self.client = ArmClient(lambda: "delegated-token")
        self.client._opener = Mock()

    def test_paginated_list_uses_token_and_preserves_next_link(self):
        self.client._opener.open.side_effect = [
            Response({"value": [{"id": "one"}], "nextLink": "https://management.azure.com/next?skip=1"}),
            Response({"value": [{"id": "two"}]}),
        ]
        result = list(self.client.list_items("/subscriptions", params={"api-version": "2022-12-01"}))
        self.assertEqual(result, [{"id": "one"}, {"id": "two"}])
        first, second = [call.args[0] for call in self.client._opener.open.call_args_list]
        self.assertEqual(first.get_header("Authorization"), "Bearer delegated-token")
        self.assertIn("api-version=2022-12-01", first.full_url)
        self.assertEqual(second.full_url, "https://management.azure.com/next?skip=1")

    def test_rejects_untrusted_pagination_before_sending_token(self):
        self.client._opener.open.return_value = Response({
            "value": [],
            "nextLink": "https://attacker.example/next",
        })
        with self.assertRaises(ValueError):
            list(self.client.list_items("/subscriptions"))
        self.assertEqual(self.client._opener.open.call_count, 1)

    def test_rejects_repeated_pagination_and_invalid_data(self):
        self.client._opener.open.return_value = Response({
            "value": [],
            "nextLink": "https://management.azure.com/subscriptions",
        })
        with self.assertRaisesRegex(ArmError, "pagination repeated"):
            list(self.client.list_items("/subscriptions"))
        self.client._opener.open.return_value = Response({"value": "invalid"})
        with self.assertRaisesRegex(ArmError, "invalid list"):
            list(self.client.list_items("/subscriptions"))

    def test_request_surfaces_http_error_without_token(self):
        self.client._opener.open.side_effect = HTTPError(
            "https://management.azure.com/subscriptions", 403, "Forbidden", {}, None
        )
        with self.assertRaisesRegex(ArmError, "HTTP 403") as error:
            self.client.request("/subscriptions")
        self.assertNotIn("delegated-token", str(error.exception))


if __name__ == "__main__":
    unittest.main()
