"""Select subscriptions visible to the authenticated Azure user."""

from dataclasses import dataclass
from uuid import UUID

from app.discovery.client import ArmClient, ArmError


_API_VERSION = "2022-12-01"


@dataclass(frozen=True)
class Subscription:
    id: str
    name: str
    state: str


def _subscription_id(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Subscription ID must be a UUID string")
    try:
        return str(UUID(value))
    except ValueError as error:
        raise ValueError("Subscription ID must be a UUID string") from error


def list_subscriptions(client: ArmClient) -> list[Subscription]:
    subscriptions = []
    seen = set()
    for item in client.list_items(
        "/subscriptions", params={"api-version": _API_VERSION}
    ):
        try:
            subscription_id = _subscription_id(item.get("subscriptionId"))
            name = item["displayName"]
            state = item["state"]
        except (KeyError, ValueError) as error:
            raise ArmError("Azure returned an invalid subscription") from error
        if not isinstance(name, str) or not name or not isinstance(state, str) or not state:
            raise ArmError("Azure returned an invalid subscription")
        if subscription_id in seen:
            raise ArmError("Azure returned a duplicate subscription")
        seen.add(subscription_id)
        subscriptions.append(Subscription(subscription_id, name, state))
    return subscriptions


def select_subscriptions(
    available: list[Subscription], selected_ids: list[str]
) -> list[Subscription]:
    """Use all visible subscriptions when no explicit selection was made."""
    selected = {_subscription_id(value) for value in selected_ids}
    if not selected:
        return list(available)
    available_ids = {item.id for item in available}
    if selected - available_ids:
        raise ValueError("Selected subscriptions are not available in the requested scope")
    return [item for item in available if item.id in selected]


def list_inventory_subscriptions(data: dict) -> list[Subscription]:
    """Read subscription identities from an imported inventory, without Azure access."""
    if not isinstance(data, dict) or not isinstance(data.get("subscriptions"), list):
        raise ValueError("Inventory must contain a subscriptions list.")
    result = []
    seen = set()
    for item in data["subscriptions"]:
        if not isinstance(item, dict):
            raise ValueError("Inventory contains an invalid subscription entry.")
        sid = _subscription_id(item.get("subscription_id"))
        if sid in seen:
            raise ValueError("Inventory contains duplicate subscription IDs.")
        name = item.get("display_name", sid)
        state = item.get("state", "Not recorded")
        if not isinstance(name, str) or not isinstance(state, str):
            raise ValueError("Inventory contains invalid subscription metadata.")
        seen.add(sid)
        result.append(Subscription(sid, name, state))
    if not result:
        raise ValueError("Inventory contains no subscriptions.")
    return result
