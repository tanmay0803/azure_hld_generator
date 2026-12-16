"""Read-only platform metrics and allowlisted decommission-review configuration."""

import json
import math
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from uuid import UUID

from arm_client import ArmClient, ArmError
from evidence import azure_token
from dependencies import iter_resource_references


METRICS = {
    "microsoft.compute/virtualmachines": (
        "Percentage CPU", "Network In Total", "Network Out Total", "Disk Read Bytes", "Disk Write Bytes",
    ),
    "microsoft.web/sites": ("Requests", "BytesReceived", "BytesSent", "FunctionExecutionCount", "Http5xx", "CpuTime"),
    "microsoft.web/sites/slots": ("Requests", "BytesReceived", "BytesSent", "FunctionExecutionCount", "Http5xx"),
    "microsoft.web/serverfarms": ("CpuPercentage", "MemoryPercentage", "HttpQueueLength"),
    "microsoft.sql/servers/databases": ("cpu_percent", "physical_data_read_percent", "log_write_percent",
                                       "sessions_percent", "connection_successful", "connection_failed"),
    "microsoft.sql/servers/elasticpools": ("cpu_percent", "physical_data_read_percent", "sessions_percent"),
    "microsoft.storage/storageaccounts": ("Transactions", "Ingress", "Egress", "UsedCapacity"),
    "microsoft.storage/storageaccounts/blobservices": ("Transactions", "Ingress", "Egress", "BlobCapacity"),
    "microsoft.storage/storageaccounts/fileservices": ("Transactions", "Ingress", "Egress", "FileCapacity"),
    "microsoft.network/applicationgateways": ("TotalRequests", "Throughput", "CurrentConnections", "FailedRequests"),
    "microsoft.network/loadbalancers": ("ByteCount", "PacketCount", "SYNCount"),
    "microsoft.network/azurefirewalls": ("Throughput", "NetworkRuleHit", "ApplicationRuleHit", "DataProcessed"),
    "microsoft.network/virtualnetworkgateways": ("TunnelIngressBytes", "TunnelEgressBytes", "TunnelAverageBandwidth"),
    "microsoft.cdn/profiles": ("RequestCount", "ResponseSize", "OriginRequestCount"),
    "microsoft.insights/components": ("requests/count", "dependencies/count", "exceptions/count"),
    "microsoft.operationalinsights/workspaces": ("IngestionVolume", "IngestionEvents"),
}
METRIC_HEADERS = [
    "Resource ID", "Metric namespace", "Metric", "Unit", "Aggregation", "Requested start UTC",
    "Requested end UTC", "Returned interval", "Populated buckets", "Zero buckets",
    "Nonzero buckets", "Value summary", "Latest populated bucket UTC", "Latest nonzero bucket UTC",
    "State", "Interpretation",
]
CONFIG_HEADERS = ["Resource ID", "Check", "State", "Safe configuration evidence", "Interpretation"]
USAGE_COVERAGE_HEADERS = ["Resource ID / scope", "Source", "State", "Requested start UTC", "Requested end UTC", "Note"]
LOG_HEADERS = ["Workspace ID", "Table", "Resource ID", "Events returned", "Latest event UTC", "Interpretation"]
ALERT_CONTACT_HEADERS = [
    "Resource ID", "Resource type", "Alert rule ID", "Alert state",
    "Scope match", "Action group ID", "Action group enabled", "Email recipients", "Coverage / interpretation",
]
MANUAL_CHECKS = (
    "Confirm owner/business purpose and shared ownership with stakeholders.",
    "Confirm migration cutover, rollback period, replacement service and approvals.",
    "Confirm business-cycle/seasonal/standby use; zero platform metrics alone is not disuse.",
    "Confirm legal hold, retention, recovery requirements (RPO/RTO), restore tests and change approval.",
    "Validate external/DNS/application dependencies beyond returned ARM references.",
)


def compact(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def select_fields(value, paths):
    result = {}
    for path in paths:
        current = value
        for key in path.split("."):
            if not isinstance(current, dict) or key not in current:
                break
            current = current[key]
        else:
            result[path] = current
    return result


def collect_alert_contacts(resources, client):
    """Map selected-RG alert configuration to resource scopes, not confirmed ownership."""
    versions = {
        "microsoft.insights/metricalerts": "2018-03-01",
        "microsoft.insights/activitylogalerts": "2020-10-01",
        "microsoft.insights/scheduledqueryrules": "2023-12-01",
        "microsoft.alertsmanagement/smartdetectoralertrules": "2021-04-01",
        "microsoft.insights/actiongroups": "2023-01-01",
    }
    records = {}
    coverage = []
    for resource in resources:
        kind = resource["resource_type"].casefold()
        if kind not in versions:
            continue
        identifier = resource["resource_id"]
        try:
            records[identifier.casefold()] = client.request(
                identifier, params={"api-version": versions[kind]}
            )
            coverage.append([identifier, "Alert / action group configuration", "Available",
                             "Selected resource group only; access and scope/condition limitations apply."])
        except ArmError as error:
            coverage.append([identifier, "Alert / action group configuration", "Unavailable", str(error)])
    rows = []
    for alert in resources:
        kind = alert["resource_type"].casefold()
        if kind not in versions or kind == "microsoft.insights/actiongroups":
            continue
        alert_id = alert["resource_id"]
        record = records.get(alert_id.casefold())
        if record is None:
            continue
        props = record.get("properties") or {}
        scopes = props.get("scopes") or props.get("scope") or []
        if isinstance(scopes, str):
            scopes = [scopes]
        if not isinstance(scopes, list):
            scopes = []
        scopes = [scope.rstrip("/") for scope in scopes if isinstance(scope, str)]
        target_types = props.get("targetResourceTypes") or []
        if not isinstance(target_types, list):
            target_types = []
        groups = sorted({
            reference for reference, path in iter_resource_references(props)
            if "/providers/microsoft.insights/actiongroups/" in reference.casefold()
            and "action" in path.casefold()
        }, key=str.casefold)
        matches = []
        for resource in resources:
            identifier = resource["resource_id"]
            matching_scopes = [
                scope for scope in scopes
                if identifier.casefold() == scope.casefold()
                or identifier.casefold().startswith(scope.casefold() + "/")
            ]
            if target_types and resource["resource_type"].casefold() not in {
                str(value).casefold() for value in target_types
            }:
                continue
            if matching_scopes:
                exact = any(identifier.casefold() == scope.casefold() for scope in matching_scopes)
                matches.append((identifier, resource["resource_type"], "Exact resource" if exact else "Broader scope; potential match"))
        if not matches:
            matches = [("", "", "No selected resource scope match")]
        for group in groups or [""]:
            group_record = records.get(group.casefold())
            emails = []
            if group_record:
                receivers = (group_record.get("properties") or {}).get("emailReceivers") or []
                emails = sorted({
                    item["emailAddress"] for item in receivers
                    if isinstance(item, dict) and isinstance(item.get("emailAddress"), str)
                    and item["emailAddress"].strip()
                })
            status = (
                "Action group not present/readable in selected RGs; recipients unknown."
                if group and group_record is None else
                "No action group ID returned." if not group else
                "Email recipients are notification contacts, not verified resource owners."
            )
            for identifier, resource_type, scope_match in matches:
                rows.append([
                    identifier, resource_type, alert_id,
                    str(props.get("enabled", props.get("state", "Not returned"))),
                    scope_match, group,
                    str((group_record.get("properties") or {}).get("enabled", "Not returned")) if group_record else "Unavailable",
                    "; ".join(emails),
                    status + " Scope match does not prove conditions match or that an alert fired.",
                ])
    return rows, coverage


def summarize_metric(metric, aggregation):
    points = {}
    for series in metric.get("timeseries", []):
        if series.get("metadatavalues"):
            raise ArmError("Unexpected dimensioned metric response; refusing misleading aggregate")
        for point in series.get("data", []):
            value = point.get(aggregation.lower())
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ArmError("Invalid metric value")
                stamp = point.get("timeStamp")
                if not isinstance(stamp, str):
                    raise ArmError("Metric datapoint missing timestamp")
                if stamp in points and points[stamp] != value:
                    raise ArmError("Conflicting metric datapoints")
                points[stamp] = value
    values = list(points.values())
    positive = [stamp for stamp, value in points.items() if value != 0]
    if not values:
        return [0, 0, 0, "", "", "", "No data"]
    summary = (
        f"Sum of returned totals: {sum(values):.6g}"
        if aggregation == "Total" else
        f"Min {min(values):.6g}; max {max(values):.6g}; "
        f"unweighted mean of returned {aggregation.lower()} buckets {sum(values)/len(values):.6g}"
    )
    return [len(values), sum(v == 0 for v in values), len(positive), summary,
            max(points), max(positive, default=""), "Available"]


def collect_usage(resources, client=None, days=90, workspaces=()):
    if not 1 <= days <= 90:
        raise ValueError("Usage lookback must be 1-90 days")
    workspaces = [str(UUID(workspace)) for workspace in workspaces]
    client = client or ArmClient(azure_token)
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(days=days)
    start_text, end_text = (value.isoformat().replace("+00:00", "Z") for value in (start, end))
    result = {"usage_metrics": [], "configuration": [], "usage_coverage": [], "log_evidence": [],
              "resource_updates": {}, "usage_window_start_utc": start_text, "usage_window_end_utc": end_text}
    result["alert_contacts"], alert_coverage = collect_alert_contacts(resources, client)
    for identifier, source, state, note in alert_coverage:
        coverage_row = [identifier, source, state, start_text, end_text, note]
        result["usage_coverage"].append(coverage_row)
        if state != "Available":
            print(f"WARNING: {identifier}: {source}: {note}", file=sys.stderr)
    seen = set()

    def coverage(identifier, source, state, note):
        result["usage_coverage"].append([identifier, source, state, start_text, end_text, note])
        if state in ("Unavailable", "Partial"):
            print(f"WARNING: {identifier}: {source}: {note}", file=sys.stderr)

    def config(identifier, check, path, version, fields, listed=False, recovery=False, read_post=False):
        try:
            if listed:
                records = list(client.list_items(path, params={"api-version": version}))
                safe = [select_fields(record, fields) for record in records]
            else:
                record = (
                    client.request(path, params={"api-version": version}, body={})
                    if read_post else client.request(path, params={"api-version": version})
                )
                safe = select_fields(record, fields)
            state = "Available" if safe else "No fields returned"
            note = "Current configuration only, not historical usage. Missing fields are unknown, not false."
            text = compact(safe)
        except ArmError as error:
            state, text, note = "Unavailable", "", str(error)
        # Split long list responses so evidence is never truncated by Excel.
        if state == "Available" and isinstance(safe, list):
            for record in safe:
                result["configuration"].append([identifier, check, state, compact(record), note])
            if not safe:
                result["configuration"].append([identifier, check, "No records returned", "[]", note])
        else:
            result["configuration"].append([identifier, check, state, text, note])
        if recovery and state == "Available":
            update = result["resource_updates"].setdefault(identifier.casefold(), {})
            update["recovery_review_required"] = "yes"
            previous = update.get("backup_evidence", "")
            detail = f"{len(safe)} records; see Service configuration" if listed else text
            message = f"{check}: {detail}. Current configuration/history only; review Service configuration and coverage."
            update["backup_evidence"] = f"{previous}\n{message}" if previous else message
        coverage(identifier, check, state, note)
        return record if not listed and state == "Available" else None

    def metrics(identifier, kind, owner_id=None):
        desired = METRICS.get(kind)
        if not desired:
            coverage(identifier, "Platform metrics", "Not supported",
                     "No metric profile implemented for this resource type; no inference of inactivity.")
            return
        base = identifier + "/providers/Microsoft.Insights/"
        try:
            definitions = list(client.list_items(
                base + "metricDefinitions", params={"api-version": "2023-10-01", "metricnamespace": kind},
            ))
        except ArmError as error:
            coverage(identifier, "Metric definitions", "Unavailable", str(error))
            return
        index = {str(d.get("name", {}).get("value", "")).casefold(): d for d in definitions}
        summaries = []
        latest_nonzero = []
        for name in desired:
            definition = index.get(name.casefold())
            if not definition:
                coverage(identifier, f"Metric: {name}", "Not advertised",
                         "Metric not advertised for this resource/namespace; not a zero value.")
                continue
            supported = definition.get("supportedAggregationTypes") or [definition.get("primaryAggregationType")]
            aggregation = next((a for a in ("Total", "Average", "Maximum") if a in supported), None)
            if not aggregation:
                coverage(identifier, f"Metric: {name}", "Not supported", "No supported scalar aggregation")
                continue
            actual_name = definition["name"]["value"]
            points = []
            intervals = set()
            state_error = None
            cursor = start
            # Metrics requests have service time-range limits; small windows preserve all pages/windows.
            while cursor < end:
                chunk_end = min(cursor + timedelta(days=7), end)
                try:
                    response = client.request(base + "metrics", params={
                        "api-version": "2023-10-01", "metricnamespace": kind, "metricnames": actual_name,
                        "aggregation": aggregation, "interval": "PT1H", "AutoAdjustTimegrain": "true",
                        "timespan": cursor.isoformat().replace("+00:00", "Z") + "/" + chunk_end.isoformat().replace("+00:00", "Z"),
                    })
                    values = response.get("value")
                    if not isinstance(values, list) or len(values) != 1:
                        raise ArmError("Missing or unexpected metric response")
                    value = values[0]
                    if value.get("errorCode") not in (None, "Success", "success"):
                        raise ArmError(f"Metric service returned {value.get('errorCode')}")
                    if str(value.get("name", {}).get("value", "")).casefold() != actual_name.casefold():
                        raise ArmError("Metric response name mismatch")
                    intervals.add(str(response.get("interval", "Not returned")))
                    points.extend(value.get("timeseries", []))
                except ArmError as error:
                    state_error = str(error)
                    break
                cursor = chunk_end
            try:
                stats = summarize_metric({"timeseries": points}, aggregation)
            except ArmError as error:
                stats = [0, 0, 0, "", "", "", "Unavailable"]
                state_error = str(error)
            if state_error:
                stats[-1] = "Partial" if stats[0] else "Unavailable"
            note = (
                "Populated buckets only; null/missing periods are unknown. Nonzero may be health probes, "
                "automation or baseline service use; not proof of business use. Last nonzero is bucket start, not last request."
            )
            if state_error:
                note += " " + state_error
            row = [identifier, kind, actual_name, definition.get("unit", ""), aggregation,
                   start_text, end_text, ",".join(sorted(intervals)), *stats, note]
            result["usage_metrics"].append(row)
            coverage(identifier, f"Metric: {actual_name}", stats[-1], note)
            summaries.append(f"{actual_name}: {stats[-1]}; {stats[0]} populated buckets; {stats[2]} nonzero. {stats[3]}")
            if stats[5]:
                latest_nonzero.append(f"{actual_name}: {stats[5]}")
        if summaries:
            update = result["resource_updates"].setdefault((owner_id or identifier).casefold(), {})
            label = f"{kind}: " if owner_id else ""
            message = label + "\n".join(summaries)
            previous = update.get("usage_evidence", "")
            update["usage_evidence"] = f"{previous}\n{message}" if previous else message
            if latest_nonzero:
                message = label + "Latest nonzero metric bucket starts (UTC): " + "; ".join(latest_nonzero)
                previous = update.get("last_activity", "")
                update["last_activity"] = f"{previous}\n{message}" if previous else message
                update["usage_metric_nonzero"] = "yes"
            # Metrics never automatically approve a resource for deletion or identify an owner.

    for resource in resources:
        identifier = resource.get("resource_id", "")
        kind = resource["resource_type"].casefold()
        if not identifier:
            raise ValueError("resource_id is required for usage/configuration collection")
        if identifier.casefold() in seen:
            continue
        seen.add(identifier.casefold())
        print(f"Usage/configuration: {resource['resource_name']}", flush=True)
        metrics(identifier, kind)
        if kind == "microsoft.compute/virtualmachines":
            config(identifier, "VM instance state", identifier + "/instanceView", "2024-07-01", (
                "statuses", "vmAgent.statuses",
            ))
        if kind in ("microsoft.web/sites", "microsoft.web/sites/slots"):
            config(identifier, "App hosting", identifier, "2024-11-01", (
                "properties.state", "properties.serverFarmId", "properties.enabled",
                "properties.virtualNetworkSubnetId", "properties.httpsOnly",
            ))
            config(identifier, "App backup schedule", identifier + "/config/backup/list", "2024-11-01", (
                "properties.enabled", "properties.backupSchedule",
            ), recovery=True, read_post=True)
            config(identifier, "App backup history", identifier + "/backups", "2024-11-01", (
                "name", "properties.status", "properties.created", "properties.finishedTimeStamp",
                "properties.lastRestoreTimeStamp", "properties.scheduled",
            ), listed=True, recovery=True)
            if kind == "microsoft.web/sites":
                config(identifier, "Deployment slots", identifier + "/slots", "2024-11-01", (
                    "id", "name", "properties.state", "properties.serverFarmId",
                ), listed=True)
        elif kind == "microsoft.sql/servers/databases":
            for suffix, version, fields in (
                ("backupShortTermRetentionPolicies/default", "2023-08-01",
                 ("properties.retentionDays", "properties.diffBackupIntervalInHours")),
                ("backupLongTermRetentionPolicies/default", "2023-08-01",
                 ("properties.weeklyRetention", "properties.monthlyRetention", "properties.yearlyRetention", "properties.weekOfYear")),
            ):
                config(identifier, suffix, identifier + "/" + suffix, version, fields, recovery=True)
            config(identifier, "SQL replication links", identifier + "/replicationLinks", "2023-08-01", (
                "id", "properties.partnerServer", "properties.partnerDatabase", "properties.replicationState",
                "properties.role", "properties.partnerRole",
            ), listed=True)
        elif kind == "microsoft.storage/storageaccounts":
            config(identifier, "Storage access configuration", identifier, "2023-05-01", (
                "sku.name", "properties.accessTier", "properties.publicNetworkAccess",
                "properties.allowBlobPublicAccess", "properties.minimumTlsVersion",
            ))
            for service in ("blob", "file"):
                service_id = identifier + f"/{service}Services/default"
                metrics(service_id, kind + f"/{service}services", owner_id=identifier)
                config(identifier, service + " retention configuration", service_id, "2023-05-01", (
                    "properties.deleteRetentionPolicy", "properties.containerDeleteRetentionPolicy",
                    "properties.isVersioningEnabled", "properties.shareDeleteRetentionPolicy",
                    "properties.restorePolicy",
                ), recovery=True)
            config(identifier, "Storage containers retention", identifier + "/blobServices/default/containers",
                   "2023-05-01", ("id", "name", "properties.hasLegalHold", "properties.hasImmutabilityPolicy",
                                 "properties.immutabilityPolicy", "properties.legalHold.hasLegalHold"),
                   listed=True, recovery=True)
            config(identifier, "Storage lifecycle", identifier + "/managementPolicies/default", "2023-05-01",
                   ("properties.policy.rules",))
        elif kind in ("microsoft.insights/metricalerts", "microsoft.insights/scheduledqueryrules",
                      "microsoft.insights/activitylogalerts", "microsoft.alertsmanagement/smartdetectoralertrules"):
            version = {"microsoft.insights/metricalerts": "2018-03-01",
                       "microsoft.insights/activitylogalerts": "2020-10-01",
                       "microsoft.insights/scheduledqueryrules": "2023-12-01",
                       "microsoft.alertsmanagement/smartdetectoralertrules": "2021-04-01"}[kind]
            config(identifier, "Alert rule configuration", identifier, version, (
                "properties.enabled", "properties.state", "properties.scopes", "properties.severity",
                "properties.evaluationFrequency", "properties.windowSize", "properties.autoMitigate",
            ))
        elif kind == "microsoft.insights/actiongroups":
            config(identifier, "Action group", identifier, "2023-01-01", ("properties.enabled",))
        elif kind == "microsoft.operationalinsights/workspaces":
            config(identifier, "Workspace retention", identifier, "2023-09-01", (
                "properties.retentionInDays", "properties.workspaceCapping.dailyQuotaGb",
            ))
            config(identifier, "Table retention", identifier + "/tables", "2022-10-01", (
                "name", "properties.retentionInDays", "properties.totalRetentionInDays", "properties.plan",
            ), listed=True)
        elif kind == "microsoft.insights/components":
            config(identifier, "Application Insights linkage", identifier, "2020-02-02", (
                "properties.WorkspaceResourceId", "properties.SamplingPercentage", "properties.RetentionInDays",
            ))
        if kind.startswith("microsoft.network/"):
            versions = {
                "microsoft.network/networkwatchers/flowlogs": "2023-09-01",
            }
            try:
                network = client.request(identifier, params={"api-version": versions.get(kind, "2023-09-01")})
                references = list(iter_resource_references(network.get("properties") or {}))
                for target, path in references:
                    result["configuration"].append([
                        identifier, "Network configured reference", "Available",
                        compact({"target": target, "property": path}),
                        "Reference only, not traffic. Review full Dependencies sheet for reverse consumers.",
                    ])
                result["configuration"].append([
                    identifier, "Network state", "Available",
                    compact(select_fields(network, ("properties.provisioningState", "properties.operationalState",
                                                    "properties.enabled", "properties.webApplicationFirewallConfiguration.enabled",
                                                    "properties.webApplicationFirewallConfiguration.firewallMode"))),
                    "Current state only; no routing, connectivity or live traffic proof.",
                ])
                coverage(identifier, "Network configured references", "Available", f"{len(references)} references returned.")
            except ArmError as error:
                coverage(identifier, "Network configured references", "Unavailable", str(error))
        # Discover configured log destinations without fetching application settings, SAS URLs or keys.
        config(identifier, "Diagnostic destinations", identifier + "/providers/Microsoft.Insights/diagnosticSettings",
               "2021-05-01-preview", ("id", "name", "properties.workspaceId", "properties.storageAccountId",
                                      "properties.eventHubAuthorizationRuleId", "properties.logs",
                                      "properties.metrics"), listed=True)
        for note in MANUAL_CHECKS:
            coverage(identifier, "Human verification", "Required", note)
    if workspaces:
        collect_logs(workspaces, resources, days, result, coverage)
    else:
        coverage("All selected resources", "Guest/application/flow log evidence", "Not collected",
                 "Provide --log-workspace UUID for supported existing tables. No diagnostics/agents will be enabled.")
    return result


def collect_logs(workspaces, resources, days, result, coverage):
    """Query existing workspace tables through Azure CLI; never enable logging."""
    import shutil
    az = shutil.which("az")
    resource_ids = [r["resource_id"].casefold() for r in resources]
    # Exact resource matching prevents unrelated workspace activity being attributed to selected resources.
    tables = ("AppRequests", "AppDependencies", "AppServiceHTTPLogs", "AGWAccessLogs",
              "AzureNetworkAnalytics_CL", "SecurityEvent", "Syslog", "AzureDiagnostics")
    for workspace in dict.fromkeys(workspaces):
        workspace = str(UUID(workspace))
        for table in tables:
            query = (
                f"let selected=dynamic({json.dumps(resource_ids)}); "
                f"{table} | where TimeGenerated >= ago({days}d) "
                "| where tolower(tostring(column_ifexists('_ResourceId', ''))) in (selected) "
                "| summarize Events=count(), Latest=max(TimeGenerated) by ResourceId=tostring(column_ifexists('_ResourceId', ''))"
            )
            if len(query.encode("utf-8")) > 24000:
                coverage(workspace, table, "Unavailable",
                         "Resource-ID query exceeds safe CLI size. Run a smaller RG batch for workspace queries.")
                continue
            if not az:
                coverage(workspace, table, "Unavailable", "Azure CLI not found")
                continue
            try:
                process = subprocess.run(
                    [az, "monitor", "log-analytics", "query", "--workspace", workspace,
                     "--analytics-query", query, "-o", "json"],
                    capture_output=True, text=True, timeout=180, check=True,
                )
                rows = json.loads(process.stdout)
                if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                    raise ValueError("Invalid log query response")
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                # Do not print stderr: service errors may contain customer queries or credentials.
                coverage(workspace, table, "Unavailable",
                         f"{type(error).__name__}: query failed or table is unavailable; check access/table existence.")
                continue
            coverage(workspace, table, "Available",
                     "Existing logs only. Event counts are not business use; table retention/ingestion/resource-ID gaps possible.")
            for row in rows:
                identifier = str(row.get("ResourceId", ""))
                if identifier.casefold() not in resource_ids:
                    raise ValueError("Workspace query returned an out-of-scope resource")
                result["log_evidence"].append([
                    workspace, table, identifier, row.get("Events", ""), row.get("Latest", ""),
                    "Events in existing table; not proof of user sessions, successful requests, or current dependency.",
                ])
