"""Azure Resource Manager requests using a caller-supplied delegated token."""

import json
from collections.abc import Callable, Iterator, Mapping
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_ARM_ORIGIN = "https://management.azure.com"


class ArmError(RuntimeError):
    """An Azure Resource Manager request or response failed."""


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ArmClient:
    def __init__(self, token_provider: Callable[[], str], timeout: float = 30):
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._token_provider = token_provider
        self._timeout = timeout
        self._opener = build_opener(_RejectRedirects())

    @staticmethod
    def _url(path_or_url: str) -> str:
        if not isinstance(path_or_url, str) or not path_or_url:
            raise ValueError("ARM URL must not be empty")
        url = urljoin(_ARM_ORIGIN + "/", path_or_url)
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != "management.azure.com"
            or parts.username is not None
            or parts.password is not None
            or parts.port not in (None, 443)
            or parts.fragment
        ):
            raise ValueError("ARM requests must target https://management.azure.com")
        return url

    def request(
        self,
        path_or_url: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = self._url(path_or_url)
        if params:
            url += ("&" if urlsplit(url).query else "?") + urlencode(params)
        token = self._token_provider()
        if not isinstance(token, str) or not token.strip():
            raise ArmError("Delegated Azure access token is unavailable")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(
            url,
            data=payload,
            headers=headers,
            method="POST" if body is not None else "GET",
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                result = json.load(response)
        except HTTPError as error:
            raise ArmError(f"Azure Resource Manager returned HTTP {error.code}") from error
        except (URLError, TimeoutError, OSError) as error:
            raise ArmError("Azure Resource Manager request failed") from error
        except (ValueError, UnicodeDecodeError) as error:
            raise ArmError("Azure Resource Manager returned invalid JSON") from error
        if not isinstance(result, dict):
            raise ArmError("Azure Resource Manager returned a non-object response")
        return result

    def list_items(
        self, path_or_url: str, *, params: Mapping[str, str] | None = None
    ) -> Iterator[dict[str, Any]]:
        url = self._url(path_or_url)
        visited: set[str] = set()
        while url:
            if url in visited:
                raise ArmError("Azure Resource Manager pagination repeated a URL")
            visited.add(url)
            page = self.request(url, params=params)
            params = None
            values = page.get("value")
            if not isinstance(values, list) or not all(
                isinstance(item, dict) for item in values
            ):
                raise ArmError("Azure Resource Manager returned an invalid list")
            yield from values
            next_link = page.get("nextLink")
            if next_link is not None and not isinstance(next_link, str):
                raise ArmError("Azure Resource Manager returned an invalid nextLink")
            url = self._url(next_link) if next_link else ""
