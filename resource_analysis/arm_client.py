"""Read-only, paginated ARM requests for the standalone assessment package."""

import json
import time
from http.client import InvalidURL
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ArmError(RuntimeError):
    """Azure authentication, request or response failure."""


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ArmClient:
    def __init__(self, token_provider, timeout=30):
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.token_provider = token_provider
        self.timeout = timeout
        self.opener = build_opener(RejectRedirects())

    @staticmethod
    def url(value):
        if not isinstance(value, str) or not value:
            raise ValueError("ARM URL must not be empty")
        url = urljoin("https://management.azure.com/", value)
        parts = urlsplit(url)
        if (
            parts.scheme != "https" or parts.hostname != "management.azure.com"
            or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443) or parts.fragment
        ):
            raise ValueError("ARM requests must target https://management.azure.com")
        # Preserve URI delimiters and existing escapes in opaque continuation tokens.
        return quote(url, safe=":/?#[]@!$&'()*+,;=%")

    def request(self, path, *, params=None, body=None):
        url = self.url(path)
        if params:
            url += ("&" if urlsplit(url).query else "?") + urlencode(params)
        token = self.token_provider()
        if not isinstance(token, str) or not token.strip():
            raise ArmError("Azure ARM token is unavailable")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(
            url, data=data, headers=headers,
            method="POST" if data is not None else "GET",
        )
        for attempt in range(3):
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    result = json.load(response)
                break
            except HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise ArmError(f"Azure Resource Manager returned HTTP {error.code}") from error
                retry_after = error.headers.get("Retry-After", "") if error.headers else ""
                delay = min(int(retry_after), 30) if retry_after.isdigit() else 2 ** attempt
                time.sleep(delay)
            except (URLError, TimeoutError, OSError) as error:
                raise ArmError("Azure Resource Manager request failed") from error
            except InvalidURL as error:
                raise ArmError("Azure Resource Manager request URL is invalid") from error
            except (ValueError, UnicodeDecodeError) as error:
                raise ArmError("Azure Resource Manager returned invalid JSON") from error
        if not isinstance(result, dict):
            raise ArmError("Azure Resource Manager returned a non-object response")
        return result

    def list_resource_graph(self, subscription_id):
        path = "/providers/Microsoft.ResourceGraph/resources"
        body = {
            "subscriptions": [subscription_id],
            "query": (
                "Resources | project id, name, type, resourceGroup, "
                "subscriptionId, properties | order by id asc"
            ),
            "options": {"$top": 1000},
        }
        visited = set()
        retrieved = 0
        while True:
            page = self.request(path, params={"api-version": "2022-10-01"}, body=body)
            values = page.get("data")
            if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
                raise ArmError("Azure Resource Graph returned an invalid resource list")
            retrieved += len(values)
            yield from values
            token = page.get("$skipToken")
            if token is None:
                total = page.get("totalRecords")
                if str(page.get("resultTruncated")).casefold() == "true" or (
                    isinstance(total, int) and retrieved < total
                ):
                    raise ArmError(
                        "Azure Resource Graph truncated results without a continuation token; "
                        "the dependency inventory is incomplete"
                    )
                return
            if not isinstance(token, str) or not token or token in visited:
                raise ArmError("Azure Resource Graph returned an invalid or repeated skip token")
            visited.add(token)
            body["options"]["$skipToken"] = token

    def list_items(self, path, *, params=None):
        url = self.url(path)
        visited = set()
        while url:
            if url in visited:
                raise ArmError("Azure Resource Manager pagination repeated a URL")
            visited.add(url)
            page = self.request(url, params=params)
            params = None
            values = page.get("value")
            if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
                raise ArmError("Azure Resource Manager returned an invalid list")
            yield from values
            next_link = page.get("nextLink")
            if next_link is not None and not isinstance(next_link, str):
                raise ArmError("Azure Resource Manager returned an invalid nextLink")
            url = self.url(next_link) if next_link else ""
