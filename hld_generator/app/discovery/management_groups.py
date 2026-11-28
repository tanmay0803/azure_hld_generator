"""Read a management-group hierarchy independently of subscription inventory."""

from urllib.parse import quote

from app.discovery.client import ArmClient, ArmError


def get_management_group(client: ArmClient, name: str) -> dict:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Management group ID must not be empty.")
    tree = client.request(
        "/providers/Microsoft.Management/managementGroups/" + quote(name, safe=""),
        params={"api-version": "2020-05-01", "$expand": "children", "$recurse": "true"},
    )
    if (
        str(tree.get("name", "")).lower() != name.lower()
        or str(tree.get("type", "")).lower() != "microsoft.management/managementgroups"
    ):
        raise ArmError("Azure returned a hierarchy for an unexpected management group.")
    return tree
