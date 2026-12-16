"""Collect and present Azure Update Manager inventory evidence."""

from datetime import datetime, timezone
from pathlib import Path

from app.diagrams import box, canvas


QUERIES = {
    "assessments": """
        PatchAssessmentResources
        | where type in~ ('microsoft.compute/virtualmachines/patchassessmentresults',
                          'microsoft.hybridcompute/machines/patchassessmentresults')
        | project id, type, name, resourceGroup, location, properties
    """,
    "installations": """
        PatchInstallationResources
        | where type in~ ('microsoft.compute/virtualmachines/patchinstallationresults',
                          'microsoft.hybridcompute/machines/patchinstallationresults')
        | project id, type, name, resourceGroup, location, properties
    """,
    "schedules": """
        Resources
        | where type =~ 'microsoft.maintenance/maintenanceconfigurations'
        | where properties.maintenanceScope =~ 'InGuestPatch'
        | project id, type, name, resourceGroup, location, properties
    """,
    "assignments": """
        MaintenanceResources
        | where type =~ 'microsoft.maintenance/configurationassignments'
        | project id, type, name, resourceGroup, location, properties
    """,
}


def collect_update_manager(query):
    """Run each query independently so unavailable data is not reported as empty."""
    result = {}
    for key, statement in QUERIES.items():
        records = query(statement)
        result[key] = {
            "status": "Unavailable" if records is None else "Collected",
            "records": records if records is not None else [],
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }
    return result


def _machine_id(record, marker):
    identifier = record.get("id", "")
    if not isinstance(identifier, str):
        return ""
    index = identifier.lower().find("/" + marker.lower() + "/")
    return identifier[:index] if index >= 0 else ""


def _latest(records, marker):
    latest = {}
    for record in records:
        machine = _machine_id(record, marker)
        if not machine:
            raise ValueError(f"Update Manager returned a record without a valid {marker} machine ID.")
        key = machine.casefold()
        properties = record.get("properties") or {}
        timestamp = str(properties.get("lastModifiedDateTime") or "")
        current = latest.get(key)
        if current is None or timestamp > current[0]:
            latest[key] = (timestamp, record)
    return [entry[1] for entry in latest.values()]


def _name(identifier):
    return identifier.rstrip("/").rsplit("/", 1)[-1] if identifier else "Not reported"


def _display(value):
    if value is None or value == "":
        return "Not reported"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def _scope(record):
    identifier = str(record.get("id") or "").lower()
    if "/microsoft.compute/virtualmachines/" in identifier:
        return "Azure VM"
    if "/microsoft.hybridcompute/machines/" in identifier:
        return "Azure Arc"
    return "Not verified"


def _filter_description(value):
    if not isinstance(value, dict) or not value:
        return "Not reported"
    parts = []
    for key, label in (
        ("locations", "Locations"), ("osTypes", "OS types"),
        ("resourceGroups", "Resource groups"), ("resourceTypes", "Resource types"),
    ):
        items = value.get(key)
        if isinstance(items, list) and items:
            parts.append(f"{label}: " + ", ".join(str(item) for item in items))
    tags = value.get("tagSettings") or {}
    if isinstance(tags, dict) and isinstance(tags.get("tags"), dict):
        labels = [
            f"{key}={', '.join(str(item) for item in values)}"
            for key, values in tags["tags"].items() if isinstance(values, list)
        ]
        if labels:
            parts.append(f"Tags ({_display(tags.get('filterOperator'))}): " + "; ".join(labels))
    return " | ".join(parts) or "Not reported"


def build_update_manager_report(subscriptions):
    result = {
        "coverage": [],
        "assessments": [],
        "installations": [],
        "schedules": [],
        "assignments": [],
    }
    schedules = {}
    for subscription in subscriptions:
        evidence = (subscription.get("inventory") or {}).get("update_manager") or {}
        for record in (evidence.get("schedules") or {}).get("records", []):
            identifier = record.get("id")
            if isinstance(identifier, str) and identifier:
                schedules[identifier.casefold()] = record

    for subscription in subscriptions:
        subscription_name = subscription.get("display_name") or subscription.get("subscription_id") or "Not reported"
        evidence = (subscription.get("inventory") or {}).get("update_manager") or {}
        categories = {}
        for key in QUERIES:
            section = evidence.get(key) or {}
            collected = section.get("status") == "Collected" and isinstance(section.get("records"), list)
            categories[key] = section.get("records", []) if collected else []
            result["coverage"].append([
                subscription_name, key.title(), "Collected" if collected else "Unavailable",
                _display(section.get("collected_at")),
            ])

        for record in _latest(categories["assessments"], "patchAssessmentResults"):
            properties = record.get("properties") or {}
            counts = properties.get("availablePatchCountByClassification") or {}
            result["assessments"].append([
                subscription_name, _name(_machine_id(record, "patchAssessmentResults")),
                _scope(record), _display(properties.get("lastModifiedDateTime")),
                _display(counts.get("critical")), _display(counts.get("security")),
                _display(properties.get("rebootPending")),
            ])
        for record in _latest(categories["installations"], "patchInstallationResults"):
            properties = record.get("properties") or {}
            result["installations"].append([
                subscription_name, _name(_machine_id(record, "patchInstallationResults")),
                _scope(record), _display(properties.get("lastModifiedDateTime")),
                _display(properties.get("status")), _display(properties.get("installedPatchCount")),
                _display(properties.get("failedPatchCount")), _display(properties.get("pendingPatchCount")),
                _display(properties.get("rebootStatus")),
            ])
        for record in categories["schedules"]:
            properties = record.get("properties") or {}
            window = properties.get("maintenanceWindow") or {}
            result["schedules"].append([
                subscription_name, _display(record.get("name")),
                _display(window.get("startDateTime")), _display(window.get("timeZone")),
                _display(window.get("recurEvery")), _display(window.get("duration")),
            ])
        for record in categories["assignments"]:
            properties = record.get("properties") or {}
            config_id = properties.get("maintenanceConfigurationId")
            config = schedules.get(config_id.casefold()) if isinstance(config_id, str) else None
            resource_id = properties.get("resourceId")
            filter_details = properties.get("filter")
            if isinstance(filter_details, dict) and filter_details:
                target = _display(record.get("name"))
                kind = "Dynamic scope (membership not evaluated)"
            elif isinstance(resource_id, str) and resource_id:
                target = _name(resource_id)
                kind = _scope({"id": resource_id})
            else:
                target = _display(record.get("name"))
                kind = "Target not verified"
            result["assignments"].append([
                subscription_name, _name(config_id) if isinstance(config_id, str) else "Not reported",
                target, kind, "InGuestPatch" if config else "Scope not verified",
                _filter_description(filter_details),
            ])
    return result


def render_update_manager(report, output):
    """Render a count summary without resource IDs or customer-specific names."""
    coverage = report["coverage"]
    if not any(row[2] == "Collected" for row in coverage):
        return None
    image, draw = canvas(
        "Azure Update Manager - Collected Evidence",
        "Azure VMs and Arc-enabled servers | Counts are not compliance status",
        500,
    )
    for index, (key, label) in enumerate((
        ("assessments", "Latest assessment records"),
        ("installations", "Latest installation records"),
        ("schedules", "In-guest schedules"),
        ("assignments", "Assignment records"),
    )):
        statuses = [row[2] for row in coverage if row[1] == key.title()]
        collected = statuses.count("Collected")
        status = f"{collected}/{len(statuses)} subscriptions collected"
        value = str(len(report[key])) if collected else "Unavailable"
        left = 40 + (index % 2) * 780
        top = 140 + (index // 2) * 165
        box(draw, (left, top, left + 740, top + 135), f"{label}\n{value} | {status}")
    path = Path(output).with_suffix(".update-manager.png")
    image.save(path)
    return path
