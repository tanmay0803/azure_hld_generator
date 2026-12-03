import io
import json
import sys
import unittest
from http.client import HTTPConnection, InvalidURL
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from arm_client import ArmClient, ArmError


class ArmClientTests(unittest.TestCase):
    def test_pagination_encodes_token_spaces_without_double_encoding(self):
        client = ArmClient(lambda: "token")
        next_link = (
            "https://management.azure.com/backupJobs?api-version=2025-07-01"
            "&$skiptoken=1!48!first 1!88!second%2B%2F%3D"
        )
        pages = [
            {"value": [{"id": "first"}], "nextLink": next_link},
            {"value": [{"id": "second"}]},
        ]
        urls = []

        def open_checked(request, *, timeout):
            connection = HTTPConnection("management.azure.com")
            try:
                # Exercise the real path validator without opening a socket.
                connection.putrequest("GET", request.selector)
            finally:
                connection.close()
            urls.append(request.full_url)
            return io.BytesIO(json.dumps(pages.pop(0)).encode())

        with patch.object(client.opener, "open", side_effect=open_checked):
            items = list(client.list_items("/backupJobs", params={"api-version": "2025-07-01"}))
        self.assertEqual(items, [{"id": "first"}, {"id": "second"}])
        self.assertEqual(urls[1], next_link.replace(" ", "%20"))
        self.assertNotIn("%252B", urls[1])

    def test_invalid_transport_url_is_reported_without_token(self):
        client = ArmClient(lambda: "token")
        with patch.object(client.opener, "open", side_effect=InvalidURL("PRIVATE-CONTINUATION-TOKEN")) as request:
            with self.assertRaisesRegex(ArmError, "request URL is invalid") as error:
                client.request("/backupJobs")
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertEqual(request.call_count, 1)

    def test_escaped_continuation_still_rejects_another_host(self):
        client = ArmClient(lambda: "token")
        response = io.BytesIO(json.dumps({
            "value": [{"id": "first"}],
            "nextLink": "https://example.invalid/backupJobs?$skiptoken=first second",
        }).encode())
        with patch.object(client.opener, "open", return_value=response) as request:
            with self.assertRaisesRegex(ValueError, "must target"):
                list(client.list_items("/backupJobs"))
        self.assertEqual(request.call_count, 1)

    def test_retries_throttling_and_preserves_read_request(self):
        client = ArmClient(lambda: "token")
        response = io.BytesIO(json.dumps({"value": []}).encode())
        error = HTTPError("https://management.azure.com/", 429, "Throttled", {"Retry-After": "1"}, None)
        with patch.object(client.opener, "open", side_effect=[error, response]) as request:
            with patch("arm_client.time.sleep") as sleep:
                self.assertEqual(client.request("/subscriptions"), {"value": []})
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args.args[0].method, "GET")
        sleep.assert_called_once_with(1)

    def test_permission_errors_are_not_retried_or_hidden(self):
        client = ArmClient(lambda: "token")
        error = HTTPError("https://management.azure.com/", 403, "Forbidden", {}, None)
        with patch.object(client.opener, "open", side_effect=error) as request:
            with self.assertRaisesRegex(ArmError, "HTTP 403"):
                client.request("/subscriptions")
        self.assertEqual(request.call_count, 1)

    def test_retries_are_bounded(self):
        client = ArmClient(lambda: "token")
        error = HTTPError("https://management.azure.com/", 503, "Unavailable", {}, None)
        with patch.object(client.opener, "open", side_effect=error) as request:
            with patch("arm_client.time.sleep"):
                with self.assertRaisesRegex(ArmError, "HTTP 503"):
                    client.request("/subscriptions")
        self.assertEqual(request.call_count, 3)


if __name__ == "__main__":
    unittest.main()
