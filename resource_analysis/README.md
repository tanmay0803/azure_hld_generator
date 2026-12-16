# Resource-group assessment (standalone Cloud Shell package)

This tool creates an Excel review workbook from an RG list and a resource
inventory export. By default it is offline; `--collect-evidence` adds read-only
Azure activity and backup queries, while `--collect-dependencies` discovers
configured resource references and `--collect-usage` adds supported platform
metrics and service configuration using the local Azure CLI login. It never
modifies resources or determines that anything can be safely decommissioned
without human review.

## Fresh Cloud Shell run (clean ZIP)

This is a standalone Cloud Shell package, not a Docker image. Cloud Shell is
already a managed container and is not a normal Docker host. No Docker daemon,
image registry or Azure deployment is needed.

Upload `resource_analysis_cloud_shell.zip` to Cloud Shell **Bash** and extract it
into a **new folder**, not over the old upload:

```bash
workdir="resource_analysis_fresh_$(date +%Y%m%d_%H%M%S)"
unzip resource_analysis_cloud_shell.zip -d "$workdir"
cd "$workdir"
```

Review the resolved list before running and use a separate list for each client.
Treat the package and inputs as private; do not include previous inventories,
reports, review/error exports or local environments when sharing a ZIP.

The included `Azureresourcegroups 1.csv` is an Azure portal RG export. From
the extracted folder, run:

```bash
python3 resolve_resource_groups.py --input "Azureresourcegroups 1.csv" \
  --output client_resource_groups.resolved.csv
```

Inspect `client_resource_groups.resolved.review.csv`, correct unresolved rows or
permissions, and rerun with a new output name before proceeding. The resolver
does not overwrite existing outputs. When all intended groups are resolved:

```bash
python3 run_batches.py --groups client_resource_groups.resolved.csv
```

The portal links identify the subscription IDs; the resolver verifies names and
accessible resource groups. The included CSV contains customer data and should
only be shared with authorized recipients.

### Automatic batches and resume

For long runs, extract the package to a **mounted, persistent** `clouddrive`,
and run the resolver above before starting `run_batches.py`. It creates batches
of five RGs by default, then processes them sequentially:

```bash
python3 run_batches.py --groups client_resource_groups.resolved.csv
```

The command prints the run directory and an exact `--resume` command. After a
Cloud Shell interruption, return to the same extracted folder and use that
command, for example:

```bash
python3 run_batches.py --resume "batch_runs/run-EXAMPLE"
```

Completed batches are skipped only if their workbook and evidence JSON exist.
An interrupted or failed batch is run again from the beginning with new output
names; partial outputs are not overwritten. Collection errors stop the run;
fix the error before resuming. Each batch produces its own workbook and JSON
under its run directory; they are not merged. Inspect coverage warnings even
when a batch completes. Batch CSVs and reports contain customer information.

To choose smaller batches or a shorter window when creating a new run:

```bash
python3 run_batches.py --groups client_resource_groups.resolved.csv --batch-size 2 --days 90
```

Resume retains the original settings and validates the batch CSVs against their
manifest. For different groups or settings, start a new run. Do not edit batch
files or run the single-batch launcher concurrently in the same folder:
`resources.csv` and `resource_analysis_errors.csv` are replaced by each batch.
Automatic batching does **not** prevent Cloud Shell's inactivity timeout or
resume while Cloud Shell is offline; reopen Cloud Shell and run `--resume`.
One large RG may still take longer than a session.

The launcher:

1. Checks Python, Azure CLI, RG input and the existing Azure login.
2. Creates a local `.venv` and installs requirements if `openpyxl` is missing.
3. Runs inventory discovery, **replacing `resources.csv`**.
4. Stops if any RG was failed/skipped; inspect `resource_analysis_errors.csv`.
5. Collects activity, backups, configured dependencies and supported usage,
   writing timestamped Excel/JSON files into `reports/`.

Optional existing workspace logs and a shorter lookback:

```bash
bash run_cloud_shell.sh --days 30 --log-workspace '<workspace-customer-uuid>'
```

Do not use the fresh-run launcher to preserve a manually annotated inventory.
To reuse the existing CSV unchanged, run `analysis.py` directly as below.
Large collections can take a long time. Cloud Shell is interactive and can end
long-running non-interactive sessions; run smaller RG batches if needed. Store
the working folder in mounted `clouddrive` when persistence is needed, and
download both final output files before ending the session.

### Bash reports `set: pipefail: invalid option name`

This can happen if a Windows editor or an older ZIP saved shell scripts with
CRLF line endings. Repair the uploaded scripts in Cloud Shell Bash, then rerun:

```bash
sed -i 's/\r$//' run_cloud_shell.sh run_resource_analysis.sh
bash run_cloud_shell.sh
```

Distributed shell scripts must use UTF-8 without a BOM and Unix LF endings.
The source `.gitattributes` preserves LF endings for future Git checkouts.

### Backup pagination reports `InvalidURL` with a space in `$skiptoken`

Some Azure Data Protection responses return a `nextLink` with literal spaces
inside the opaque continuation token. The updated ARM client encodes those
spaces as `%20`, preserves existing percent escapes and follows the original
query without decoding/rebuilding the token. ARM host restrictions still apply.
Unexpected transport `InvalidURL` errors are reported as incomplete coverage;
successfully collected pages remain available.

Upload the latest ZIP to your Cloud Shell home directory. From the existing
working folder, replace only the two updated collectors, retaining your CSVs:

```bash
unzip -o ~/resource_analysis_cloud_shell.zip arm_client.py evidence.py
.venv/bin/python analysis.py \
  --groups resource_groups.resolved.csv --resources resources.csv \
  --collect-evidence --collect-dependencies --collect-usage --days 90 \
  --output "reports/resource_assessment_retry_$(date +%Y%m%d_%H%M%S).xlsx"
```

This reuses the inventory; do not rerun the fresh-run launcher just to update
evidence. These code updates do not resume a terminated in-memory collection.

## Setup

Upload this folder's Python files, requirements and resource-group CSV to
Azure Cloud Shell **Bash**. No HLD generator files are required. Run from
the uploaded folder:

```bash
python3 -m pip install --user -r requirements.txt
```

Use `resource_groups.resolved.csv` as the RG input for both assessment and the
resource-inventory script. If needed, generate it using the resolver below.
Populate `resources.csv` with the client's resource inventory export or run
`bash run_resource_analysis.sh` from this folder to collect it using the resolved
RG list. The inventory script overwrites `resources.csv` and its error CSV.
`--collect-evidence` enriches supplied resource activity and VM backup evidence, and
`--collect-dependencies` discovers configured resource references across the
selected subscriptions. Cloud Shell uses its existing Azure login; verify
`az account show` first.
The code only reads Azure, but requires appropriate read permissions.

```bash
python3 analysis.py --groups resource_groups.resolved.csv --resources resources.csv \
  --collect-evidence --collect-dependencies --collect-usage --days 90 \
  --output resource_assessment_client.xlsx
```

Download the XLSX from Cloud Shell after checking collection warnings. Keep
the companion evidence JSON private. Uploading only Python source is not
enough: the two populated input CSVs and Python dependency are required.

### Decommission assessment sheet

Each generated workbook includes **Decommission assessment**, with
Infrastructure area, Finding and Assessment columns followed by resource
identity, coverage, required validation and blank reviewer decision/approval
columns. It summarizes configured inbound/outbound references and VNet subnet
references, supplied or collected usage, activity and recovery evidence, and
migration status. Full details remain in the evidence sheets. Network
references include configuration, not proof of traffic or an active workload.

Use the collection flags shown above for a deeper review. Coverage varies by
resource type, permission, scope and time window; missing references or
zero/missing metrics do not establish that a resource is unused. Validate
external dependencies, seasonal use, owners, recovery/retention, migration,
rollback and approvals before making a decommission decision. The tool does
not approve or perform decommissioning. Regenerate a new workbook after
updating the script; existing Excel files are not changed in place.

## Input 1: resource groups

Both scripts use `resource_groups.resolved.csv`
by default; they do not fall back to unresolved group files.
The assessment's `--groups` option remains available for an explicit override.
Each resolved row needs:

| Column | Meaning |
|---|---|
| `subscription_id` | Azure subscription UUID, not its display name. |
| `resource_group` | Resource group name. |

The same RG name can exist in different subscriptions. The pair identifies
the scope. Duplicate pairs and placeholder values are rejected.

### Find missing subscription UUIDs

After `az login` (or using Cloud Shell's existing login), run:

```bash
python3 resolve_resource_groups.py --input "Azureresourcegroups 1.csv" \
  --output resource_groups.resolved.csv
```

The standalone script uses only Python's standard library and read-only Azure
CLI commands. It refreshes the accessible subscription list and lists RGs using
explicit subscription IDs; it does not change the default subscription. It
accepts the current mixed input: `subscription_id,resource_group` CSV rows
(UUID may be blank) and tab-separated `RG name<TAB>subscription display name`
rows, and Azure portal RG CSV exports with `NAME`, `SUBSCRIPTION` and
`RESOURCE LINK` columns. Display names are matched exactly, ignoring case. Existing UUIDs are
verified, not replaced with guesses.

The new output has the two columns expected by analysis; duplicate
subscription/RG pairs are emitted once. The companion `.review.csv` contains
every input row, ambiguity/not-found statuses, candidate UUIDs, and subscription
query failures. Only unambiguous verified pairs go into the resolved CSV.
Unresolved rows or unavailable subscriptions produce a nonzero exit code;
review and fix those before using the output. Neither input nor existing
outputs are overwritten. Only subscriptions/RGs visible to the current login
can be discovered; log in to the required tenant if results are missing.

Use the resolved file for assessment:

```bash
python3 analysis.py --groups resource_groups.resolved.csv --resources resources.csv \
  --collect-dependencies --output resource_assessment_resolved.xlsx
```

## Input 2: resource inventory

Generate `resources.csv` using the inventory script, or supply your own CSV
with one row per resource. These columns are required:
`subscription_id`, `resource_group`, `resource_name`,
`resource_type`. Other supported columns are:

| Column | Meaning |
|---|---|
| `resource_id` | Full Azure resource ID, if available. Its subscription and RG must match the row. |
| `owner` | Owner candidate from the export; it is not automatically verified. |
| `tags` | JSON object with string values, for example `{"Owner":"Team A","ApplicationOwner":"Team B"}`. CSV quoting is required; Excel can handle this when saving CSV. |
| `migration_status` | A supplied status such as `In progress`, `Pending` or `Completed`. It is not independently verified. |
| `dependency_notes` | Known dependencies from the supplied evidence. |
| `review_notes` | Other observations from the supplied evidence. |
| `what_it_does` | Supplied description of the resource's purpose. |
| `usage_evidence` | Supplied usage or dependency evidence, including source and observation period where known. |
| `last_activity` | Supplied last-activity observation, including date and source where known. |
| `backup_evidence` | Optional supplied backup evidence; retained alongside live evidence. |
| `confirmed_owner`, `owner_confirmation`, `business_purpose` | Human-supplied owner confirmation, its evidence reference and the business purpose. Not inferred from activity actors. |
| `migration_approval`, `rollback_status` | Human-supplied cutover sign-off and rollback requirements. |
| `retention_approval`, `dependency_approval`, `change_approval` | Reviewed retention/dependency/change decisions and evidence references. Text in these columns is not independently verified. |
| `recovery_requirements`, `restore_test_evidence` | Agreed recovery objectives (RPO/RTO), retention/legal obligations and links/dates/results of verified restore tests. |
| `business_cycle_review`, `external_dependency_review` | Seasonal/standby use confirmation and external consumer/DNS review evidence. |

CSV and `.xlsx` inputs are supported. For Excel files, the active worksheet is
read; formulas are rejected, so export their values instead. Common headers
such as `Subscription ID`, `Resource group`, `Name`, `Type` and `Resource ID`
are accepted. Other export layouts may need column renaming once the actual
files are available.

The inventory needs to contain resource rows, not just RG names. Rows outside
the selected subscription/RG pairs are excluded. The tool flags selected RGs
with no matching resources; it cannot tell whether they are empty or missing
from an incomplete export.

## Run

```powershell
& '..\.venv\Scripts\python.exe' .\analysis.py
```

Or specify input files and a new output name:

```powershell
& '..\.venv\Scripts\python.exe' .\analysis.py `
  --groups .\resource_groups.resolved.csv `
  --resources 'C:\path\to\inventory.xlsx' `
  --output 'C:\path\to\assessment.xlsx'
```

The default output is `resource_assessment.xlsx` in this folder. Existing
output files are not overwritten. Use a new filename or move the previous
report after reviewing it.

The default working CSVs and report are Git-ignored. Files supplied under
other names or locations may not be ignored. Git-ignore is not encryption or
access control.

## What the workbook means

- **RG summary** follows the requested layout: `RG`, `What it does`,
  `Usage evidence` and `Last activity`. A fifth `Subscription ID` column
  distinguishes identical RG names across subscriptions. The descriptions,
  usage and activity come from supplied resource rows; if no purpose is
  provided, the resource type is shown without claiming its actual purpose.
  Missing evidence is explicitly labeled, not treated as inactivity. If an
  aggregate exceeds Excel's cell text limit, the summary points to the
  per-resource details in **Resource assessment** instead of truncating them.
- **Resource assessment** lists each matched resource, owner candidates,
  evidence sources, migration and dependency notes, and conservative triage.
  Three reviewer columns are left blank for the final owner and decision.
- **RG metrics** shows counts and warns about missing scope coverage.
- **Read me** describes the limitations and review requirements.

Owner candidates come only from the provided owner column and recognized
owner-related tags. Multiple candidates may indicate shared ownership or
conflicting data; confirmation is required.

Network, monitoring and backup/recovery types, and resources explicitly marked
with a recognized incomplete migration status, are flagged for migration or
dependency review. Other resources are marked `Needs investigation`. These
are type-based precautions, not proof of actual dependencies or migration
state. The program **never marks a resource safe for immediate
decommissioning**.

Before deciding, verify actual usage, owner, migration cutover, shared
dependencies, backup/retention obligations and approved change procedures.
The inventory export can contain sensitive customer information; store the
input and output securely and share only with authorized people.

## Collect resource activity and backup evidence

With an existing `az login`, and exported resource IDs:

```powershell
& '..\.venv\Scripts\python.exe' .\analysis.py `
  --groups .\resource_groups.resolved.csv `
  --resources .\resources.csv `
  --collect-evidence --days 90 `
  --output .\resource_assessment_with_evidence.xlsx
```

## Discover configured dependencies

Use `--collect-dependencies` to query Azure Resource Graph read-only for the
subscriptions present in the resource-group input. The query scans resources
across those subscriptions (including other resource groups) and records
configured ARM resource-ID references and parent/child containment. Where
Azure returns them, references include network-interface, subnet, NSG, route,
private-link, App Service plan, and virtual-network peering relationships.
The existing assessment sheets and columns stay the same; **Dependencies** and
**Dependency coverage** sheets are added, and matching inventory resources
receive relationship counts in the existing **Dependency notes** column.

The Azure login needs permission to query Azure Resource Graph and see the
resources in each selected subscription. Check **Dependency coverage** for
subscription-level query errors and returned counts. This is configured
relationship discovery, not observed network traffic, and cannot guarantee
every application-level dependency. Relationships outside the selected
subscriptions, inaccessible or unindexed resources, and service-specific
references Azure does not return may be missing. Runtime connection analysis
requires separately enabled and accessible diagnostic or flow logs.
Resource Graph continuation tokens are followed across pages; completeness
checks compare the cumulative rows retrieved with the reported total, not
the final page's count. Missing continuation tokens with incomplete results
remain explicit coverage errors.

The same flags work with `python analysis.py` in Git Bash. Live evidence uses
the local [arm_client.py](arm_client.py); this folder is self-contained.

The requested "three months" is implemented as a rolling **90-day UTC window**,
because Azure Activity Log is normally retained for 90 days. It is not an
exact calendar-month range. Older evidence requires previously configured
log exports/retention and is not collected by this implementation.

Additional workbook sheets:

- **Resource activity:** management events for inventoried resource IDs across all
  types; events on child IDs are assigned to the closest inventoried parent.
  **VM activity** preserves the VM-specific view. Event time, caller, caller
  classification, operation, status and IDs are shown. Pagination is followed.
  Human-user classification requires token claims; automation without enough
  claims is `Unknown`. An event actor is not automatically the resource owner.
- **Backup items:** Recovery Services protected items, protection state,
  configured policy schedule and retention (including returned daily/weekly/
  hourly policy structures), last backup status/time and recovery point.
- **Backup jobs:** returned jobs with entity name, operation, status and times.
  These are vault-scoped; names are not treated as unique VM identifiers.
- **Evidence coverage:** requested window, query availability and limitations.
- **Recovery configuration:** allowlisted Data Protection vault, instance,
  policy and job records, Recovery Services vault soft-delete/immutability
  configuration and ASR replication items. Item IDs and source IDs
  remain separate; not all ASR providers expose a directly matchable VM ID.

Accessible Recovery Services vaults are searched across the selected
subscriptions, even outside the selected RGs, to find VM backup records. Items
are included when they protect a selected VM or belong to a selected vault.
Policy queries and job-history queries may fail independently; these failures
are shown explicitly. The query window is not proof of full historical
retention. A companion `.evidence.json` snapshot preserves evidence, not tokens.
Input CSVs are not changed.

Data Protection vaults are also searched in the selected subscriptions;
returned instances include policy schedule/retention and jobs when accessible.
Job records are filtered locally to the requested UTC window; missing/invalid
start times are omitted with partial coverage. Recovery Services job queries
use the Azure CLI-compatible UTC filter format `YYYY-MM-DD hh:mm:ss AM/PM`
in at-most-seven-day windows, follow pagination and dedupe nonempty job IDs.
ISO-8601 timestamps remain in the report, not this API's date filter.
API acceptance has not been live-validated in the client environment.
A failed chunk remains partial/unavailable, never
"no jobs". ASR discovery attempts current replication state, not failover history.

If every Recovery Services `backupJobs` window returns HTTP 400, an older
collector may be sending ISO timestamps in this legacy date filter. Replace
`evidence.py` with the updated version from this package. The format now matches
[the official Azure CLI helper](https://github.com/Azure/azure-cli/blob/dev/src/azure-cli/azure/cli/command_modules/backup/custom_help.py)
and [Backup Jobs REST examples](https://learn.microsoft.com/en-us/rest/api/backup/backup-jobs/list?view=rest-backup-2025-08-01).
Do not treat rejected queries as absence of backups or change permissions to
work around an invalid filter. Existing CSV inventory can be reused by running
`analysis.py` directly with a new output name; rerunning the fresh launcher is
not necessary just to refresh evidence.

**Limits:** Activity Log shows management actions, not SSH/RDP guest logins or
application usage. Absence of user actions does not prove the VM is idle.
Configured backup frequency is not actual successful frequency: compare policy
with jobs/recovery points. Missing backup results do not exclude inaccessible
vaults, subscriptions outside the input scope, third-party products or
service-native backups unless their corresponding checks are enabled.
Recent user events or existing backup records trigger additional dependency review, not
automatic owner assignment or deletion.

Do not weaken customer permissions or policies to obtain evidence.

## Platform usage and service configuration

Add `--collect-usage` to collect supported platform metrics and current service
configuration. Use the updated Python files together (including `usage.py`);
uploading only the changed entry-point file is not enough.

```bash
python3 -m pip install --user -r requirements.txt
python3 analysis.py \
  --groups resource_groups.resolved.csv \
  --resources resources.csv \
  --collect-evidence --collect-dependencies --collect-usage \
  --days 90 \
  --output "resource_assessment_full_$(date +%Y%m%d_%H%M%S).xlsx"
```

This enriches existing inventory; use `bash run_resource_analysis.sh` first
if it needs refreshing, after reviewing its overwrite behavior. The collector
does not modify the source CSVs or enable Azure logging/agents. Large inventories
can require many requests and take considerable time. ARM throttling and
transient HTTP server errors receive bounded retries; permission failures remain
explicit coverage gaps.

The login needs read access to selected resources, Monitor metrics, Resource
Graph and relevant recovery services. Existing workspace logs additionally need
permission to query the relevant workspace/tables. App backup configuration uses
the documented **read-only POST** `/config/backup/list` operation; a basic Reader
role may not allow that list action. Access failures are reported, not bypassed.
No roles, diagnostic settings, agents or retention settings are changed.

### Measurements collected

| Resource | Evidence attempted |
|---|---|
| VM | CPU, network and disk bytes where advertised; current power/agent state. Management events remain in the separate VM activity sheet. |
| App Service / Functions / slots | Requests, bytes, executions and errors where advertised; hosting state/plan linkage, deployment slots, native backup history and configured schedule. |
| App Service plans | CPU, memory and HTTP queue metrics where advertised; consumer references via dependency discovery. |
| Azure SQL databases / elastic pools | CPU, I/O, sessions/connections where advertised; database short-/long-term retention configuration and replication links. Not direct database or Query Store access. |
| Storage accounts | Account and blob/file service transactions/bytes/capacity where advertised; versioning/soft-delete/restore and container legal-hold/immutability indicators, lifecycle configuration. Blob contents and file data are not read. |
| Application Gateway, load balancer, Azure Firewall, VPN gateway, Front Door profile | Selected request, connection, byte or throughput metrics where advertised; network ARM-ID references/state and existing diagnostic destinations. Not packet capture or effective-route validation. |
| Alerts / action groups | Selected-RG metric, activity-log, scheduled-query and smart-detector rules and selected-RG action groups: scope, enabled state and email notification contacts where returned. No alert firing history. |
| Application Insights / Log Analytics | Selected advertised metrics; workspace linkage, sampling and retention settings where available. Missing or unsupported metrics are not zero values. |
| Other resource types | Explicit metric-profile gap plus attempted existing diagnostic-destination discovery. They are not labeled idle or safe to remove. |

The **Resource type coverage** sheet counts inventoried resources by type and
shows whether a metric profile exists and whether any metric data was returned.
The inventory is limited to resources returned by Azure CLI; child and extension
resources may be missing. See resource-level assessment, dependency and
coverage sheets for evidence and gaps. Configured references do not prove traffic.

The **Alert contacts** sheet shows exact or broader-scope potential matches,
rule and action-group enabled states, and returned email addresses. Matching
scope does not prove that the rule condition applies or fired. Recipients are
notification contacts, **not verified owners**. Alert rules and action groups
are queried only when inventoried in selected RGs; referenced action groups
outside those RGs are not queried and their recipients are unknown. Missing or
failed reads appear in usage coverage; other alert types are not mapped.
Email addresses are included in both the workbook and private evidence JSON;
secure and share these files only with authorized recipients. Webhook URLs and
arbitrary action-group configuration are not included by this collector.

Metric names/aggregations are checked against the resource's metric definitions.
Queries use seven-day chunks with requested hourly buckets; the service's returned
interval is recorded. **No data**, **Not advertised**, **Partial**, **Unavailable**
and populated zero values remain distinct. Summaries contain populated/zero/
nonzero bucket counts, totals or range/mean, and latest populated/nonzero bucket
times. Averages are unweighted across returned buckets, not statistical percentiles.
No automatic idle threshold or deletion score is used. Even a capacity metric
can be nonzero without traffic.

Only allowlisted configuration fields are saved. App settings, connection
strings, keys and App Service backup storage SAS URLs are not exported.
Configuration is current, not a 90-day configuration history. Policy schedules
describe intent; backup job results are separate evidence.

### Optional existing log evidence

Supply one or more **workspace customer UUIDs**, not ARM resource IDs:

```bash
python3 analysis.py --groups resource_groups.resolved.csv --resources resources.csv \
  --collect-evidence --collect-dependencies --collect-usage --days 90 \
  --log-workspace '<workspace-customer-uuid>' \
  --output resource_assessment_with_logs.xlsx
```

This uses `az monitor log-analytics query` against existing `AppRequests`,
`AppDependencies`, `AppServiceHTTPLogs`, `AGWAccessLogs`,
`AzureNetworkAnalytics_CL`, `SecurityEvent`, `Syslog` and `AzureDiagnostics`
tables, summarizing event counts/latest event by exact selected `_ResourceId`.
It does **not** export message bodies or query text, nor enable collection.
Some tables will be absent or access-controlled; every failed query is a
coverage gap. Tables using other resource-ID mappings can be missed. Legacy/
custom telemetry tables are not queried automatically. Very large ID filters
are rejected with a coverage note; split the RG list into smaller runs.
Workspace queries can incur Azure query charges depending on the table/plan.

These are event-count summaries, **not** proof of successful logins, request
success, specific application consumers, or a full traffic-flow analysis.
Application Insights dependency targets, guest login event interpretation,
SQL Query Store, raw storage/flow-log files and alert firing history still
require service-specific review. Read permissions cannot create evidence that
was never collected or was already expired.

### New output and human decision gates

- **Usage metrics:** scoped metric values, aggregation, observation window and
  populated/nonzero counts.
- **Service configuration:** allowlisted current configuration and named
  network references.
- **Usage coverage:** supported/failed/missing checks and explicit human
  verification requirements.
- **Existing log evidence:** optional workspace event counts, not inferred
  business use.
- **Decision checklist:** confirmed owner/purpose, migration and rollback,
  retention, dependencies and change approvals from optional CSV columns,
  recovery objectives/restore tests, seasonal use and external consumers,
  with missing fields identified in text.

With `--collect-usage`, the RG summary also includes recommendation, remarks,
dependency notes and backup/retention evidence. Green means **precautionary
hold for review**, not proven live business use; grey means insufficient
evidence. Low/missing metrics do not automatically produce a yellow deletion
candidate. Named configured consumers are in the Dependencies sheet.

Existing sheets/columns are preserved. Live metric evidence is appended to
exported usage notes rather than overwriting them. Nonzero metrics and
configured references trigger review, not owner inference. No response,
quiet metrics, or completed migration text alone authorizes deletion. Review
external consumers, standby/seasonal use, recovery objectives and stakeholder
approval outside the tool.

## Tests

```powershell
& '..\.venv\Scripts\python.exe' -m unittest discover -s tests
```
