"""Read Azure resource activity and Recovery Services backup evidence."""

import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from arm_client import ArmClient, ArmError


BACKUP_API = "2025-08-01"
DATA_PROTECTION_API = "2025-07-01"
SITE_RECOVERY_API = "2025-02-01"
VM_TYPE = "microsoft.compute/virtualmachines"

# Explicitly restricted to schedule and retention fields, never arbitrary API objects.
POLICY_FIELDS = frozenset({
    "schedulePolicyType", "scheduleRunFrequency", "scheduleRunDays", "scheduleRunTimes",
    "scheduleWeeklyFrequency", "scheduleInterval", "scheduleWindowStartTime",
    "scheduleWindowDuration", "timeZone", "retentionPolicyType", "dailySchedule",
    "weeklySchedule", "monthlySchedule", "yearlySchedule", "retentionTimes",
    "retentionDuration", "count", "durationType", "daysOfTheWeek", "daysOfTheMonth",
    "monthsOfYear", "weeksOfTheMonth", "retentionScheduleFormatType",
    "retentionScheduleDaily", "retentionScheduleWeekly", "date", "isLast",
    "policyRules", "name", "objectType", "trigger", "schedule", "repeatingTimeIntervals",
    "taggingCriteria", "criteria", "scheduleTimes", "isDefault", "tagInfo",
    "tagName", "taggingPriority", "lifecycles", "deleteAfter", "duration",
    "sourceDataStore", "targetDataStoreCopySettings", "copyAfter", "dataStore",
    "dataStoreType", "backupParameters", "backupType", "datasourceTypes",
})


def safe_policy(value):
    if isinstance(value, dict):
        return {key: safe_policy(item) for key, item in value.items() if key in POLICY_FIELDS}
    if isinstance(value, list):
        return [safe_policy(item) for item in value]
    return value if isinstance(value, (str, int, float, bool)) or value is None else None


def utc_text(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def backup_job_filter_time(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Backup job filter dates must have a timezone.")
    value = value.astimezone(timezone.utc)
    # Match Azure CLI's legacy UTC filter format without locale-dependent AM/PM.
    return (
        f"{value:%Y-%m-%d} {value.hour % 12 or 12:02d}:{value:%M:%S} "
        f"{'AM' if value.hour < 12 else 'PM'}"
    )


def azure_token():
    az = shutil.which("az")
    if not az:
        raise ArmError("Azure CLI not found on PATH.")
    try:
        result = subprocess.run(
            [az, "account", "get-access-token", "--resource", "https://management.azure.com/", "-o", "json"],
            capture_output=True, text=True, check=True, timeout=30,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ArmError("Could not obtain an Azure CLI ARM token; check the active login.") from error
    token = data.get("accessToken") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise ArmError("Azure CLI returned no ARM token.")
    return token


def caller_type(event):
    claims = event.get("claims") or {}
    identity_type = str(claims.get("idtyp", "")).lower()
    if identity_type == "app":
        return "Application"
    if identity_type == "user" or claims.get("http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn"):
        return "User (token claims)"
    return "Unknown"


def activity_row(event):
    operation = event.get("operationName") or {}
    status = event.get("status") or {}
    return [
        event.get("resourceId", ""), event.get("eventTimestamp", ""),
        event.get("caller", ""), caller_type(event),
        operation.get("value", ""), status.get("value", ""),
        event.get("eventDataId", ""), event.get("correlationId", ""),
    ]


def policy_description(policy):
    props = policy.get("properties") or {}
    schedule = props.get("schedulePolicy")
    if not isinstance(schedule, dict):
        return "Schedule not returned"
    return json.dumps({
        "timeZone": props.get("timeZone", "Not returned"),
        "schedule": safe_policy(schedule),
        "retention": safe_policy(props.get("retentionPolicy", "Not returned")),
    }, sort_keys=True)


def collect_data_protection(client, subscriptions, selected, resources, evidence, coverage, start, end):
    """Collect subscription-wide vaults and explicitly allowlisted configuration fields."""
    selected_ids = {
        r.get("resource_id", "").casefold() for r in resources
        if (r.get("subscription_id", "").casefold(), r.get("resource_group", "").casefold()) in selected
        and r.get("resource_id")
    }

    def read(path, source, scope):
        values = []
        try:
            for value in client.list_items(path, params={"api-version": DATA_PROTECTION_API}):
                values.append(value)
        except ArmError as error:
            coverage(scope, source, "Partial" if values else "Unavailable", str(error))
            return values, False
        coverage(scope, source, "Available", "All returned pages read; permissions and service retention can limit visibility.")
        return values, True

    for sid in subscriptions:
        vaults, complete = read(
            f"/subscriptions/{quote(sid, safe='')}/providers/Microsoft.DataProtection/backupVaults",
            "Data Protection vault discovery", sid,
        )
        if not complete:
            for resource in resources:
                rid = resource.get("resource_id", "").casefold()
                if rid in selected_ids and resource.get("subscription_id", "").casefold() == sid.casefold():
                    evidence["resource_updates"].setdefault(rid, {})["data_protection_evidence"] = (
                        "Data Protection vault discovery incomplete; absence of backup cannot be established."
                    )
        for vault in vaults:
            vault_id = str(vault.get("id") or "")
            match = re.fullmatch(
                r"/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft.DataProtection/backupVaults/[^/]+",
                vault_id, re.I,
            )
            if not match or match.group(1).casefold() != sid.casefold():
                raise ValueError("Azure returned a Data Protection vault outside the requested subscription or with an invalid ID.")
            security = (vault.get("properties") or {}).get("securitySettings") or {}
            soft = security.get("softDeleteSettings") or {}
            immutable = security.get("immutabilitySettings") or {}
            config = immutable.get("configuration") or {}
            evidence["recovery_configuration"].append({
                "kind": "data_protection_vault", "vault_id": vault_id,
                "soft_delete_state": soft.get("state", "Not returned"),
                "soft_delete_retention_days": soft.get("retentionDurationInDays", "Not returned"),
                "immutability_state": immutable.get("state", "Not returned"),
                "immutability_type": config.get("type", "Not returned"),
                "immutability_duration_days": config.get("durationInDays", "Not returned"),
            })
            instances, instances_complete = read(vault_id + "/backupInstances", "Data Protection backupInstances", vault_id)
            policies, policies_complete = read(vault_id + "/backupPolicies", "Data Protection backupPolicies", vault_id)
            jobs, jobs_complete = read(vault_id + "/backupJobs", "Data Protection backupJobs", vault_id)
            policy_map = {}
            for policy in policies:
                policy_id = str(policy.get("id") or "")
                policy_data = safe_policy(policy.get("properties") or {})
                policy_map[policy_id.casefold()] = policy_data
                evidence["recovery_configuration"].append({
                    "kind": "data_protection_policy", "vault_id": vault_id,
                    "id": policy_id, "schedule_retention": policy_data,
                })
            for instance in instances:
                props = instance.get("properties") or {}
                source = str((props.get("dataSourceInfo") or {}).get("resourceID") or "")
                source_set = str((props.get("dataSourceSetInfo") or {}).get("resourceID") or "")
                policy_id = str((props.get("policyInfo") or {}).get("policyId") or "")
                row = {
                    "kind": "data_protection_instance", "vault_id": vault_id,
                    "id": instance.get("id", ""), "source_id": source, "source_set_id": source_set,
                    "friendly_name": props.get("friendlyName", ""),
                    "protection_status": (props.get("protectionStatus") or {}).get("status", "Not returned"),
                    "current_protection_state": props.get("currentProtectionState", "Not returned"),
                    "policy_id": policy_id,
                    "schedule_retention": policy_map.get(policy_id.casefold(), "Policy unavailable or not returned"),
                }
                evidence["recovery_configuration"].append(row)
                for resource_id in {source.casefold(), source_set.casefold()} & selected_ids:
                    update = evidence["resource_updates"].setdefault(resource_id, {})
                    prefix = update.get("data_protection_evidence", "")
                    update["data_protection_evidence"] = (
                        prefix + f"\nBackup instance {row['id']} in {vault_id}; status: {row['protection_status']}; "
                        f"policy: {policy_id or 'Not returned'}."
                    ).strip()
                    update["backup_records_present"] = "yes"
            seen_jobs, undated_jobs = set(), 0
            for job in jobs:
                props = job.get("properties") or {}
                start_time = props.get("startTime", "")
                try:
                    job_time = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
                    if job_time.tzinfo is None:
                        raise ValueError("Missing timezone")
                    in_window = start <= job_time <= end
                except ValueError:
                    undated_jobs += 1
                    in_window = False
                if in_window:
                    job_id = str(job.get("id") or "")
                    if job_id and job_id.casefold() in seen_jobs:
                        continue
                    if job_id:
                        seen_jobs.add(job_id.casefold())
                    evidence["recovery_configuration"].append({
                        "kind": "data_protection_job", "vault_id": vault_id,
                        "id": job_id, "instance_id": props.get("backupInstanceId", ""),
                        "source_id": props.get("dataSourceId", ""), "operation": props.get("operation", ""),
                        "status": props.get("status", ""), "start_time": start_time,
                        "end_time": props.get("endTime", ""),
                    })
            if undated_jobs:
                jobs_complete = False
                coverage(vault_id, "Data Protection backupJobs timestamps", "Partial",
                         f"{undated_jobs} returned jobs have missing or invalid timezone-aware start times and were omitted.")
            if vault_id.casefold() in selected_ids:
                evidence["resource_updates"].setdefault(vault_id.casefold(), {})["backup_evidence"] = (
                    "Data Protection vault: see recovery_configuration and coverage; "
                    f"instances {'available' if instances_complete else 'incomplete'}, "
                    f"policies {'available' if policies_complete else 'incomplete'}, "
                    f"jobs {'available' if jobs_complete else 'incomplete'}. "
                    "Job history may be retention-limited; jobs with missing or invalid start times are omitted."
                )


def collect_evidence(groups, resources, client=None, days=90):
    if not 1 <= days <= 90:
        raise ValueError("Activity lookback must be between 1 and 90 days.")
    client = client or ArmClient(azure_token)
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(days=days)
    start_text, end_text = start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")
    evidence = {
        "window_start_utc": start_text, "window_end_utc": end_text,
        "activity": [], "resource_activity": [], "backups": [], "backup_jobs": [], "coverage": [],
        "resource_updates": {}, "recovery_configuration": [],
    }
    selected = {(sid.casefold(), rg.casefold()) for sid, rg in groups}
    vms = {
        r["resource_id"].casefold(): r for r in resources
        if r.get("resource_type", "").casefold() == VM_TYPE and r.get("resource_id")
        and (r["subscription_id"].casefold(), r["resource_group"].casefold()) in selected
    }
    scoped_resources = {
        r["resource_id"].casefold(): r for r in resources
        if r.get("resource_id")
        and (r["subscription_id"].casefold(), r["resource_group"].casefold()) in selected
    }

    def coverage(scope, source, state, detail):
        evidence["coverage"].append([scope, source, state, start_text, end_text, detail])
        if state != "Available":
            print(f"WARNING: {scope}: {source}: {detail}", file=sys.stderr)

    def recovery_jobs(vault_id):
        values, seen, failed, successful = [], set(), [], 0
        cursor = start
        while cursor < end:
            chunk_end = min(cursor + timedelta(days=7), end)
            try:
                for job in client.list_items(vault_id + "/backupJobs", params={
                    "api-version": BACKUP_API,
                    "$filter": (
                        f"startTime eq '{backup_job_filter_time(cursor)}' "
                        f"and endTime eq '{backup_job_filter_time(chunk_end)}'"
                    ),
                }):
                    job_id = str(job.get("id") or "").casefold()
                    if not job_id or job_id not in seen:
                        values.append(job)
                        if job_id:
                            seen.add(job_id)
                successful += 1
            except ArmError as error:
                failed.append(f"{utc_text(cursor)} to {utc_text(chunk_end)}: {error}")
            cursor = chunk_end
        state = "Available" if not failed else ("Partial" if successful or values else "Unavailable")
        detail = ("All requested chunks and returned pages read; job retention and service filtering may limit history."
                  if not failed else "Incomplete job history; failed chunks/pages: " + "; ".join(failed))
        coverage(vault_id, "backupJobs", state, detail)
        return values, state

    for sid, rg in groups:
        scoped = [identifier for identifier, resource in scoped_resources.items()
                  if resource["subscription_id"].casefold() == sid.casefold()
                  and resource["resource_group"].casefold() == rg.casefold()]
        if not scoped:
            continue
        try:
            events = list(client.list_items(
                f"/subscriptions/{quote(sid, safe='')}/providers/microsoft.insights/eventtypes/management/values",
                params={
                    "api-version": "2015-04-01",
                    "$filter": f"eventTimestamp ge '{start_text}' and eventTimestamp le '{end_text}' and resourceGroupName eq '{rg.replace(chr(39), chr(39) * 2)}'",
                },
            ))
        except ArmError as error:
            coverage(f"{sid}/{rg}", "Resource Activity Log", "Unavailable", str(error))
            for identifier in scoped:
                evidence["resource_updates"][identifier] = {
                    "usage_evidence": f"Resource Activity Log query unavailable: {error}",
                    "last_activity": "Unavailable",
                }
            continue
        coverage(f"{sid}/{rg}", "Resource Activity Log", "Available",
                 "All returned pages read. Management-plane events only; not guest logins or workload usage. Retention/ingestion gaps remain possible.")
        scoped_set = set(scoped)
        events_by_resource = {identifier: [] for identifier in scoped}
        for event in events:
            candidate = str(event.get("resourceId", "")).casefold().rstrip("/")
            while candidate:
                if candidate in scoped_set:
                    events_by_resource[candidate].append(event)
                    break
                candidate = candidate.rpartition("/")[0]
        for identifier in scoped:
            relevant = events_by_resource[identifier]
            relevant.sort(key=lambda event: event.get("eventTimestamp", ""), reverse=True)
            evidence["resource_activity"].extend(activity_row(event) for event in relevant)
            if identifier in vms:
                evidence["activity"].extend(activity_row(event) for event in relevant)
            users = [event for event in relevant if caller_type(event) == "User (token claims)"]
            update = {
                "usage_evidence": (
                    f"{len(relevant)} resource/child management events returned over {days} days; "
                    f"{len(users)} events with user token claims (events, not unique actions). "
                    "No events does not prove the resource is unused."
                ),
                "last_activity": (
                    f"Latest management event: {relevant[0].get('eventTimestamp', 'Not returned')}"
                    if relevant else f"No management events returned in the queried {days}-day window."
                ),
            }
            if users:
                update["recent_user_activity"] = "yes"
                update["last_activity"] += (
                    f"; latest user event: {users[0].get('eventTimestamp', '')}, "
                    f"caller {users[0].get('caller', '')}"
                )
            evidence["resource_updates"][identifier] = update

    vault_failures = set()
    protected = {identifier: [] for identifier in vms}
    subscriptions = sorted({sid for sid, _ in groups})
    for sid in subscriptions:
        try:
            vaults = list(client.list_items(
                f"/subscriptions/{quote(sid, safe='')}/resources",
                params={"api-version": "2021-04-01", "$filter": "resourceType eq 'Microsoft.RecoveryServices/vaults'"},
            ))
        except ArmError as error:
            vault_failures.add(sid.casefold())
            coverage(sid, "Recovery Services vault discovery", "Unavailable", str(error))
            continue
        coverage(sid, "Recovery Services vault discovery", "Available",
                 "Accessible vaults across the subscription queried, including vaults outside selected RGs; no cross-subscription backup search.")
        for vault in vaults:
            vault_id = vault["id"]
            match = re.fullmatch(
                r"/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft.RecoveryServices/vaults/[^/]+",
                vault_id, re.I,
            )
            if not match or match.group(1).casefold() != sid.casefold():
                raise ValueError("Azure returned a vault outside the requested subscription or with an invalid ID.")
            vault_scope = (sid.casefold(), match.group(2).casefold())
            vault_props = vault.get("properties")
            vault_props = vault_props if isinstance(vault_props, dict) else {}
            security = vault_props.get("securitySettings")
            security = security if isinstance(security, dict) else {}
            soft = security.get("softDeleteSettings")
            soft = soft if isinstance(soft, dict) else {}
            immutable = security.get("immutabilitySettings")
            immutable = immutable if isinstance(immutable, dict) else {}

            def setting(source, key, value_type, missing="Not returned"):
                value = source.get(key)
                return value if type(value) is value_type else missing

            try:
                config = client.request(vault_id + "/backupconfig/vaultconfig",
                                        params={"api-version": BACKUP_API})
            except ArmError as error:
                config_props, missing = {}, "Unavailable"
                coverage(vault_id, "Recovery Services backupconfig/vaultconfig", "Unavailable", str(error))
            else:
                config_props = config.get("properties")
                config_props = config_props if isinstance(config_props, dict) else {}
                missing = "Not returned"
                coverage(vault_id, "Recovery Services backupconfig/vaultconfig", "Available",
                         "Configuration read; omitted properties and vault discovery security settings may not be returned.")
            evidence["recovery_configuration"].append({
                "kind": "recovery_services_vault", "vault_id": vault_id,
                "vault_soft_delete_state": setting(soft, "softDeleteState", str),
                "vault_soft_delete_retention_days": setting(soft, "softDeleteRetentionPeriodInDays", int),
                "vault_enhanced_security_state": setting(soft, "enhancedSecurityState", str),
                "immutability_state": setting(immutable, "state", str),
                "backup_soft_delete_feature_state": setting(config_props, "softDeleteFeatureState", str, missing),
                "backup_soft_delete_retention_days": setting(config_props, "softDeleteRetentionPeriodInDays", int, missing),
                "backup_enhanced_security_state": setting(config_props, "enhancedSecurityState", str, missing),
            })
            items = policies = None
            jobs, jobs_state = recovery_jobs(vault_id)
            for suffix in ("backupProtectedItems", "backupPolicies"):
                params = {"api-version": BACKUP_API}
                try:
                    values = list(client.list_items(vault_id + "/" + suffix, params=params))
                except ArmError as error:
                    coverage(vault_id, suffix, "Unavailable", str(error))
                    if suffix == "backupProtectedItems":
                        vault_failures.add(sid.casefold())
                    continue
                coverage(vault_id, suffix, "Available", "All returned pages read.")
                if suffix == "backupProtectedItems":
                    items = values
                elif suffix == "backupPolicies":
                    policies = values
            try:
                replication = list(client.list_items(
                    vault_id + "/replicationProtectedItems",
                    params={"api-version": SITE_RECOVERY_API},
                ))
            except ArmError as error:
                coverage(vault_id, "ASR replicationProtectedItems", "Unavailable", str(error))
            else:
                coverage(vault_id, "ASR replicationProtectedItems", "Available",
                         "All returned pages read; source IDs are provider-specific and not always available.")
                for item in replication:
                    props = item.get("properties") or {}
                    provider = props.get("providerSpecificDetails") or {}
                    evidence["recovery_configuration"].append({
                        "kind": "site_recovery_item", "vault_id": vault_id,
                        "id": item.get("id", ""), "friendly_name": props.get("friendlyName", ""),
                        "source_id": provider.get("fabricObjectId", ""),
                        "protection_state": props.get("protectionState", ""),
                        "replication_health": props.get("replicationHealth", ""),
                        "policy_id": props.get("policyId", ""),
                    })
            policy_map = {p["id"].casefold(): p for p in policies or []}
            matching = []
            for item in items or []:
                props = item.get("properties") or {}
                source = str(props.get("sourceResourceId") or props.get("virtualMachineId") or "")
                policy_id = str(props.get("policyId") or "")
                description = (
                    policy_description(policy_map[policy_id.casefold()])
                    if policy_id.casefold() in policy_map else "Policy unavailable or not returned"
                )
                row = [
                    vault_id, source, props.get("friendlyName", ""),
                    props.get("protectionState", ""), policy_id, description,
                    props.get("lastBackupTime", ""), props.get("lastBackupStatus", ""),
                    props.get("lastRecoveryPoint", ""),
                ]
                if source.casefold() in protected or vault_scope in selected:
                    evidence["backups"].append(row)
                if source.casefold() in protected:
                    protected[source.casefold()].append(row)
                matching.append(row)
            # Jobs are vault-scoped: friendly VM names alone are not reliable resource IDs.
            if vault_scope in selected or any(row[1].casefold() in vms for row in matching):
                for job in jobs or []:
                    props = job.get("properties") or {}
                    evidence["backup_jobs"].append([
                        vault_id, job.get("id", ""), props.get("entityFriendlyName", ""),
                        props.get("operation", ""), props.get("status", ""),
                        props.get("startTime", ""), props.get("endTime", ""),
                    ])
                if vault_scope in selected:
                    returned_backups = [j for j in jobs or [] if (j.get("properties") or {}).get("operation") == "Backup"]
                    update = evidence["resource_updates"].setdefault(vault_id.casefold(), {})
                    backup_text = (
                        f"{len(items)} protected items returned. " if items is not None else "Protected items unavailable. "
                    ) + (
                        f"{len(returned_backups)} Backup jobs returned for requested window; see Backup jobs and Evidence coverage."
                        if jobs_state == "Available" else
                        f"Backup jobs {jobs_state.lower()}; {len(returned_backups)} observed, not a complete count."
                    )
                    update["usage_evidence"] = (update.get("usage_evidence", "") + " " + backup_text).strip()
                    update["last_activity"] = (
                        update.get("last_activity", "") +
                        " See per-item last backup/recovery point and vault-scoped jobs; not all history is guaranteed retained."
                    ).strip()
    for identifier, vm in vms.items():
        update = evidence["resource_updates"].setdefault(identifier, {})
        rows = protected[identifier]
        if rows:
            text = "\n".join(
                f"Vault: {row[0]}; protection state: {row[3]}; schedule/retention: {row[5]}; "
                f"last backup: {row[6]} ({row[7]}); last recovery point: {row[8]}"
                for row in rows
            )
            update["backup_evidence"] = text
            update["backup_records_present"] = "yes"
        else:
            update["backup_evidence"] = (
                "Backup coverage incomplete: one or more accessible-vault queries failed."
                if vm["subscription_id"].casefold() in vault_failures else
                "No matching VM protected items returned from accessible Recovery Services vaults in this subscription; this does not rule out other backup products or inaccessible vaults."
            )
    collect_data_protection(client, subscriptions, selected, resources, evidence, coverage, start, end)
    return evidence
