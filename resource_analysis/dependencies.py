"""Discover configured Azure resource relationships without changing resources."""

import re
import sys

from arm_client import ArmClient, ArmError
from evidence import azure_token


RESOURCE_ID = re.compile(
    r"^/subscriptions/([^/]+)(?:/resourceGroups/([^/]+))?/providers/([^/]+)/(.+)$",
    re.IGNORECASE,
)


def parse_resource_id(value):
    if not isinstance(value, str):
        return None
    match = RESOURCE_ID.fullmatch(value)
    if not match:
        return None
    return {
        "subscription_id": match.group(1),
        "resource_group": match.group(2) or "",
        "provider": match.group(3),
        "path": match.group(4),
    }


def iter_resource_references(value, path="properties"):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from iter_resource_references(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from iter_resource_references(child, f"{path}[{index}]")
    elif parse_resource_id(value):
        yield value, path


def parent_resource_id(resource_id):
    marker = "/providers/"
    prefix, separator, suffix = resource_id.partition(marker)
    if not separator:
        return None
    segments = suffix.split("/")
    if len(segments) <= 3:
        return None
    return prefix + marker + "/".join(segments[:-2])


def relationship_label(path):
    value = path.casefold()
    if "virtualnetworkpeerings" in value or "remotevirtualnetwork" in value:
        return "Virtual network peering"
    if "networkinterfaces" in value:
        return "Network interface association"
    if "virtualmachine" in value:
        return "Virtual machine association"
    if "networksecuritygroup" in value:
        return "Network security group association"
    if "publicipaddress" in value:
        return "Public IP association"
    if "routetable" in value:
        return "Route table association"
    if "subnet" in value:
        return "Subnet association"
    if "privatelink" in value or "privateendpoint" in value:
        return "Private Link connection"
    if "serverfarmid" in value:
        return "App Service plan association"
    return "Configured resource reference"


def collect_dependencies(subscriptions, client=None):
    client = client or ArmClient(azure_token)
    subscriptions = sorted(set(subscriptions), key=str.casefold)
    selected = {subscription.casefold() for subscription in subscriptions}
    resources = {}
    coverage = []

    for subscription in subscriptions:
        try:
            items = list(client.list_resource_graph(subscription))
        except ArmError as error:
            coverage.append([subscription, "Azure Resource Graph", "Unavailable", 0, 0, str(error)])
            print(f"WARNING: {subscription}: Azure Resource Graph: {error}", file=sys.stderr)
            continue

        for item in items:
            resource_id = item.get("id")
            parsed = parse_resource_id(resource_id)
            if not parsed or parsed["subscription_id"].casefold() != subscription.casefold():
                raise ValueError("Azure Resource Graph returned a resource outside the requested subscription or with an invalid ID.")
            record = {
                "id": resource_id,
                "name": str(item.get("name") or ""),
                "type": str(item.get("type") or ""),
                "subscription_id": subscription,
                "properties": item.get("properties") if isinstance(item.get("properties"), (dict, list)) else {},
            }
            resources[resource_id.casefold()] = record

        coverage.append([
            subscription, "Azure Resource Graph", "Available", len(items), 0,
            "Configured resource references only; application-level dependencies and runtime traffic are not inferred.",
        ])

    edges = []
    seen = set()

    def add_edge(source, target_id, path, relationship):
        if source["id"].casefold() == target_id.casefold():
            return
        identity = (source["id"].casefold(), target_id.casefold(), path)
        if identity in seen:
            return
        seen.add(identity)
        target = resources.get(target_id.casefold())
        target_parts = parse_resource_id(target_id)
        if target:
            target_scope = "Returned by Azure Resource Graph"
        elif target_parts and target_parts["subscription_id"].casefold() in selected:
            target_scope = "Not returned (unindexed or inaccessible)"
        else:
            target_scope = "Outside queried subscriptions"
        edges.append([
            source["subscription_id"], source["id"], source["type"], source["name"],
            relationship, path, target_id,
            target["type"] if target else "", target["name"] if target else "",
            target_scope,
        ])

    for resource in resources.values():
        for reference, path in iter_resource_references(resource["properties"]):
            add_edge(resource, reference, path, relationship_label(path))
        parent_id = parent_resource_id(resource["id"])
        if parent_id and parent_id.casefold() in resources:
            add_edge(resource, parent_id, "resourceId", "Parent-child containment")

    counts = {}
    for edge in edges:
        counts[edge[0].casefold()] = counts.get(edge[0].casefold(), 0) + 1
    for row in coverage:
        row[4] = counts.get(row[0].casefold(), 0)
        if row[2] == "Available" and row[3] == 0:
            row[5] = "No resources returned; confirm subscription scope and Azure Resource Graph visibility."

    return {"edges": edges, "coverage": coverage}
