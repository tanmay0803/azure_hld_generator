# azlldgenerator: Illustrated Technical and User Manual

This manual explains the generator in this folder: what it does, how information
flows through it, how the diagrams are made, and where to improve it.

For client-facing setup and run instructions, see
[CLIENT_RUN_GUIDE.md](CLIENT_RUN_GUIDE.md).

## 1. What the generator does

The generator collects Azure resource inventory and creates an as-is LLD
report. It can either collect a new inventory from Azure or reuse an existing
JSON inventory.

The report combines:

1. **Observed information:** tables and diagrams based on data collected in the
   inventory, subject to permissions and collection limitations.
2. **Proposed information:** generic, prewritten design guidance and reference
   diagrams. These are examples to review, not proof of what is deployed.
3. **Optional model output:** experimental local Ollama VNet summaries and a
   separate, optional Foundry conceptual illustration. Offline reuse disables both.

The local diagram renderer does not use Copilot or an AI model. Python draws
boxes, text, lines and official Azure icons into PNG images and embeds them in
the Word document.

> **Important:** This is a report generator, not an infrastructure deployment
> tool. A generated recommendation or diagram does not create, change, secure,
> or verify an Azure resource.

## 2. System architecture

![azlldgenerator components and data flow](images/generator-architecture.svg)

The diagram distinguishes the optional AI integrations from the deterministic
generation path. A fresh discovery run needs Azure access; a reuse run reads
local files. Both feed the same report-building pipeline.

| Component | Responsibility |
|---|---|
| [app/cli.py](../app/cli.py) | Parse arguments, select subscriptions, validate input and launch Bash. |
| [generate_evidences.sh](../generate_evidences.sh) | Orchestrate configuration, discovery, inventory processing and Word creation. It contains embedded Python. |
| [app/discovery](../app/discovery) | ARM client and helpers for subscriptions, tenants and management-group hierarchy. |
| [app/diagrams.py](../app/diagrams.py) | Build evidence-based management-group and network diagrams. Also contains some unused diagram utilities. |
| [app/reference_diagrams.py](../app/reference_diagrams.py) | Define and draw the standard proposed Azure designs. |
| [app/azure_icons.py](../app/azure_icons.py) | Load and convert bundled Azure SVG icons for local drawing. |
| [app/ollama_enrichment.py](../app/ollama_enrichment.py) | Optional local Gemma VNet summaries with associated-resource context. |
| [assets/azure_icons](../assets/azure_icons) | Official Microsoft Azure SVG icons and their usage notes. |
| [template_lld.docx](../template_lld.docx) | Word template used as the formatting baseline. |
| `temp` | Runtime inventory, intermediate diagrams and generated reports. It is Git-ignored, not a secure data vault. |
| [tests](../tests) | Automated checks for the CLI, ARM client, discovery and generator behavior. |

### Technologies

| Technology | Purpose |
|---|---|
| Python | Selection, discovery helpers, inventory processing and rendering. |
| Bash | Main orchestration script; Git Bash can provide it on Windows. |
| Azure CLI / Azure Resource Graph / ARM | Fresh, read-oriented discovery and scope information. |
| `python-docx` | Read the Word template and add text, tables and pictures. |
| Pillow | Draw diagram canvases, boxes, labels and connectors. |
| `resvg-py` | Convert bundled SVG icons into raster images for Pillow. |
| Optional AI integrations | Local Ollama review is opt-in. Foundry image generation is separate and disabled by the Python CLI. |

The installed versions should satisfy [requirements.txt](../requirements.txt).
There is currently no web frontend, hosted API, customer login, job queue or
container deployment in this generator.

## 3. End-to-end flow

```mermaid
flowchart TD
    A[User starts Python CLI] --> B{Mode}
    B -->|Fresh| C[Get Azure CLI token and list visible subscriptions]
    B -->|Reuse| D[Read saved inventory and subscription list]
    C --> E[Select all visible or requested subscriptions]
    D --> E
    E --> F[Validate template and output path]
    F --> G[Start Bash script]
    G --> H{Fresh or reuse?}
    H -->|Fresh| I[Query Azure and save inventory and hierarchy evidence]
    H -->|Reuse| J[Read existing inventory and saved hierarchy evidence]
    I --> K[Process inventory and classify VM metadata]
    J --> K
    K --> L[Generate local PNG diagrams]
    L --> M[Add report text, tables and images to Word template]
    M --> N[Save DOCX in temp]
```

In a fresh run through `app.cli`, Azure access is required. AI enrichment is
disabled unless explicitly enabled, and image generation is disabled. Reuse
skips model calls, live Azure discovery and Application Insights telemetry.

## 4. Files and data

### Runtime files

| File | Meaning |
|---|---|
| `temp/inventory.json` | Preferred inventory source for reuse; contains subscriptions and their collected resources. |
| `temp/resources.json` | Alternative inventory source if `inventory.json` is absent. |
| `temp/discovery.json` | Hierarchy/discovery snapshot. Offline reuse relies on hierarchy evidence inside the selected inventory, not on a stale external snapshot. |
| `temp/*.png` | Generated diagrams associated with a report. |
| `temp/*.docx` | Generated Word reports. |

Inventory is structured approximately as follows. Field and resource-category
availability varies with collection and permissions:

```json
{
  "generated_utc": "example timestamp",
  "management_group_id": "example-management-group",
  "discovery_scope": {},
  "management_group_hierarchy": {},
  "subscriptions": [
    {
      "subscription_id": "00000000-0000-0000-0000-000000000000",
      "display_name": "example-subscription",
      "state": "Enabled",
      "inventory": {
        "vnets": [],
        "vms": []
      }
    }
  ]
}
```

This is an explanatory sketch, not a complete import schema or a usable
customer inventory. Reuse validates subscription identities, but it does not
prove that every resource category is complete or that the data is current.

**Treat inventory and reports as sensitive.** They can contain customer resource
names, configuration and metadata. Git-ignore only prevents ordinary Git
tracking; it does not encrypt, redact or restrict access to these files.

### Configuration

The Bash script can source a `.env` file and reads environment settings for
discovery and optional integrations. Treat that file as **trusted executable
Bash configuration**, not as a safe data-only document. Do not copy its
credentials into documentation or share them with customers.

The CLI enables local model enrichment only with `--enable-ai-enrichment`;
offline reuse always disables model calls, Azure discovery and telemetry.
Invalid VNet model summaries are retried up to three times; if validation
still fails, report generation stops with the VNet position and error reason.
Infrastructure Hardening includes a Pillow-generated Azure Update Manager
evidence summary and tables for Azure VMs and Arc-enabled servers: assessments,
latest retained installations, in-guest maintenance configurations and
assignments. Azure Resource Graph permissions are required; unavailable sources
are reported separately from empty results. Successful queries may still be
partial based on the discovery identity's access. The query timestamp is
recorded; portal results may differ as data changes. The latest assessment history is
retained for up to 7 days and installation history for up to 30 days. Dynamic
scope membership is not evaluated, and no patch-compliance claim is made.
Offline reuse reports the saved data only; older inventory files without these
fields show the evidence as unavailable.
Direct script runs default `MODEL_ENRICHMENT_ENABLED` and
`FOUNDRY_IMAGE_GENERATION_ENABLED` to `0`; trusted environment-file settings
may override them. The script sources `ENV_FILE` (default: `.env` in the
current working directory), so treat it as trusted executable Bash configuration.

## 5. Running the generator

### Prerequisites

- Python with the packages in [requirements.txt](../requirements.txt).
- Bash available on `PATH`; on Windows use Git Bash, not an unconfigured WSL
  `bash` shim.
- The Word template and bundled icons.
- For **fresh discovery only**: Azure CLI, a signed-in identity with sufficient
  read access, network access to Azure and the Resource Graph capability.
- For **reuse**: an existing compatible inventory JSON.

Example setup from PowerShell, from the `hld_generator` folder, using this
repository's `.venv`:

```powershell
Set-Location 'D:\projects_tim0803\hld_generator'
& '..\.venv\Scripts\python.exe' -m pip install -r requirements.txt
```

This installs packages from configured package sources; do it only in an
environment where that network access and package installation are allowed.
On Windows, the CLI also needs `bash` on `PATH` (for example, Git Bash). It
starts `generate_evidences.sh` itself, so run the commands below from
PowerShell; do not run them from a Python REPL.

### Recommended entry point

Use the Python CLI from the `hld_generator` directory. To see the current
options:

```powershell
& '..\.venv\Scripts\python.exe' -m app.cli --help
```

For fresh discovery, first confirm the Azure CLI account and the subscriptions
visible to it:

```powershell
az login
az account show
& '..\.venv\Scripts\python.exe' -m app.cli --list
```

Then run the generator for a management group:

```powershell
& '..\.venv\Scripts\python.exe' -m app.cli --management-group '<management-group-id>'
```

The CLI inventories all subscriptions visible to the signed-in identity by
default; `--management-group` selects the hierarchy to query and does not
restrict subscription scope. To inventory only chosen visible subscriptions,
repeat `--subscription '<subscription-id>'` for each one. The CLI writes a
timestamped DOCX under `temp` by default. `--output 'Customer_LLD.docx'` sets a
different filename there; it must not already exist.

For an offline run, use `--reuse-inventory` as described below. This reads
`temp\inventory.json`, or `temp\resources.json` if the preferred file is
absent, and does not require Azure login. The Python CLI is the recommended
entry point because it validates scope and paths before invoking the Bash
generator.

### Azure Cloud Shell with an uploaded ZIP

In Azure Portal, open **Cloud Shell** in Bash mode and upload `azlldgenerator.zip`
using **Manage files > Upload**. The ZIP should contain a top-level
`hld_generator/` directory. From the Cloud Shell prompt, run:

```bash
cd ~
unzip -o azlldgenerator.zip
cd ~/hld_generator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
az account show --output table
python -m app.cli --list
```

Cloud Shell normally has an Azure CLI sign-in already. If `az account show`
fails, sign in with `az login` and confirm the intended tenant and account
before continuing.

Run for the intended management group and explicitly select the customer
subscription(s):

```bash
python -m app.cli \
  --management-group '<management-group-id>' \
  --subscription '<subscription-id>'
```

Repeat `--subscription '<subscription-id>'` for each additional subscription.
Important: `--management-group` selects the hierarchy to query; it does **not**
limit inventory to subscriptions under that group. If you omit every
`--subscription`, the generator inventories all subscriptions visible to the
Cloud Shell identity. The identity needs read access to selected subscriptions;
management-group read permission is needed to include the hierarchy evidence.

The generated report and supporting files are saved in
`~/hld_generator/temp/`. Find your home directory and the report with:

```bash
echo "$HOME"
ls -lt "$HOME/hld_generator/temp/"*.docx
```

Download it through **Manage files > Download**, entering the fully qualified
Linux path (for example, `/home/<your-user>/hld_generator/temp/<report>.docx`).
Replace `<your-user>` with the value printed by `echo "$HOME"` and `<report>`
with the actual filename from the listing; do not enter the `~` form in the
download dialog. Keep the Cloud Shell session in `~/hld_generator` when running the
CLI so it can find the template, icons and optional `.env` file.

### Reuse an existing inventory

Place the customer's inventory in `temp\inventory.json`, or use
`temp\resources.json` only if `inventory.json` is absent. Preserve backups
before replacing existing files. When both exist, **inventory.json wins**.

```powershell
Set-Location 'D:\projects_tim0803\hld_generator'
& '..\.venv\Scripts\python.exe' -m app.cli --reuse-inventory
```

No Azure login is needed. If the inventory has no management-group context,
also pass `--management-group <management-group-id>`. An explicitly supplied
group does not override a group already recorded in the inventory.

To include only selected subscriptions, repeat the flag:

```powershell
& '..\.venv\Scripts\python.exe' -m app.cli --reuse-inventory `
  --subscription '<subscription-id-1>' `
  --subscription '<subscription-id-2>'
```

The selected IDs must be present in the imported inventory. The JSON files are
not rewritten during reuse. Use `--output 'Customer_LLD.docx'` to set the
filename inside `temp`; existing output files are rejected.

> Reuse is an offline **report-generation** mode, not a data refresh. Replacing
> or editing Azure resources will not update an old inventory automatically.

### Fresh Azure discovery

After confirming the intended Azure CLI tenant/account and appropriate
permissions, for example:

```powershell
az login
& '..\.venv\Scripts\python.exe' -m app.cli --list
& '..\.venv\Scripts\python.exe' -m app.cli --management-group '<management-group-id>'
```

The Python CLI uses account-visible subscriptions by default. The supplied
management group identifies the hierarchy to query; **it does not filter the
subscription scope**. Pass `--subscription` one or more times to select a
subset. Verify the list before collection.

Fresh discovery writes inventory files in `temp`; protect or back up an
existing customer's files before a new run. Missing Azure permissions can lead
to unavailable hierarchy or incomplete resource categories.

### Expected output

The terminal shows the run's progress and errors. A timestamped `.docx` and
local PNG diagrams are saved in `temp`. Open the report in Word and check both
the current-state evidence and the separately marked proposed designs.

## 6. How fresh discovery works

```mermaid
flowchart TD
    A[Azure CLI identity] --> B[ARM token and visible subscriptions]
    B --> C[CLI validates selected subscriptions]
    C --> D[Bash checks prerequisites and authentication]
    D --> E[Query requested management-group hierarchy separately]
    D --> F[Collect resource categories per selected subscription]
    F --> G[Resource Graph queries with paging and validation]
    F --> H[Azure CLI queries and fallbacks]
    E --> I[Hierarchy evidence: available or unavailable]
    G --> J[Build subscription inventory]
    H --> J
    I --> K[Save inventory and discovery metadata]
    J --> K
```

The exact collectors differ by resource type. They cover resource groups,
networking, compute, security, monitoring, data and other categories present
in the script. The collector uses paging for applicable Resource Graph queries
and checks returned subscription and resource types where configured.

Some individual collection failures warn and allow the run to continue or use
fallbacks; this means an empty table is **not always proof of absence**. Check
terminal warnings, permissions and the JSON before drawing conclusions. A
management-group read failure can be recorded as unavailable rather than
inventing a hierarchy.

### Management-group scope

- The CLI's fresh mode inventories subscriptions visible to the signed-in
  identity, unless explicitly filtered.
- Hierarchy discovery is a separate read for the requested group.
- An inventory subscription is not automatically placed under that group.
- A hierarchy diagram is drawn only when suitable hierarchy evidence is
  available. Missing access must not be interpreted as an empty hierarchy.

The Bash script also has a management-group-oriented discovery path and
fallback behavior when invoked directly. The recommended Python CLI invokes
the account-visible path described above.

## 7. Offline reuse flow

```mermaid
flowchart TD
    A[Start with --reuse-inventory] --> B{inventory.json exists?}
    B -->|Yes| C[Read inventory.json]
    B -->|No| D{resources.json exists?}
    D -->|Yes| E[Read resources.json]
    D -->|No| F[Stop: no inventory]
    C --> G[Validate subscription list and select scope]
    E --> G
    G --> H[Use recorded management-group context and hierarchy evidence]
    H --> I[Generate diagrams and report locally]
    I --> J[Save DOCX and PNGs; leave imported JSON unchanged]
```

If `inventory.json` exists but is malformed, the CLI reports the error; it
does not silently fall back to `resources.json`. Reuse cannot establish
whether the saved inventory still reflects Azure.

## 8. How diagrams are produced

### 8.1 Proposed reference diagrams

The renderer stores predefined nodes, icons, positions and connections in
[reference_diagrams.py](../app/reference_diagrams.py). It does not choose an
architecture by reasoning over the customer inventory.

The current proposed designs are:

1. Subscription and landing-zone design.
2. Governance and guardrails.
3. Hub-and-spoke network.
4. Compute and hosting choices.
5. Application and data architecture.
6. Identity and security.
7. Backup and disaster recovery.
8. Monitoring and operations.

For example, the following image is produced by the same local hub-and-spoke
renderer used by the report. It is a **generic proposed example**, not a
customer environment:

![Example proposed hub-and-spoke reference design](images/example.standard-network.png)

Real requirements, workload placement, routing and security controls must be
reviewed before using such a pattern.

### 8.2 Actual network diagram

`network_topology()` in [diagrams.py](../app/diagrams.py) reads collected
virtual networks, peering records and supported subnet/resource references:

```mermaid
flowchart LR
    A[Inventory VNets] --> B[Create VNet nodes]
    C[Peering records] --> D[Create and deduplicate links]
    E[Subnet and resource references] --> F[Attach counts and badges]
    B --> G[Arrange views into pages]
    D --> G
    F --> G
    G --> H[Pillow draws PNGs with Azure icons]
    H --> I[Insert centered images into Word]
```

The diagram can show counts of subnets, network interfaces, NSGs and route
tables, and badges for collected private endpoints, firewalls and Bastion
hosts where references allow association. A remote VNet not in inventory is
marked as outside the collected scope.

- Peering lines are collected records, **not evidence of effective traffic
  flow or routing**.
- The code does not infer a hub or spoke role from a name or connection count.
- Missing connections are not invented. Names are shortened and IP-like text is
  omitted from these diagrams.
- `S1`, `S2`, and so on correspond to the report's subscription-table order.

### 8.3 Actual management-group diagram

`render_management_hierarchy()` draws saved or freshly collected parent-child
relationships. Large trees are split into multiple images. If hierarchy
evidence is unavailable, the report explains the limitation instead of
drawing a guessed tree.

### 8.4 Azure icons and Word placement

The SVG source files are bundled under `assets/azure_icons`. The icon loader
converts them locally with `resvg-py` and Pillow; see
[source and usage notes](../assets/azure_icons/SOURCE_AND_USAGE.txt).
The Word helper `add_diagram()` places generated images in centered
paragraphs. This does not change pre-existing floating template logos.

An optional Foundry conceptual image, when enabled and successfully generated,
is separate from these deterministic diagrams and is labeled as an
illustration—not as deployed-state evidence.

## 9. How the Word report is assembled

The main Bash script starts embedded Python to load the Word template and
inventory. It adds sections, headings, paragraphs, tables and diagrams, then
saves a new DOCX.

```mermaid
flowchart LR
    A[Word template] --> D[Report builder]
    B[Inventory and hierarchy evidence] --> D
    C[Reference and observed PNGs] --> D
    D --> E[Text and headings]
    D --> F[Inventory tables]
    D --> G[Centered images and captions]
    E --> H[Generated DOCX]
    F --> H
    G --> H
```

The current report includes Introduction, Proposed Solution, Azure
Configuration, Network Design, Compute and Storage, Backup/DR, Identity and
Access Management, Key Vault, Security, Monitor, Azure Policy and Appendix
sections. Actual content varies with the collected data and options.

This generator produces an Azure as-is inventory report with generic proposed
design examples. It is **not a complete implementation-ready LLD**: the
presence of a topic or diagram should not be mistaken for a client-approved
requirements matrix, SLO plan, RACI, DR test plan or implementation roadmap.

## 10. Major functions and responsibilities

| Function or component | What it does | Important limitation |
|---|---|---|
| `main()` in [cli.py](../app/cli.py) | Parses options, loads the appropriate subscription scope, checks paths and starts the script. | The management-group option does not filter the fresh account-visible subscription list. |
| `azure_cli_token()` | Gets a delegated ARM token from the local Azure CLI. | Needs an appropriate signed-in Azure CLI identity for fresh discovery. |
| `list_subscriptions()` / `select_subscriptions()` | Load and validate Azure subscriptions and apply an optional ID filter. | Visibility depends on the active identity and tenant. |
| `list_inventory_subscriptions()` | Validates and selects subscription metadata from imported JSON. | Does not validate the completeness of every resource. |
| `ArmClient.request()` / `list_items()` | Send ARM requests and process paginated results. | Restricted to the ARM endpoint; permission and network failures still need handling. |
| `get_management_group()` | Request a management-group tree and validate its root. | Requires management-group read access and only returns what Azure provides. |
| `arg_query()` | Queries Resource Graph with pagination and response checks. | A failed collector or missing permissions can leave incomplete evidence. |
| `classify_vm_vendor()` | Matches image, Marketplace plan, VM name and tag clues to possible NVA vendors. | Pattern matching is not a definitive identification and does not inspect appliance internals. |
| `network_topology()` / `render_network_topology()` | Convert collected VNet relationships into visual pages. | Does not establish effective routes or infer hub roles. |
| `render_management_hierarchy()` | Draw collected hierarchy parent-child links. | No hierarchy diagram without suitable evidence. |
| `render_reference_diagram()` | Draw a fixed proposed design using named Azure icons. | It is illustrative and not customer-specific reasoning. |
| `azure_icon()` | Render a bundled SVG icon for use in a PNG. | Requires the icon file and `resvg-py`. |
| `add_heading()`, `add_table()`, `add_diagram()` | Format report content and insert diagrams into Word. | Formatting depends in part on the template and Word rendering. |
| `enrich_network()` | Optional local Ollama network review. | Experimental, partial inventory only; human verification required. |
| `invoke_network_design_agent()` | Legacy Foundry-backed implementation retained in the script. | Not called by the enrichment toggle. |

Most collection and document-generation helpers live inside the large
[generate_evidences.sh](../generate_evidences.sh) file rather than in
separate Python modules.

## 11. NVA vendor detection

The classifier checks standalone VMs and VM scale sets for vendor clues in
image publisher, offer and SKU, Marketplace plan, OS, resource name and tags.
Image and plan clues are stronger than name or tag clues. It recognizes F5,
Palo Alto, Fortinet, Cisco, Check Point, Sophos, Juniper, Barracuda, SonicWall,
Forcepoint and WatchGuard. It flags generic `fw`, `firewall`, `nva` and network
virtual appliance wording as candidates. Generic name and tag
matches are low confidence and require validation. Generic Windows or Linux OS
types alone do not identify a firewall.

The report always includes the NVA/firewall candidates section, even when no
match was identified. Azure Firewall resources are reported separately in the
Azure Firewalls section. Scale set instance network associations are not
included in the candidate topology. Discovery depends on available metadata and
permissions, so absence from the report does not prove that an appliance is
absent.

This is a **best-effort metadata classification**, not an appliance audit.
It cannot establish firewall rules, licensing, internal routes, software
configuration or even definitively prove that an appliance is or is not
present. Obtain and validate those details separately through approved
customer/vendor processes.

## 12. AI, privacy and operational boundaries

| Question | Current behavior |
|---|---|
| Is Copilot required for local diagrams? | No. |
| Is a model required for offline reuse? | No; model enrichment and AI image generation are disabled. |
| Does fresh discovery through the Python CLI call AI services? | Not by default. `--enable-ai-enrichment` calls local Ollama for per-VNet summaries; image generation stays disabled. |
| Does Git-ignore protect customer data? | No; use access controls, retention and secure storage. |
| Is the inventory always complete? | No; visibility, permissions, API failures and collector coverage affect it. |
| Are proposed designs deployed resources? | No; they are illustrative target patterns. |
| Is this ready for multiple customers as a hosted service? | No. Shared temp paths and lack of a hosted API, authentication and isolation require further engineering. |

Local enrichment sends compact per-VNet address-space and associated-resource
type summaries to Ollama on `127.0.0.1:11434`; resource IDs are not included
in the model prompt or generated VNet points. The model describes a possible
usage only; it does not confirm workload purpose or produce recommendations.
The integration does not use a remote endpoint or implement RAG.
Ensure the Ollama server itself is trusted and configured to use local models,
and obtain customer approval before processing their data. Optional Foundry
image generation on direct script runs is a separate external integration.
Use least-privilege read access for Azure discovery.

## 13. Troubleshooting

| Symptom | Likely check |
|---|---|
| `Azure CLI was not found on PATH` | Install/configure Azure CLI for fresh mode; reuse does not require it. |
| Bash fails or launches WSL unexpectedly | Ensure Git Bash's `bash` is on `PATH` when using Windows. |
| No inventory found | Put a valid JSON file in `temp`; `inventory.json` has priority over `resources.json`. |
| Subscription is not available in the requested scope | Compare selected IDs with the current saved inventory or the identity's visible subscriptions, depending on mode. |
| Management-group hierarchy unavailable | Check that the selected identity can read the group and that hierarchy evidence exists for offline reuse. |
| Empty or missing resource sections | Inspect collector warnings, Azure permissions and JSON; empty may reflect failed or unsupported collection. |
| `Template not found` | Verify `template_lld.docx` or pass a valid `--template` path. |
| Output already exists | Choose a new `--output` filename or use the timestamped default. |
| Icons or diagram rendering fail | Check bundled SVGs and the Python dependencies in `requirements.txt`. |
| DOCX cannot be written | Check folder permissions and whether Word has locked the output. |

## 14. Tests and verification

From `hld_generator`, run the existing unittest suite:

```powershell
& '..\.venv\Scripts\python.exe' -m unittest discover -s tests
```

Useful manual checks after a run:

1. Confirm the selected subscription names and IDs against the intended source.
2. Review warnings and distinguish missing evidence from confirmed absence.
3. Open the DOCX and verify headings, tables, centered images and captions.
4. Confirm reference diagrams are labeled as proposed, not current state.
5. For reuse, Verify the imported inventory was not modified and no Azure/model
   access was expected.
6. Compare key inventory entries with independently verified customer evidence.

Automated tests reduce regression risk; they do not prove the inventory is
complete, secure or accurate for a particular customer, or that the report is
an implementation-ready LLD.

## 15. Recommended improvements

These are recommendations, **not features already implemented**.

| Priority | Improvement | Why it matters |
|---|---|---|
| High | Version and validate the inventory schema, including collection status per category. | Distinguishes empty resources from failed, unauthorized or unsupported queries. |
| High | Give each run an isolated job directory and unique ID. | Avoids overwrites, stale files and cross-customer mixing; essential for a backend. |
| High | Add authentication, authorization, encrypted storage, upload limits and retention rules before hosting. | Customer inventory and generated documents may be sensitive. |
| High | Add a proper background job queue and run-status/error reporting. | Word generation can take time and should not block an HTTP request. |
| High | Add service-level design detail with explicit requirements, assumptions, decisions, RPO/RTO, SLOs and ownership. | Turns inventory evidence and generic patterns into a reviewable customer-specific LLD. |
| Medium | Move embedded Python from Bash into small, typed Python modules. | Makes testing, maintenance, error handling and packaging easier. |
| Medium | Add collection coverage reports and reconcile important resource types with Azure. | Makes data gaps visible; investigate the previously observed Application Insights collection discrepancy before claiming completeness. |
| Medium | Provide a questionnaire and templates with clearly labeled author inputs. | Tailors proposed designs without confusing assumptions with observed evidence. |
| Medium | Improve topology layouts and support additional verified relationships. | Better readability without inventing traffic flows or dependencies. |
| Medium | Add reproducible dependency locking, packaged releases and platform tests. | Makes customer-side installation more predictable. |
| Later | Add optional model-assisted drafting with explicit consent and data minimization. | Can help produce prose, but outputs must be checked against evidence and never silently sent to a model. |

### Possible future private backend

```mermaid
flowchart LR
    A[Customer browser] --> B[Access control]
    B --> C[Upload and job API]
    C --> D[Per-customer job queue]
    D --> E[Isolated generator worker]
    E --> F[Protected report storage]
    F --> G[Authorized download]
    H[Retention and audit controls] --> C
    H --> F
```

A Cloudflare Tunnel could expose a backend running on your own always-on
machine; Cloudflare Access could protect the entry point. Neither replaces
application-level tenant isolation, storage security or a worker queue.
This is a possible future architecture, **not the current implementation**.

## 16. Quick glossary

| Term | Meaning |
|---|---|
| LLD | Low-level design. This generator creates an inventory-backed Azure as-is report; validate service-level implementation details separately. |
| Inventory | A recorded snapshot of Azure resources and selected properties. |
| ARM | Azure Resource Manager, Azure's management API. |
| Resource Graph | Azure service for querying resource metadata across accessible scopes. |
| Management group | Azure governance scope that can contain management groups and subscriptions. |
| VNet peering | An Azure network relationship; it does not by itself prove a particular end-to-end traffic path. |
| NVA | Network virtual appliance, often a third-party network/security product hosted on a VM. |
| Reference diagram | A generic proposed design pattern, not a discovery result. |
| Ollama enrichment | Experimental local network analysis; not used in offline reuse. |
