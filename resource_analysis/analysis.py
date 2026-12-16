"""Create a conservative Azure assessment from exports and optional read-only evidence."""

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path
from uuid import UUID

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parent
ALIASES = {
    "subscriptionid": "subscription_id",
    "resourcegroup": "resource_group",
    "resourcegroupname": "resource_group",
    "resourcename": "resource_name",
    "name": "resource_name",
    "resourcetype": "resource_type",
    "type": "resource_type",
    "resourceid": "resource_id",
    "id": "resource_id",
    "owner": "owner",
    "tags": "tags",
    "migrationstatus": "migration_status",
    "dependencynotes": "dependency_notes",
    "reviewnotes": "review_notes",
    "whatitdoes": "what_it_does",
    "usageevidence": "usage_evidence",
    "lastactivity": "last_activity",
    "backupevidence": "backup_evidence",
    "confirmedowner": "confirmed_owner",
    "ownerconfirmation": "owner_confirmation",
    "businesspurpose": "business_purpose",
    "migrationapproval": "migration_approval",
    "rollbackstatus": "rollback_status",
    "retentionapproval": "retention_approval",
    "dependencyapproval": "dependency_approval",
    "changeapproval": "change_approval",
    "recoveryrequirements": "recovery_requirements",
    "restoretestevidence": "restore_test_evidence",
    "businesscyclereview": "business_cycle_review",
    "externaldependencyreview": "external_dependency_review",
}
OWNER_TAGS = {
    "owner", "resourceowner", "applicationowner", "appowner",
    "businessowner", "technicalowner", "serviceowner",
}
MIGRATION_PENDING = {
    "not started", "pending", "planned", "in progress", "in-progress",
    "not migrated", "blocked",
}
RESOURCE_HEADERS = [
    "Subscription ID", "Resource group", "Resource name", "Resource type",
    "Resource ID", "Owner candidates", "Owner evidence", "Migration status",
    "Dependency notes", "Review notes", "Suggested disposition",
    "Assessment comment", "Confirmed owner (reviewer)",
    "Final decision (reviewer)", "Approval / evidence (reviewer)",
    "What it does", "Usage evidence", "Last activity",
    "Backup evidence",
]
SUMMARY_HEADERS = ["RG", "What it does", "Usage evidence", "Last activity", "Subscription ID"]
METRICS_HEADERS = [
    "Subscription ID", "Resource group", "Resources in export",
    "Owner not identified", "Wait for migration or dependency review",
    "Needs investigation", "Inventory coverage note",
]
DEPENDENCY_HEADERS = [
    "Subscription ID", "Source resource ID", "Source type", "Source name",
    "Relationship", "Property path", "Target resource ID", "Target type",
    "Target name", "Target scope",
]
DEPENDENCY_COVERAGE_HEADERS = [
    "Subscription ID", "Source", "State", "Resources scanned",
    "Relationships found", "Coverage note",
]
REVIEW_HEADERS = [
    "Infrastructure area", "Finding", "Assessment", "Subscription ID",
    "Resource group", "Resource type", "Resource ID", "Evidence and coverage",
    "Required validation", "Final decision (reviewer)", "Approval / evidence (reviewer)",
]


def canonical_header(value):
    normalized = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
    return ALIASES.get(normalized, normalized)


def read_table(path, required):
    if not path.is_file():
        raise ValueError(f"Input file not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
    elif suffix == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=False)
        try:
            rows = []
            for row in book.active.iter_rows():
                if any(cell.data_type == "f" for cell in row):
                    raise ValueError(f"{path}: formulas are not supported; export values instead")
                rows.append([cell.value for cell in row])
        finally:
            book.close()
    else:
        raise ValueError(f"{path}: use a CSV or XLSX file")
    if not rows:
        raise ValueError(f"{path}: file is empty")
    headers = [canonical_header(value) for value in rows[0]]
    present = [header for header in headers if header]
    if len(set(present)) != len(present):
        raise ValueError(f"{path}: duplicate or equivalent column headers")
    missing = required - set(headers)
    if missing:
        raise ValueError(f"{path}: missing required columns: {', '.join(sorted(missing))}")
    records = []
    for row_number, values in enumerate(rows[1:], 2):
        if not any(value is not None and str(value).strip() for value in values):
            continue
        if len(values) > len(headers) and any(value is not None and str(value).strip() for value in values[len(headers):]):
            raise ValueError(f"{path}: row {row_number} has values beyond the header")
        if any(not header and index < len(values) and values[index] is not None and str(values[index]).strip()
               for index, header in enumerate(headers)):
            raise ValueError(f"{path}: row {row_number} has a value under a blank header")
        record = {
            header: str(values[index]).strip() if index < len(values) and values[index] is not None else ""
            for index, header in enumerate(headers) if header
        }
        records.append((row_number, record))
    return records


def scope_key(record, location):
    try:
        subscription = str(UUID(record.get("subscription_id", "")))
    except ValueError as error:
        raise ValueError(f"{location}: subscription_id must be a UUID") from error
    group = record.get("resource_group", "").strip()
    if not group or group.upper().startswith("REPLACE_WITH_"):
        raise ValueError(f"{location}: resource_group is missing or still a placeholder")
    return subscription, group.casefold()


def parse_tags(value, location):
    if not value:
        return {}
    try:
        tags = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError(f"{location}: tags must be a JSON object") from error
    if not isinstance(tags, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in tags.items()):
        raise ValueError(f"{location}: tags must be a JSON object with string keys and values")
    return tags


def assess(record, location):
    candidates = []
    sources = []
    if record.get("owner"):
        candidates.append(record["owner"])
        sources.append("Owner column")
    if record.get("confirmed_owner"):
        candidates.append(record["confirmed_owner"])
        sources.append("Reviewer-supplied confirmed owner; not independently verified")
    for key, value in parse_tags(record.get("tags", ""), location).items():
        if re.sub(r"[^a-z0-9]", "", key.lower()) in OWNER_TAGS and value.strip():
            candidates.append(value.strip())
            sources.append(f"Tag: {key}")
    candidates = list(dict.fromkeys(candidates))
    sources = list(dict.fromkeys(sources))

    kind = record["resource_type"].casefold()
    reasons = []
    if kind.startswith("microsoft.network/"):
        reasons.append("Network resource: verify shared connectivity, routing and cutover.")
    if kind.startswith(("microsoft.insights/", "microsoft.alertsmanagement/")):
        reasons.append("Monitoring resource: verify alerting and operational dependencies.")
    if kind.startswith(("microsoft.recoveryservices/", "microsoft.dataprotection/")):
        reasons.append("Backup or recovery resource: verify protected workloads and retention.")
    if record.get("migration_status", "").casefold() in MIGRATION_PENDING:
        reasons.append("Migration is marked incomplete; verify completion before removal.")
    if record.get("recent_user_activity") == "yes":
        reasons.append("Recent user-attributed management events: confirm purpose with the actor; actor is not automatically the owner.")
    if record.get("backup_records_present") == "yes":
        reasons.append("Backup records found: review protection, recovery and retention requirements before removal.")
    if record.get("recovery_review_required") == "yes":
        reasons.append("Native recovery/retention configuration returned: validate protection and retention obligations.")
    if record.get("usage_metric_nonzero") == "yes":
        reasons.append("Nonzero platform metric buckets returned: validate whether business, background, or health-check activity.")
    if record.get("configured_references_present") == "yes":
        reasons.append("Configured resource references require dependency validation; they are not proof of traffic.")
    if record.get("replication_records_present") == "yes":
        reasons.append("ASR replication record found: verify recovery workload and failover/retention requirements.")

    if reasons:
        disposition = "Wait for migration or dependency review"
    else:
        disposition = "Needs investigation"
        reasons.append("Verify workload use, migration, dependencies, retention and approvals.")
    if not candidates:
        reasons.append("Owner not identified in provided owner field or recognized tags.")
    elif len(candidates) > 1:
        reasons.append("Multiple owner candidates found; confirm shared ownership or resolve conflicts.")
    else:
        reasons.append("Owner candidate requires confirmation.")
    reasons.append("No resource is automatically approved for decommissioning.")
    return candidates, sources, disposition, " ".join(reasons)


def excel_value(value):
    text = str(value) if value is not None else ""
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def append_safe(sheet, values):
    safe_values = [excel_value(value) if isinstance(value, str) else value for value in values]
    if any(isinstance(value, str) and len(value) > 32767 for value in safe_values):
        raise ValueError(f"{sheet.title}: cell text exceeds Excel's 32,767-character limit")
    sheet.append(safe_values)


def format_sheet(sheet, widths):
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width


def summarize_resources(entries, field):
    if not entries:
        return "Not available: no matching resources in the export."
    lines = []
    missing = 0
    for resource, *_ in entries:
        value = resource.get(field, "")
        if value:
            lines.append(f"{resource['resource_name']}: {value}")
        elif field == "what_it_does":
            lines.append(f"{resource['resource_name']}: {resource['resource_type']} (purpose not supplied)")
        else:
            missing += 1
    if missing:
        lines.append(f"Not supplied for {missing} of {len(entries)} resource(s).")
    summary = "\n".join(lines)
    if len(summary) > 32767:
        return "Summary exceeds Excel's 32,767-character cell limit; see 'Resource assessment' for per-resource details."
    return summary


def dependency_index(dependencies):
    index = {}
    if not dependencies:
        return index
    for edge in dependencies["edges"]:
        source, target = edge[1].casefold(), edge[6].casefold()
        index.setdefault(source, []).append(("Outbound", edge))
        index.setdefault(target, []).append(("Inbound", edge))
        # Network subnet IDs are frequently embedded in a VNet instead of being
        # returned as independent Resource Graph records.
        marker = "/subnets/"
        if marker in target:
            vnet_id = target.split(marker, 1)[0]
            if vnet_id != source:
                index.setdefault(vnet_id, []).append(("Subnet reference", edge))
    return index


def assessment_review(resource, references, dependency_state, evidence, usage):
    findings = []
    coverage = []
    identifier = resource.get("resource_id", "").casefold()

    def evidence_preview(label, value):
        text = str(value)
        if len(text) > 2000:
            text = text[:2000] + "... [see Resource assessment for full evidence]"
        findings.append(f"{label}: {text}")

    if references:
        labels = []
        for direction, edge in references[:5]:
            other = edge[8] or edge[6] if direction == "Outbound" else edge[3] or edge[1]
            labels.append(f"{direction}: {edge[4]} - {other}")
        extra = len(references) - len(labels)
        findings.append(
            f"{len(references)} configured reference(s): " + "; ".join(labels)
            + (f"; and {extra} more" if extra else "")
            + ". See Dependencies for full paths; these do not establish traffic."
        )
    elif dependency_state == "Available" and identifier:
        findings.append("No configured references found for this resource in the queried scope.")
    else:
        findings.append("Configured dependencies not established; query coverage or resource ID is missing.")
    coverage.append(
        f"Resource Graph: {dependency_state}. Other subscriptions, external consumers and unindexed relationships may be missing."
    )
    if resource.get("dependency_notes"):
        evidence_preview("Dependency notes", resource["dependency_notes"])
    if resource.get("usage_evidence"):
        evidence_preview("Usage evidence", resource["usage_evidence"])
    if resource.get("last_activity"):
        evidence_preview("Last activity evidence", resource["last_activity"])
    if resource.get("backup_evidence"):
        evidence_preview("Backup / recovery evidence", resource["backup_evidence"])
    if resource.get("migration_status"):
        findings.append(f"Supplied migration status: {resource['migration_status']}.")
    if evidence:
        coverage.append("Activity and backup evidence collected where supported; see Evidence coverage.")
    else:
        coverage.append("Activity and backup evidence not collected.")
    if usage:
        states = Counter(
            row[2] for row in usage.get("usage_coverage", [])
            if str(row[0]).casefold() == identifier and identifier
        )
        coverage.append(
            "Usage checks: " + (
                ", ".join(f"{state}: {count}" for state, count in sorted(states.items()))
                if states else "no resource-specific coverage returned"
            )
        )
        coverage.append(
            f"Requested usage window: {usage.get('usage_window_start_utc', 'not recorded')} to "
            f"{usage.get('usage_window_end_utc', 'not recorded')}; see Usage metrics and Usage coverage."
        )
    else:
        coverage.append("Platform usage metrics not collected.")

    hold = bool(references) or any(
        resource.get(key) == "yes" for key in (
            "recent_user_activity", "backup_records_present", "recovery_review_required",
            "usage_metric_nonzero", "configured_references_present", "replication_records_present",
        )
    ) or resource.get("migration_status", "").casefold() in MIGRATION_PENDING
    assessment = "Hold - dependency or activity review" if hold else "Insufficient evidence - investigate"
    validation = (
        "Confirm owner and business purpose; inspect inbound/outbound and cross-scope dependencies, "
        "runtime usage and seasonal/standby use; verify migration, backup, retention, recovery, "
        "rollback and change approvals before any decommission decision."
    )
    if resource["resource_type"].casefold().startswith("microsoft.network/"):
        validation += " Validate subnet associations, routing, peerings, private endpoints, effective paths and traffic with network owners."
    return "\n".join(findings), assessment, "\n".join(coverage), validation


def create_report(
    groups_path, resources_path, output, collect_live=False, days=90,
    collect_dependencies_live=False, collect_usage_live=False, log_workspaces=(),
):
    if not 1 <= days <= 90:
        raise ValueError("Lookback must be between 1 and 90 days.")
    if log_workspaces and not collect_usage_live:
        raise ValueError("Log workspaces require usage collection.")
    # Validate user-supplied workspace identities before any Azure queries.
    log_workspaces = [str(UUID(workspace)) for workspace in log_workspaces]
    groups = read_table(groups_path, {"subscription_id", "resource_group"})
    resources = read_table(resources_path, {"subscription_id", "resource_group", "resource_name", "resource_type"})
    if not groups:
        raise ValueError("RG list contains no resource groups")
    if not resources:
        raise ValueError("Resource inventory contains no resource rows")
    selected = {}
    for row_number, group in groups:
        key = scope_key(group, f"{groups_path} row {row_number}")
        if key in selected:
            raise ValueError(f"{groups_path} row {row_number}: duplicate subscription and resource group")
        selected[key] = group["resource_group"]

    if output.exists():
        raise ValueError(f"Output already exists: {output}")
    snapshot = output.with_suffix(".evidence.json")
    if (collect_live or collect_dependencies_live or collect_usage_live) and snapshot.exists():
        raise ValueError(f"Evidence output already exists: {snapshot}")
    results = {key: [] for key in selected}
    seen = set()
    validated = []
    for row_number, resource in resources:
        location = f"{resources_path} row {row_number}"
        key = scope_key(resource, location)
        if key not in selected:
            continue
        name, kind = resource.get("resource_name", ""), resource.get("resource_type", "")
        if not name or not kind:
            raise ValueError(f"{location}: resource_name and resource_type are required")
        resource_id = resource.get("resource_id", "")
        if collect_usage_live and not resource_id:
            raise ValueError(f"{location}: resource_id is required for usage/configuration collection")
        if collect_live and not resource_id:
            raise ValueError(f"{location}: resource_id is required for live evidence")
        if resource_id:
            match = re.match(r"^/subscriptions/([^/]+)/resourcegroups/([^/]+)/providers/.+", resource_id, re.I)
            if not match or scope_key(
                {"subscription_id": match.group(1), "resource_group": match.group(2)}, location
            ) != key:
                raise ValueError(f"{location}: resource_id does not match the declared subscription and resource group")
        identity = (key, resource_id.casefold()) if resource_id else (key, kind.casefold(), name.casefold())
        if identity in seen:
            raise ValueError(f"{location}: duplicate resource within selected resource group")
        seen.add(identity)
        validated.append((key, resource, location))
    evidence = None
    dependencies = None
    usage = None
    if collect_live:
        from evidence import collect_evidence
        print(f"Collecting read-only resource activity and backup evidence for {days} days...", flush=True)
        evidence = collect_evidence(
            [(key[0], name) for key, name in selected.items()],
            [resource for _, resource, _ in validated], days=days,
        )
    if collect_dependencies_live:
        from dependencies import collect_dependencies
        subscriptions = sorted({key[0] for key in selected})
        print("Collecting configured resource references from Azure Resource Graph...", flush=True)
        dependencies = collect_dependencies(subscriptions)
    if collect_usage_live:
        from usage import collect_usage
        print("Collecting platform metrics and safe service configuration (may take time for large inventories)...", flush=True)
        usage = collect_usage([resource for _, resource, _ in validated], days=days, workspaces=log_workspaces)
    if collect_live or collect_dependencies_live or collect_usage_live:
        output.parent.mkdir(parents=True, exist_ok=True)
        with snapshot.open("x", encoding="utf-8") as stream:
            snapshot_data = evidence.copy() if evidence else {}
            if dependencies:
                snapshot_data["dependencies"] = dependencies["edges"]
                snapshot_data["dependency_coverage"] = dependencies["coverage"]
            if usage:
                snapshot_data.update({key: value for key, value in usage.items() if key != "resource_updates"})
                snapshot_data["usage_resource_updates"] = usage["resource_updates"]
            json.dump(snapshot_data, stream, indent=2)
        print(f"Saved evidence snapshot: {snapshot}", flush=True)

    dependency_counts = {}
    review_references = dependency_index(dependencies)
    graph_coverage = {
        row[0].casefold(): (
            "Available but no resources returned" if row[2] == "Available" and row[3] == 0 else row[2]
        ) for row in dependencies["coverage"]
        if row[1] == "Azure Resource Graph"
    } if dependencies else {}
    if dependencies:
        for edge in dependencies["edges"]:
            source_id, target_id = edge[1].casefold(), edge[6].casefold()
            dependency_counts.setdefault(source_id, [0, 0])[0] += 1
            if edge[9] == "Returned by Azure Resource Graph":
                dependency_counts.setdefault(target_id, [0, 0])[1] += 1

    for key, resource, location in validated:
        if evidence:
            updates = evidence["resource_updates"].get(resource.get("resource_id", "").casefold(), {})
            for field, value in updates.items():
                if field == "data_protection_evidence":
                    field = "backup_evidence"
                previous = resource.get(field, "")
                resource[field] = f"Export: {previous}\nAzure: {value}" if previous and field in (
                    "usage_evidence", "last_activity", "backup_evidence"
                ) else value
        if usage:
            for field, value in usage["resource_updates"].get(resource["resource_id"].casefold(), {}).items():
                previous = resource.get(field, "")
                resource[field] = f"{previous}\nPlatform metrics: {value}" if previous and field in (
                    "usage_evidence", "last_activity", "backup_evidence"
                ) else value
        if dependencies and resource.get("resource_id"):
            outbound, inbound = dependency_counts.get(resource["resource_id"].casefold(), [0, 0])
            if outbound or inbound:
                resource["configured_references_present"] = "yes"
                note = (
                    f"Configured ARM references: {outbound} outbound, {inbound} inbound; "
                    "see Dependencies sheet."
                )
                previous = resource.get("dependency_notes", "")
                resource["dependency_notes"] = f"{previous}\n{note}" if previous else note
        if evidence:
            replication = [
                row for row in evidence.get("recovery_configuration", [])
                if row.get("kind") == "site_recovery_item"
                and str(row.get("source_id", "")).casefold() == resource.get("resource_id", "").casefold()
            ]
            if replication:
                resource["replication_records_present"] = "yes"
                resource["backup_evidence"] = (
                    resource.get("backup_evidence", "") + "\nASR replication records: "
                    + "; ".join(row.get("id", "") for row in replication)
                ).strip()
        candidates, sources, disposition, comment = assess(resource, location)
        results[key].append((resource, candidates, sources, disposition, comment))

    book = Workbook()
    summary = book.active
    summary.title = "RG summary"
    append_safe(summary, SUMMARY_HEADERS)
    if collect_usage_live:
        for header in ("Recommendation", "Remarks", "Dependent resources", "Backup / retention evidence"):
            summary.cell(1, summary.max_column + 1, header)
    detail = book.create_sheet("Resource assessment")
    append_safe(detail, RESOURCE_HEADERS)
    metrics = book.create_sheet("RG metrics")
    append_safe(metrics, METRICS_HEADERS)
    review = book.create_sheet("Decommission assessment")
    append_safe(review, REVIEW_HEADERS)
    instructions = book.create_sheet("Read me")
    for key, name in selected.items():
        entries = results[key]
        counts = Counter(entry[3] for entry in entries)
        missing_owner = sum(not entry[1] for entry in entries)
        for resource, candidates, sources, disposition, comment in entries:
            append_safe(detail, [
                key[0], name, resource["resource_name"], resource["resource_type"],
                resource.get("resource_id", ""), "; ".join(candidates), "; ".join(sources),
                resource.get("migration_status", ""), resource.get("dependency_notes", ""),
                resource.get("review_notes", ""), disposition, comment, resource.get("confirmed_owner", ""), "", "",
                resource.get("what_it_does", ""), resource.get("usage_evidence", ""),
                resource.get("last_activity", ""),
                resource.get("backup_evidence", ""),
            ])
            finding, assessment, coverage, validation = assessment_review(
                resource,
                review_references.get(resource.get("resource_id", "").casefold(), []),
                graph_coverage.get(key[0], "Not collected or unavailable"),
                evidence, usage,
            )
            append_safe(review, [
                resource["resource_name"], finding, assessment, key[0], name,
                resource["resource_type"], resource.get("resource_id", ""),
                coverage, validation, "", "",
            ])
        if not entries:
            append_safe(review, [
                name, "No matching resources in the supplied export; inventory completeness is not established.",
                "Insufficient evidence - investigate", key[0], name, "", "",
                "No resource-level evidence available.",
                "Verify resource group scope, permissions and inventory completeness.", "", "",
            ])
        note = (
            "No matching resources in the export; verify scope and export completeness."
            if not entries else
            (
                "Configured ARM references queried for this subscription; see Dependency coverage. "
                "Runtime and application-level dependencies are not proven."
                if dependencies else "Export completeness and dependencies not independently verified."
            )
        )
        append_safe(summary, [
            name, summarize_resources(entries, "what_it_does"),
            summarize_resources(entries, "usage_evidence"),
            summarize_resources(entries, "last_activity"), key[0],
            *([
                "Hold - validate purpose and migration" if any(
                    entry[3] == "Wait for migration or dependency review" for entry in entries
                ) else "Insufficient evidence - investigate",
                "Precautionary review only, not a live-usage verdict or deletion approval. Check usage coverage and Decision checklist.",
                summarize_resources(entries, "dependency_notes"),
                summarize_resources(entries, "backup_evidence"),
            ] if collect_usage_live else []),
        ])
        if collect_usage_live:
            color = "C6EFCE" if any(
                entry[3] == "Wait for migration or dependency review" for entry in entries
            ) else "D9D9D9"
            for cell in summary[summary.max_row]:
                cell.fill = PatternFill("solid", fgColor=color)
        append_safe(metrics, [
            key[0], name, len(entries), missing_owner,
            counts["Wait for migration or dependency review"],
            counts["Needs investigation"], note,
        ])
    notes = [
        ("Purpose", "Inventory-based review. Optional Azure evidence and dependency discovery use read-only queries; no resource changes."),
        ("Owner candidates", "Owner fields, reviewer-supplied confirmation and recognized tags are supplied clues, not independently verified; confirm evidence with stakeholders."),
        ("Disposition", "Suggestions are conservative triage, not decommission authorization. Blank reviewer fields require human decisions."),
        ("Shared infrastructure", "Network, monitoring and backup resource types are flagged for migration and dependency review, not proven dependencies."),
        ("Coverage", "An empty RG can mean missing or incomplete export; it is not proof of no resources."),
        ("Usage and activity", "Supplied usage/activity notes are preserved and optionally enriched with resource activity and supported platform metrics. Missing or zero values are not proof of inactivity."),
        ("Resource Activity Log", "Optional live collection covers management-plane resource/child events for the specified window (90 days by default), not OS logins or workload use. User classification requires token claims; caller is not automatically owner."),
        ("Backup evidence", "Optional live collection searches accessible Recovery Services and Data Protection vaults across selected subscriptions and attempts ASR item discovery. Policies describe configuration, not successful execution. Jobs can have shorter historical coverage. Native app/SQL/storage recovery checks require --collect-usage. External subscriptions and third-party products remain unverified."),
        ("Dependencies", "Optional Azure Resource Graph discovery records configured ARM resource-ID references and parent-child containment for resources visible in the selected subscriptions. It includes network references such as VNet peerings when Azure returns them. It is not runtime traffic or proof of every application-level dependency; unindexed, inaccessible, cross-subscription, and service-specific relationships may be missing. Review Dependency coverage."),
        ("Approval", "Verify current use, migration, shared dependencies, recovery/retention, owner and change approvals before removal."),
        ("Decommission assessment", "One review row per exported resource, plus empty-RG warnings. Configured references are not traffic or proof of active workloads; missing references and zero or missing metrics are not proof of disuse. Reviewer decisions require independent validation."),
    ]
    append_safe(instructions, ["Topic", "Explanation"])
    for row in notes:
        append_safe(instructions, row)
    if evidence:
        layouts = [
            ("Resource activity", ["Resource ID", "Event time UTC", "Caller", "Caller type",
                                   "Operation", "Status", "Event ID", "Correlation ID"], "resource_activity"),
            ("VM activity", ["Resource ID", "Event time UTC", "Caller", "Caller type",
                             "Operation", "Status", "Event ID", "Correlation ID"], "activity"),
            ("Backup items", ["Vault ID", "Source resource ID", "Item name", "Protection state",
                              "Policy ID", "Schedule and retention", "Last backup UTC",
                              "Last backup status", "Last recovery point UTC"], "backups"),
            ("Backup jobs", ["Vault ID", "Job ID", "Entity name (not unique ID)", "Operation",
                             "Status", "Start UTC", "End UTC"], "backup_jobs"),
            ("Evidence coverage", ["Scope", "Source", "State", "Requested start UTC",
                                   "Requested end UTC", "Coverage note"], "coverage"),
        ]
        for name, headers, key in layouts:
            sheet = book.create_sheet(name)
            append_safe(sheet, headers)
            for row in evidence.get(key, []):
                append_safe(sheet, row)
            format_sheet(sheet, [48] * len(headers))
        if "recovery_configuration" in evidence:
            sheet = book.create_sheet("Recovery configuration")
            append_safe(sheet, ["Evidence kind", "Vault ID", "Source resource ID", "Item ID", "Safe configuration evidence"])
            for row in evidence["recovery_configuration"]:
                append_safe(sheet, [
                    row.get("kind", ""), row.get("vault_id", ""), row.get("source_id", ""),
                    row.get("id", ""), json.dumps(row, sort_keys=True),
                ])
            format_sheet(sheet, [30, 55, 55, 55, 100])
    if dependencies:
        sheet = book.create_sheet("Dependencies")
        append_safe(sheet, DEPENDENCY_HEADERS)
        for row in dependencies["edges"]:
            append_safe(sheet, row)
        format_sheet(sheet, [39, 55, 42, 30, 34, 65, 55, 42, 30, 38])
        sheet = book.create_sheet("Dependency coverage")
        append_safe(sheet, DEPENDENCY_COVERAGE_HEADERS)
        for row in dependencies["coverage"]:
            append_safe(sheet, row)
        format_sheet(sheet, [39, 34, 18, 20, 24, 100])
    if usage:
        from usage import ALERT_CONTACT_HEADERS, CONFIG_HEADERS, LOG_HEADERS, METRIC_HEADERS, METRICS, USAGE_COVERAGE_HEADERS
        for title, headers, key in (
            ("Usage metrics", METRIC_HEADERS, "usage_metrics"),
            ("Service configuration", CONFIG_HEADERS, "configuration"),
            ("Usage coverage", USAGE_COVERAGE_HEADERS, "usage_coverage"),
            ("Existing log evidence", LOG_HEADERS, "log_evidence"),
            ("Alert contacts", ALERT_CONTACT_HEADERS, "alert_contacts"),
        ):
            sheet = book.create_sheet(title)
            append_safe(sheet, headers)
            for row in usage.get(key, []):
                append_safe(sheet, row)
            format_sheet(sheet, [48] * len(headers))
        type_sheet = book.create_sheet("Resource type coverage")
        append_safe(type_sheet, [
            "Resource type", "Inventory count", "Metric profile",
            "Resources with available metric data", "Resources without available metric data",
            "Assessment limitations",
        ])
        types = {}
        available_metrics = {
            str(row[0]).casefold() for row in usage.get("usage_metrics", [])
            if row[14] == "Available"
        }
        for _, resource, _ in validated:
            kind = resource["resource_type"]
            values = types.setdefault(kind.casefold(), {"name": kind, "total": 0, "available": 0})
            values["total"] += 1
            values["available"] += resource.get("resource_id", "").casefold() in available_metrics
        for key, values in sorted(types.items()):
            append_safe(type_sheet, [
                values["name"], values["total"], "Implemented" if key in METRICS else "Not implemented",
                values["available"], values["total"] - values["available"],
                "Inventory and configured references are best-effort; see resource assessment and usage coverage. "
                "Available means at least one metric returned data, not full metric coverage or business usage.",
            ])
        format_sheet(type_sheet, [50, 20, 24, 35, 40, 100])
        append_safe(instructions, [
            "Alert contacts",
            "Only alert rules and action groups within selected RGs are queried. Email recipients are notification contacts, "
            "not confirmed owners. Scope matches do not establish rule conditions or alert firing. "
            "Action groups outside selected RGs and unavailable records have unknown recipients. Protect the workbook and evidence JSON.",
        ])
        checklist = book.create_sheet("Decision checklist")
        append_safe(checklist, [
            "Subscription ID", "RG", "Resource ID", "Confirmed owner (supplied)",
            "Owner confirmation evidence", "Business purpose", "Migration status",
            "Migration sign-off", "Rollback status", "Retention approval", "Dependency approval",
            "Change approval", "Review result", "Missing human evidence",
            "Recovery requirements (RPO/RTO)", "Restore test evidence",
            "Seasonal / standby use review", "External consumers / DNS review",
        ])
        fields = ("confirmed_owner", "owner_confirmation", "business_purpose", "migration_status",
                  "migration_approval", "rollback_status", "retention_approval", "dependency_approval", "change_approval")
        additional_fields = ("recovery_requirements", "restore_test_evidence", "business_cycle_review",
                             "external_dependency_review")
        for key, resource, _ in validated:
            missing = [field for field in fields + additional_fields if not resource.get(field)]
            append_safe(checklist, [
                key[0], selected[key], resource["resource_id"],
                *[resource.get(field, "Not supplied") for field in fields],
                "Human review required; no automatic deletion approval",
                ", ".join(missing) or "All fields supplied; verify authenticity, adequacy and telemetry before approving.",
                *[resource.get(field) or "Not supplied" for field in additional_fields],
            ])
        format_sheet(checklist, [39, 30, 55] + [40] * 15)
        for row in detail.iter_rows(min_row=2):
            color = "C6EFCE" if row[10].value == "Wait for migration or dependency review" else "D9D9D9"
            row[10].fill = PatternFill("solid", fgColor=color)
        append_safe(instructions, ["Usage evidence",
                    "Platform metrics distinguish populated zero buckets, missing data and failures. Nonzero may be probes or automation; last nonzero is bucket start, not last business use. Check requested window and coverage. Configuration is current only."])
        append_safe(instructions, ["Human decision gates",
                    "Owner/business purpose, migration sign-off, rollback, external dependencies, legal/retention and change approval cannot be established automatically. Supply the optional CSV fields and validate them. No scoring threshold authorizes deletion."])
        append_safe(instructions, ["Existing workspace logs",
                    "Optional supported tables only; events are summarized by resource ID. No agents/diagnostics enabled. Missing tables, retention and unmatched IDs are gaps. No database Query Store queries, packet capture, full flow parsing or OS commands are performed."])
        append_safe(instructions, ["Colors",
                    "Green = precautionary hold for review; grey = insufficient evidence. No automatic yellow deletion candidate is inferred from low or missing metrics."])
    format_sheet(detail, [39, 28, 30, 40, 55, 30, 30, 22, 38, 38, 35, 75, 30, 32, 50, 45, 50, 40, 85])
    format_sheet(summary, [30, 65, 65, 45, 39] + ([40, 65, 65, 65] if collect_usage_live else []))
    format_sheet(metrics, [39, 28, 20, 20, 32, 22, 65])
    format_sheet(review, [34, 90, 38, 39, 30, 45, 70, 90, 90, 38, 55])
    format_sheet(instructions, [28, 110])
    output.parent.mkdir(parents=True, exist_ok=True)
    book.save(output)
    return len(selected), sum(len(entries) for entries in results.values())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=Path, default=ROOT / "resource_groups.resolved.csv")
    parser.add_argument("--resources", type=Path, default=ROOT / "resources.csv")
    parser.add_argument("--output", type=Path, default=ROOT / "resource_assessment.xlsx")
    parser.add_argument("--collect-evidence", action="store_true",
                        help="Query resource management activity, Recovery Services/Data Protection backups and ASR using Azure CLI authentication.")
    parser.add_argument("--collect-dependencies", action="store_true",
                        help="Discover configured Azure resource references with read-only Azure Resource Graph queries.")
    parser.add_argument("--collect-usage", action="store_true",
                        help="Collect resource platform metrics and allowlisted service configuration.")
    parser.add_argument("--log-workspace", action="append", default=[], metavar="WORKSPACE-UUID",
                        help="Optional existing Log Analytics workspace customer ID; repeat as needed. Requires --collect-usage.")
    parser.add_argument("--days", type=int, choices=range(1, 91), default=90, metavar="1-90",
                        help="Activity/job lookback in days (default: 90, not exactly three calendar months).")
    args = parser.parse_args(argv)
    if args.log_workspace and not args.collect_usage:
        parser.error("--log-workspace requires --collect-usage")
    try:
        group_count, resource_count = create_report(
            args.groups, args.resources, args.output, args.collect_evidence, args.days,
            args.collect_dependencies,
            args.collect_usage, args.log_workspace,
        )
    except (ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Saved {args.output}: {group_count} resource groups, {resource_count} matching resources.")
    print("Review all suggestions and coverage warnings; no decommissioning is approved automatically.")
    return 0


if __name__ == "__main__":
    sys.exit(main())