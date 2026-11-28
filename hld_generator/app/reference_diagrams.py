"""Azure-icon reference designs, distinct from collected infrastructure evidence."""

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFont
import resvg_py

from app.diagrams import BLUE, FONT, INK, SMALL_FONT, arrow, box, canvas


ICON_ROOT = Path(__file__).resolve().parents[1] / "assets" / "azure_icons"
NODE_FONT = ImageFont.load_default(size=28)


@dataclass(frozen=True)
class Node:
    title: str
    icon: str
    column: int
    row: int


@dataclass(frozen=True)
class ReferenceDiagram:
    title: str
    nodes: tuple[Node, ...]
    links: tuple[tuple[int, int, str], ...]
    note: str


DIAGRAMS = {
    "subscriptions": ReferenceDiagram(
        "Subscription and Landing-Zone Design",
        (
            Node("Tenant root\nManagement Group", "management-groups", 1, 0),
            Node("Platform\nManagement Group", "management-groups", 0, 1),
            Node("Workloads\nManagement Group", "management-groups", 2, 1),
            Node("Connectivity\nSubscription", "subscriptions", 0, 2),
            Node("Management\nSubscription", "subscriptions", 1, 2),
            Node("Production / non-production\nSeparate subscriptions", "subscriptions", 2, 2),
        ),
        ((0, 1, "contains"), (0, 2, "contains"), (1, 3, "contains"), (1, 4, "contains"), (2, 5, "contains")),
        "Example landing-zone structure only. Confirm ownership, lifecycle, isolation and subscription vending requirements.",
    ),
    "governance": ReferenceDiagram(
        "Governance and Guardrails",
        (
            Node("Azure Policy\nInitiatives and assignments", "policy", 0, 0),
            Node("Microsoft Entra groups\nAzure RBAC assignments", "groups", 1, 0),
            Node("Cost Management\nBudgets and allocation", "cost-management", 2, 0),
            Node("Azure subscriptions\nGoverned scope", "subscriptions", 1, 1),
            Node("Resource-group scope\nWorkload resources", "resource-groups", 1, 2),
            Node("Azure Monitor\nResource diagnostics", "monitor", 2, 2),
        ),
        ((0, 3, "policy"), (1, 3, "RBAC"), (2, 3, "budgets"), (3, 4, "contains"), (4, 5, "telemetry")),
        "Policy, RBAC and budgets apply at their supported scopes. Diagnostics must be configured on supported resources.",
    ),
    "compute": ReferenceDiagram(
        "Compute and Hosting Platform Choices",
        (
            Node("Virtual Machines\nOS-level control", "virtual-machine", 0, 0),
            Node("Azure Kubernetes Service\nOrchestrated containers", "aks", 1, 0),
            Node("Azure App Service\nManaged web hosting", "app-service", 2, 0),
            Node("Azure Functions\nEvent-driven compute", "functions", 0, 1),
            Node("Managed identities\nWorkload authentication", "managed-identity", 1, 1),
            Node("Azure Key Vault\nSecrets and certificates", "key-vault", 2, 1),
        ),
        ((0, 4, "identity"), (1, 4, "identity"), (2, 4, "identity"), (3, 4, "identity"), (4, 5, "RBAC")),
        "Platform choices are alternatives, not a required stack. Select per workload and configure supported identity integration.",
    ),
    "applications-data": ReferenceDiagram(
        "Application and Data Reference Architecture",
        (
            Node("Azure Front Door\nGlobal ingress", "front-door", 0, 0),
            Node("Application Gateway\nRegional ingress / WAF", "application-gateway", 1, 0),
            Node("Azure App Service\nApplication hosting", "app-service", 2, 0),
            Node("Application Insights\nApplication telemetry", "app-insights", 0, 1),
            Node("Azure Key Vault\nSecrets via identity", "key-vault", 1, 1),
            Node("Private endpoints\nPer PaaS service", "private-link", 2, 1),
            Node("Azure Storage\nObject and file data", "storage", 1, 2),
            Node("Azure SQL Database\nRelational data", "sql-database", 2, 2),
        ),
        ((0, 1, "ingress"), (1, 2, "requests"), (2, 3, "telemetry"), (2, 4, "secrets"),
         (2, 5, "private"), (5, 6, "storage"), (5, 7, "SQL")),
        "Illustrative hosting option. Configure App Service VNet integration, private DNS, WAF and service-specific private endpoints.",
    ),
    "identity-security": ReferenceDiagram(
        "Identity and Security Controls",
        (
            Node("Microsoft Entra PIM\nPrivileged activation", "pim", 0, 0),
            Node("Microsoft Entra groups\nAzure RBAC assignments", "groups", 1, 0),
            Node("Managed identities\nWorkload authentication", "managed-identity", 2, 0),
            Node("Azure subscriptions\nScoped administration", "subscriptions", 0, 1),
            Node("Azure App Service\nExample workload", "app-service", 1, 1),
            Node("Azure Key Vault\nSecrets and keys", "key-vault", 2, 1),
            Node("Defender for Cloud\nPosture and protection", "defender", 0, 2),
            Node("Azure SQL Database\nData-plane authorization", "sql-database", 1, 2),
            Node("Azure Storage\nData-plane authorization", "storage", 2, 2),
        ),
        ((0, 1, "privilege"), (1, 3, "scope"), (4, 2, "identity"), (2, 5, "RBAC"),
         (4, 5, "secrets"), (4, 7, "data"), (4, 8, "data"), (6, 4, "posture")),
        "Separate management-plane RBAC from data-plane permissions. Validate PIM licensing, Defender plans and private access.",
    ),
    "backup-dr": ReferenceDiagram(
        "Backup, Resilience and Disaster Recovery",
        (
            Node("Primary-region VM\nProtected workload", "virtual-machine", 0, 0),
            Node("Recovery Services Vault\nAzure Backup / Site Recovery", "recovery-vault", 1, 0),
            Node("Recovery-region VM\nRestore / failover target", "virtual-machine", 2, 0),
            Node("Azure Storage\nSupported protected data", "storage", 0, 1),
            Node("Backup Vault\nData Protection policies", "backup-vault", 1, 1),
            Node("Azure Storage\nValidated restore target", "storage", 2, 1),
        ),
        ((0, 1, "protect"), (1, 2, "recover"), (3, 4, "backup"), (4, 5, "restore")),
        "Backup and ASR are separate configurations. Confirm supported workloads, regions, RPO/RTO and tested restore/failover plans.",
    ),
    "monitoring-operations": ReferenceDiagram(
        "Monitoring, Observability and Operations",
        (
            Node("Azure App Service\nInstrumented workload", "app-service", 0, 0),
            Node("Application Insights\nRequests / traces / failures", "app-insights", 1, 0),
            Node("Log Analytics Workspace\nWorkspace-based telemetry", "log-analytics", 2, 0),
            Node("Azure Automation\nResponse runbooks", "automation", 0, 1),
            Node("Azure Monitor alerts\nAction-group routing", "alerts", 1, 1),
            Node("Azure Monitor\nMetrics and log queries", "monitor", 2, 1),
            Node("Azure Workbooks\nOperational dashboards", "workbooks", 2, 2),
        ),
        ((0, 1, "telemetry"), (1, 2, "ingest"), (2, 5, "query"), (5, 4, "evaluate"),
         (4, 3, "respond"), (5, 6, "visualize")),
        "Define sampling, retention, SLOs and actionable alert ownership. Runbooks require configured action groups and permissions.",
    ),
}


@lru_cache(maxsize=32)
def azure_icon(name: str) -> Image.Image:
    path = ICON_ROOT / f"{name}.svg"
    if not path.is_file():
        raise FileNotFoundError(f"Official Azure icon is missing: {path}")
    data = resvg_py.svg_to_bytes(svg_path=str(path), width=128)
    icon = Image.open(BytesIO(data)).convert("RGBA")
    icon.thumbnail((96, 96), Image.Resampling.LANCZOS)
    return icon


def icon_box(image, draw, bounds, title: str, icon_name: str):
    draw.rounded_rectangle(bounds, radius=16, fill="white", outline=BLUE, width=3)
    icon = azure_icon(icon_name)
    centre = (bounds[0] + bounds[2]) // 2
    image.paste(icon, (centre - icon.width // 2, bounds[1] + 18), icon)
    for index, line in enumerate(title.split("\n")):
        draw.text((centre, bounds[1] + 125 + index * 34), line, font=NODE_FONT, fill=INK, anchor="mt")


def connection(draw, source, target, title):
    sx = (source[0] + source[2]) // 2
    tx = (target[0] + target[2]) // 2
    sy = (source[1] + source[3]) // 2
    ty = (target[1] + target[3]) // 2
    if sy == ty:
        start = (source[2] + 5, sy) if sx < tx else (source[0] - 5, sy)
        end = (target[0] - 5, ty) if sx < tx else (target[2] + 5, ty)
        arrow(draw, start, end)
        label_position = ((start[0] + end[0]) // 2, sy - 35)
    else:
        start = (sx, source[3] + 5) if sy < ty else (sx, source[1] - 5)
        end = (tx, target[1] - 5) if sy < ty else (tx, target[3] + 5)
        middle_y = (start[1] + end[1]) // 2
        draw.line((start, (sx, middle_y), (tx, middle_y)), fill=BLUE, width=4)
        arrow(draw, (tx, middle_y), end)
        label_position = ((sx + tx) // 2 + (65 if sx == tx else 0), middle_y - 30)
    draw.text(label_position, title, font=SMALL_FONT, fill=INK, anchor="mt")


def render_network_reference(output: Path) -> Path:
    image, draw = canvas(
        "Proposed Azure Hub-and-Spoke Network",
        "Reference architecture | Not deployed-state evidence | No IP addresses",
        1450,
    )
    draw.rounded_rectangle((40, 380, 780, 1080), radius=20, outline=BLUE, width=3)
    draw.text((65, 420), "HUB VNET - Shared connectivity", font=FONT, fill=INK)
    for bounds, title, icon in (
        ((70, 500, 390, 740), "Azure Firewall\nControlled egress", "firewall"),
        ((430, 500, 750, 740), "Azure Bastion\nPrivate admin access", "bastion"),
        ((70, 780, 390, 1020), "VPN Gateway\nHybrid if required", "vpn-gateway"),
        ((430, 780, 750, 1020), "Azure DNS zones\nPrivate resolution", "dns"),
        ((50, 1130, 780, 1390), "Azure Monitor\nDiagnostics and alerts", "monitor"),
    ):
        icon_box(image, draw, bounds, title, icon)
    box(draw, (50, 140, 390, 310), "External networks\nInternet / hybrid")
    arrow(draw, (230, 310), (230, 375))
    for top, title in ((140, "PRODUCTION SPOKE VNET"), (800, "NON-PRODUCTION SPOKE VNET")):
        draw.rounded_rectangle((990, top, 1550, top + 430), radius=20, outline=BLUE, width=3)
        draw.text((1015, top + 30), title, font=FONT, fill=INK)
        icon_box(image, draw, (1010, top + 110, 1250, top + 380), "Workload VNet\nSegmented tiers", "virtual-networks")
        icon_box(image, draw, (1275, top + 110, 1530, top + 380), "Private endpoints\nPaaS access", "private-link")
        centre = top + 215
        draw.line(((790, 730), (870, 730), (870, centre)), fill=BLUE, width=4)
        arrow(draw, (870, centre), (980, centre))
        draw.text((815, centre - 55), "Peering", font=SMALL_FONT, fill=INK)
    draw.text((50, 1410), "Peering is not transitive. Explicit routing, DNS links and security policies are required.", font=SMALL_FONT, fill=INK)
    path = output.with_suffix(".standard-network.png")
    image.save(path)
    return path


def render_reference_diagram(section: str, output: Path) -> tuple[Path, str]:
    if section == "network":
        return render_network_reference(output), "Proposed hub-and-spoke network reference architecture"
    diagram = DIAGRAMS[section]
    rows = max(node.row for node in diagram.nodes) + 1
    height = 220 + rows * 300
    image, draw = canvas(
        diagram.title,
        "Proposed reference architecture | Not deployed-state evidence | No IP addresses",
        height,
    )
    bounds = [
        (50 + node.column * 535, 140 + node.row * 300,
         480 + node.column * 535, 365 + node.row * 300)
        for node in diagram.nodes
    ]
    for source, target, title in diagram.links:
        connection(draw, bounds[source], bounds[target], title)
    for node, rectangle in zip(diagram.nodes, bounds):
        icon_box(image, draw, rectangle, node.title, node.icon)
    draw.text((50, height - 50), diagram.note, font=SMALL_FONT, fill=INK)
    path = output.with_suffix(f".reference-{section}.png")
    image.save(path)
    return path, diagram.title
