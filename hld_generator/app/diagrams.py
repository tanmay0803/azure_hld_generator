"""Render local, IP-free Azure diagrams without sending inventory to a model."""

from collections import Counter
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont

from app.azure_icons import azure_icon


BLUE = "#0078D4"
INK = "#183247"
BACKGROUND = "#F4F8FC"
FONT = ImageFont.load_default(size=24)
SMALL_FONT = ImageFont.load_default(size=20)
TITLE_FONT = ImageFont.load_default(size=34)
RESOURCE_ID = re.compile(
    r"^/subscriptions/[^/]+/resourcegroups/[^/]+/providers/"
    r"([a-z0-9.]+)/([a-z0-9]+)(?:/[^/]+)(.*)$",
    re.IGNORECASE,
)
LABELS = {
    "microsoft.compute/virtualmachines": "Virtual Machines",
    "microsoft.compute/disks": "Managed Disks",
    "microsoft.compute/virtualmachinescalesets": "VM Scale Sets",
    "microsoft.network/virtualnetworks": "Virtual Networks",
    "microsoft.network/virtualnetworks/subnets": "Subnets",
    "microsoft.network/virtualnetworks/virtualnetworkpeerings": "VNet Peerings",
    "microsoft.network/networkinterfaces": "Network Interfaces",
    "microsoft.network/networksecuritygroups": "Network Security Groups",
    "microsoft.network/routetables": "Route Tables",
    "microsoft.network/publicipaddresses": "Public IP Resources",
    "microsoft.network/privateendpoints": "Private Endpoints",
    "microsoft.network/privatednszones": "Private DNS Zones",
    "microsoft.network/loadbalancers": "Load Balancers",
    "microsoft.network/natgateways": "NAT Gateways",
    "microsoft.network/applicationgateways": "Application Gateways",
    "microsoft.network/azurefirewalls": "Azure Firewall",
    "microsoft.web/sites": "App Service / Functions",
    "microsoft.web/serverfarms": "App Service Plans",
    "microsoft.operationalinsights/workspaces": "Log Analytics Workspaces",
    "microsoft.insights/components": "Application Insights",
    "microsoft.insights/metricalerts": "Metric Alerts",
    "microsoft.insights/scheduledqueryrules": "Log Query Alerts",
    "microsoft.insights/datacollectionrules": "Data Collection Rules",
    "microsoft.storage/storageaccounts": "Storage Accounts",
    "microsoft.keyvault/vaults": "Key Vault",
    "microsoft.containerservice/managedclusters": "AKS",
}


def resource_type(resource_id: str) -> str | None:
    match = RESOURCE_ID.fullmatch(resource_id)
    if not match:
        return None
    namespace, kind, remainder = match.groups()
    child_types = remainder.strip("/").split("/")[::2] if remainder else []
    if any(not re.fullmatch(r"[a-z0-9]+", child, re.IGNORECASE) for child in child_types):
        return None
    return "/".join([namespace, kind, *child_types]).lower()


def dependency_summary(subscriptions: list[dict]) -> tuple[Counter, Counter]:
    """Count resources and explicit references; do not infer application traffic."""
    resources = {}
    for subscription in subscriptions:
        for items in (subscription.get("inventory") or {}).values():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                identifier = item.get("id")
                if isinstance(identifier, str) and resource_type(identifier):
                    resources.setdefault(identifier.rstrip("/").lower(), item)

    def references(value):
        if isinstance(value, dict):
            for key, nested in value.items():
                if key.lower() not in {"tags", "vendor_detection"}:
                    yield from references(nested)
        elif isinstance(value, list):
            for nested in value:
                yield from references(nested)
        elif isinstance(value, str) and resource_type(value):
            yield value.rstrip("/").lower()

    counts = Counter(resource_type(identifier) for identifier in resources)
    edges = Counter()
    for source, item in resources.items():
        # Collapse duplicate references within one resource, not distinct resources.
        targets = set(references(item)) - {source}
        for target in targets:
            if target in resources:
                edges[(resource_type(source), resource_type(target))] += 1
    return counts, edges


def label(kind: str) -> str:
    # Only validated provider/type tokens are used, never resource names or addresses.
    return LABELS.get(kind, kind.replace("/", " / "))


def canvas(title: str, subtitle: str, height: int):
    image = Image.new("RGB", (1600, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1600, 12), fill=BLUE)
    draw.text((50, 35), title, font=TITLE_FONT, fill=INK)
    draw.text((50, 85), subtitle, font=SMALL_FONT, fill=INK)
    return image, draw


def wrapped_lines(draw, text: str, width: int):
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            if draw.textlength(word, font=FONT) > width:
                if line:
                    lines.append(line)
                    line = ""
                chunk = ""
                for character in word:
                    if chunk and draw.textlength(chunk + character, font=FONT) > width:
                        lines.append(chunk)
                        chunk = ""
                    chunk += character
                line = chunk
                continue
            candidate = f"{line} {word}".strip()
            if line and draw.textlength(candidate, font=FONT) > width:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return lines


def box(draw, bounds, text: str):
    draw.rounded_rectangle(bounds, radius=16, fill="white", outline=BLUE, width=3)
    lines = wrapped_lines(draw, text, bounds[2] - bounds[0] - 30)
    x = (bounds[0] + bounds[2]) / 2
    y = (bounds[1] + bounds[3]) / 2 - len(lines) * 16
    for line in lines:
        draw.text((x, y), line, font=FONT, fill=INK, anchor="mt")
        y += 32


def arrow(draw, start, end):
    draw.line((start, end), fill=BLUE, width=4)
    x, y = end
    if start[0] == x:
        direction = 1 if y > start[1] else -1
        points = [(x, y), (x - 9, y - direction * 15), (x + 9, y - direction * 15)]
    else:
        direction = 1 if x > start[0] else -1
        points = [(x, y), (x - direction * 15, y - 9), (x - direction * 15, y + 9)]
    draw.polygon(points, fill=BLUE)


def render_dependencies(subscriptions: list[dict], output: Path) -> list[Path]:
    counts, edges = dependency_summary(subscriptions)
    rows = sorted(edges.items())
    pages = [rows[index:index + 8] for index in range(0, len(rows), 8)] or [[]]
    paths = []
    for page_number, page in enumerate(pages, 1):
        height = 240 + max(1, len(page)) * 150
        image, draw = canvas(
            f"Observed Azure Resource References - {page_number}/{len(pages)}",
            "Type-level aggregation | Collected configuration only | No IP addresses or customer names",
            height,
        )
        for index, ((source, target), count) in enumerate(page):
            top = 140 + index * 150
            box(draw, (50, top, 570, top + 115), f"{label(source)}\n{counts[source]} collected")
            box(draw, (1030, top, 1550, top + 115), f"{label(target)}\n{counts[target]} collected")
            arrow(draw, (590, top + 65), (1010, top + 65))
            draw.text((800, top + 15), f"{count} resource reference(s)", font=SMALL_FONT, fill=INK, anchor="mt")
        if not page:
            draw.text((50, 170), "No references between collected resources were available.", font=FONT, fill=INK)
        draw.text((50, height - 65), "Arrows mean configuration references, not validated traffic flow. Unlinked resources are omitted.", font=SMALL_FONT, fill=INK)
        path = output.with_suffix(f".dependencies-{page_number}.png")
        image.save(path)
        paths.append(path)
    return paths


def safe_name(value: str) -> str:
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d+)?\b", "[address omitted]", str(value))
    text = re.sub(r"(?<!\w)(?:[0-9a-fA-F]*:){2,}[0-9a-fA-F]*(?:/\d+)?(?!\w)", "[address omitted]", text)
    return text if len(text) <= 36 else text[:33] + "..."


def hierarchy_children(node: dict) -> list[dict]:
    children = node.get("children", (node.get("properties") or {}).get("children", []))
    if children is None:
        return []
    if not isinstance(children, list) or not all(isinstance(child, dict) for child in children):
        raise ValueError("Management-group hierarchy contains invalid children.")
    return children


def hierarchy_name(node: dict) -> str:
    return safe_name(
        node.get("displayName") or (node.get("properties") or {}).get("displayName")
        or node.get("name") or str(node.get("id", "")).rsplit("/", 1)[-1]
    )


def render_management_hierarchy(evidence: dict, output: Path) -> list[Path]:
    if evidence.get("status") != "available":
        return []
    tree = evidence.get("tree")
    if (
        not isinstance(tree, dict)
        or str(tree.get("name", "")).lower() != str(evidence.get("requested_management_group", "")).lower()
    ):
        raise ValueError("Hierarchy evidence does not match the requested management group.")
    branches = []

    def walk(node):
        children = hierarchy_children(node)
        if children or node is tree:
            branches.append((node, children))
        for child in children:
            walk(child)

    walk(tree)
    paths = []
    for parent, children in branches:
        for offset in range(0, max(1, len(children)), 5):
            page = children[offset:offset + 5]
            height = max(650, 240 + len(page) * 180)
            image, draw = canvas(
                "Actual Management-Group Hierarchy",
                f"{evidence.get('source', 'Hierarchy evidence')} | Separate from account-visible subscription scope",
                height,
            )
            centre = (140 + height - 120) // 2
            box(draw, (50, centre - 100, 610, centre + 100), f"Management Group\n{hierarchy_name(parent)}")
            for index, child in enumerate(page):
                top = 140 + index * 180
                kind = "Subscription" if str(child.get("type", "")).lower().endswith("subscriptions") else "Management Group"
                box(draw, (1000, top, 1550, top + 130), f"{kind}\n{hierarchy_name(child)}")
                draw.line(((620, centre), (800, centre), (800, top + 65)), fill=BLUE, width=4)
                arrow(draw, (800, top + 65), (990, top + 65))
            if not page:
                draw.text((700, centre), "No child nodes returned by Azure.", font=SMALL_FONT, fill=INK)
            draw.text((50, height - 60), "Only returned parent-child relationships are shown. All-visible inventory is not placed under this MG.", font=SMALL_FONT, fill=INK)
            path = output.with_suffix(f".management-groups-{len(paths) + 1}.png")
            image.save(path)
            paths.append(path)
    return paths


def network_topology(subscriptions: list[dict]) -> tuple[dict, dict]:
    nodes = {}
    edges = {}
    for index, subscription in enumerate(subscriptions, 1):
        for vnet in (subscription.get("inventory") or {}).get("vnets", []):
            identifier = str(vnet.get("id", "")).lower()
            if resource_type(identifier) == "microsoft.network/virtualnetworks":
                nodes[identifier] = {
                    "name": safe_name(vnet.get("name", "Virtual Network")),
                    "subscription": f"S{index}", "services": {}, "external": False,
                }

    def attach(vnet_id, category, identifier):
        if vnet_id in nodes and identifier:
            nodes[vnet_id]["services"].setdefault(category, set()).add(str(identifier).lower())

    def subnet_vnet(identifier):
        return str(identifier).lower().split("/subnets/", 1)[0]

    def add_subnet(subnet):
        identifier = subnet.get("id", "")
        vnet_id = subnet_vnet(identifier)
        attach(vnet_id, "Subnets", identifier)
        attach(vnet_id, "NSGs", subnet.get("nsg_id") or (subnet.get("networkSecurityGroup") or {}).get("id"))
        attach(vnet_id, "Route tables", subnet.get("route_table_id") or (subnet.get("routeTable") or {}).get("id"))

    def add_peering(source, peering):
        props = peering.get("properties") or peering
        remote = str((props.get("remoteVirtualNetwork") or {}).get("id", "")).lower()
        if source not in nodes or resource_type(remote) != "microsoft.network/virtualnetworks":
            return
        if source == remote:
            raise ValueError("Collected peering refers to its own virtual network.")
        if remote not in nodes:
            nodes[remote] = {
                "name": safe_name(remote.rsplit("/", 1)[-1]), "external": True,
                "subscription": "Outside collected scope", "services": {},
            }
        pair = tuple(sorted((source, remote)))
        edge = edges.setdefault(pair, {"states": set(), "directions": set()})
        edge["states"].add(safe_name(props.get("peeringState") or "State unavailable"))
        edge["directions"].add((source, remote))

    for subscription in subscriptions:
        inventory = subscription.get("inventory") or {}
        for vnet in inventory.get("vnets", []):
            identifier = str(vnet.get("id", "")).lower()
            for subnet in vnet.get("subnets", []) or []:
                add_subnet(subnet)
            for peering in vnet.get("virtualNetworkPeerings", []) or []:
                add_peering(identifier, peering)
        for subnet in inventory.get("subnets", []):
            add_subnet(subnet)
        for peering in inventory.get("peerings", []):
            source = str(peering.get("id", "")).lower().split("/virtualnetworkpeerings/", 1)[0]
            add_peering(source, peering)
        for collection, category in (
            ("network_interfaces", "NICs"), ("private_endpoints", "Private endpoints"),
            ("firewalls", "Firewalls"), ("bastions", "Bastion hosts"),
        ):
            for resource in inventory.get(collection, []):
                props = resource.get("properties") or resource
                associated = set()
                subnet = props.get("subnet") or {}
                if subnet.get("id"):
                    associated.add(subnet_vnet(subnet["id"]))
                virtual_network = props.get("virtualNetwork") or {}
                if virtual_network.get("id"):
                    associated.add(str(virtual_network["id"]).lower())
                for configuration in props.get("ipConfigurations", []) or []:
                    config_props = configuration.get("properties") or configuration
                    config_subnet = config_props.get("subnet") or {}
                    if config_subnet.get("id"):
                        associated.add(subnet_vnet(config_subnet["id"]))
                for vnet_id in associated:
                    attach(vnet_id, category, resource.get("id"))
    return nodes, edges


def network_box(image, draw, bounds, node):
    draw.rounded_rectangle(bounds, radius=16, fill="white", outline=BLUE, width=3)
    icon = azure_icon("virtual-networks")
    image.paste(icon, (bounds[0] + 18, bounds[1] + 20), icon)
    text_x = bounds[0] + 130
    text_y = bounds[1] + 18
    draw.text((text_x, text_y), "Virtual Network", font=SMALL_FONT, fill=INK)
    text_y += 28
    for line in wrapped_lines(draw, node["name"], bounds[2] - text_x - 15):
        draw.text((text_x, text_y), line, font=FONT, fill=INK)
        text_y += 30
    draw.text((text_x, text_y), node["subscription"], font=SMALL_FONT, fill=INK)
    if node["external"]:
        draw.text((bounds[0] + 20, bounds[1] + 160), "Remote VNet not inventoried", font=SMALL_FONT, fill=INK)
        return
    service_icons = {
        "Private endpoints": "private-link",
        "Firewalls": "firewall",
        "Bastion hosts": "bastion",
    }
    column_width = (bounds[2] - bounds[0] - 40) // 2
    for index, (category, items) in enumerate(node["services"].items()):
        x = bounds[0] + 20 + (index % 2) * column_width
        y = bounds[1] + 150 + (index // 2) * 40
        if category in service_icons:
            badge = azure_icon(service_icons[category]).copy()
            badge.thumbnail((28, 28), Image.Resampling.LANCZOS)
            image.paste(badge, (x, y), badge)
            x += 34
        draw.text((x, y + 3), f"{category}: {len(items)}", font=SMALL_FONT, fill=INK)


def render_network_topology(subscriptions: list[dict], output: Path) -> list[Path]:
    nodes, edges = network_topology(subscriptions)
    if not nodes:
        return []
    remaining = set(edges)
    views = []
    linked = {identifier for pair in edges for identifier in pair}
    while remaining:
        degree = Counter(identifier for pair in remaining for identifier in pair)
        root = sorted(degree, key=lambda identifier: (-degree[identifier], identifier))[0]
        neighbours = sorted(next(identifier for identifier in pair if identifier != root) for pair in remaining if root in pair)
        for offset in range(0, len(neighbours), 3):
            views.append((root, neighbours[offset:offset + 3]))
        remaining = {pair for pair in remaining if root not in pair}
    unlinked = sorted(set(nodes) - linked)
    for offset in range(0, len(unlinked), 3):
        views.append((None, unlinked[offset:offset + 3]))

    paths = []
    for root, neighbours in views:
        height = max(800, 300 + len(neighbours) * 350)
        image, draw = canvas(
            f"Actual Azure VNet Topology - {len(paths) + 1}/{len(views)}",
            "Collected peerings and subnet attachments | No IP addresses | Hub/spoke roles are not inferred",
            height,
        )
        centre = (140 + height - 140) // 2
        if root:
            network_box(image, draw, (50, centre - 200, 620, centre + 200), nodes[root])
        for index, neighbour in enumerate(neighbours):
            top = 140 + index * 350
            bounds = (970, top, 1550, top + 330) if root else (250, top, 1150, top + 330)
            network_box(image, draw, bounds, nodes[neighbour])
            if root:
                edge = edges[tuple(sorted((root, neighbour)))]
                target_y = top + 165
                draw.line(((630, centre), (760, centre), (760, target_y), (960, target_y)), fill=BLUE, width=4)
                text = "\n".join(sorted(edge["states"])) + f"\n{len(edge['directions'])} direction(s)"
                draw.multiline_text((775, target_y - 80), text, font=SMALL_FONT, fill=INK)
        if not root:
            draw.text((50, height - 100), "These VNets have no peering records in the collected inventory; no connections are invented.", font=SMALL_FONT, fill=INK)
        draw.text((50, height - 60), "Lines show peering records, not effective routing. S1, S2, ... follow the report's subscription table order.", font=SMALL_FONT, fill=INK)
        path = output.with_suffix(f".network-topology-{len(paths) + 1}.png")
        image.save(path)
        paths.append(path)
    return paths


def render_standard_network(output: Path) -> Path:
    image, draw = canvas(
        "Illustrative Azure Hub-and-Spoke Network",
        "Proposed reference pattern | Not evidence of deployment | No IP addresses",
        1100,
    )
    draw.rounded_rectangle((50, 300, 740, 690), radius=20, outline=BLUE, width=3)
    draw.text((75, 315), "HUB VNET - Shared connectivity", font=FONT, fill=INK)
    box(draw, (90, 390, 390, 510), "Azure Firewall\nControlled egress")
    box(draw, (430, 390, 700, 510), "Azure Bastion\nAdmin access")
    box(draw, (90, 545, 390, 665), "VPN / ExpressRoute\nIf required")
    box(draw, (430, 545, 700, 665), "Private DNS\nShared resolution")
    box(draw, (70, 140, 390, 245), "External networks\nInternet / Hybrid")
    arrow(draw, (230, 245), (230, 300))
    draw.text((270, 260), "Controlled connectivity", font=SMALL_FONT, fill=INK)

    for top, title in ((300, "PRODUCTION SPOKE"), (610, "NON-PRODUCTION SPOKE")):
        draw.rounded_rectangle((950, top, 1550, top + 270), radius=20, outline=BLUE, width=3)
        draw.text((975, top + 15), title, font=FONT, fill=INK)
        box(draw, (975, top + 65, 1230, top + 165), "Workload subnet\nNSG baseline")
        box(draw, (1260, top + 65, 1525, top + 165), "Private endpoints\nData services")
        arrow(draw, (1235, top + 115), (1255, top + 115))
        draw.text((975, top + 200), "Isolated lifecycle and access boundaries", font=SMALL_FONT, fill=INK)
    arrow(draw, (750, 435), (940, 435))
    draw.text((845, 380), "VNet peering", font=SMALL_FONT, fill=INK, anchor="mt")
    draw.line(((750, 465), (845, 465), (845, 745)), fill=BLUE, width=4)
    arrow(draw, (845, 745), (940, 745))
    box(draw, (70, 785, 740, 915), "Azure Monitor / Log Analytics\nDiagnostics, alerts and operational visibility")
    draw.text((50, 970), "Peering is not transitive. Cross-spoke routing, DNS links and firewall policies require explicit design.", font=SMALL_FONT, fill=INK)
    draw.text((50, 1010), "Illustrative only: validate topology, ingress, routing, workload needs and cost before implementation.", font=SMALL_FONT, fill=INK)
    path = output.with_suffix(".standard-network.png")
    image.save(path)
    return path
