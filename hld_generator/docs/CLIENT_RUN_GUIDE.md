# azlldgenerator - Client Run Guide

This guide covers running the generator from a local VS Code terminal or Azure
Cloud Shell. The generator performs read-only Azure discovery and creates a
Word report. It does not create or change Azure resources.

For architecture and implementation details, see
[LLD_GENERATOR_MANUAL.md](LLD_GENERATOR_MANUAL.md).

## Before you start

Have the following ready:

- Access to the Azure tenant and subscriptions to be documented.
- Azure CLI (`az`) signed in to the intended tenant.
- Python 3 and the packages listed in `requirements.txt`.
- Bash. Azure Cloud Shell provides Bash; on Windows, install Git Bash and make
  sure `bash` is available on `PATH`.
- The complete `hld_generator` folder, including `app/`, `assets/`,
  `generate_evidences.sh`, `requirements.txt`, and `template_lld.docx`.

The signed-in identity needs read access to each subscription being inventoried.
Management-group read permission is needed to include the hierarchy evidence.
The CLI does not need a `.env` file for the standard Azure CLI workflow. Do not
include secrets or another customer's `temp/` files in a ZIP shared with a
client. For Cloud Shell, use the clean `azlldgenerator.zip` package; do not
share older ZIPs that may contain generated reports or inventory data.

## Choose the subscription scope

First list subscriptions visible to the current Azure CLI identity:

```bash
python -m app.cli --list
```

For fresh discovery, a management-group ID is required. The management group
selects hierarchy evidence; it does **not** filter the subscription inventory.
Without any `--subscription` options, the generator inventories **all
subscriptions visible to the signed-in identity**.

To inventory all visible subscriptions:

```bash
python -m app.cli --management-group '<management-group-id>'
```

To limit inventory to one or more subscriptions, repeat `--subscription`:

```bash
python -m app.cli \
  --management-group '<management-group-id>' \
  --subscription '<subscription-id-1>' \
  --subscription '<subscription-id-2>'
```

Use the exact subscription IDs shown by `--list`. The CLI checks that each
selected ID is visible to the current identity.

## Option 1: Run locally from VS Code on Windows

Open the repository in VS Code. In a PowerShell terminal, run the commands
below from the `hld_generator` directory:

```powershell
Set-Location 'D:\path\to\repository\hld_generator'
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
az login
az account show --output table
python -m app.cli --list
```

If you need to sign in to a specific tenant, use
`az login --tenant '<tenant-id>'`. Confirm the account and subscription list
before running discovery.

Run one of the scope commands above from the same terminal. The generated Word
report and inventory files are available locally under `hld_generator/temp/`.
By default, the report filename includes a timestamp. You can set a different
filename with `--output`:

```powershell
python -m app.cli --management-group '<management-group-id>' `
  --subscription '<subscription-id>' `
  --output 'Customer_LLD.docx'
```

`--output` must be a filename inside `temp/`, and that file must not already
exist. On Windows, the Python CLI starts the Bash script, so Git Bash must be
installed and discoverable as `bash`.

### Optional: test local AI network review

AI enrichment is **off by default**. To test it, install
[Ollama](https://ollama.com/download) on the same machine and start its local
server. Download the model once:

```powershell
ollama pull gemma3:1b
```

In the VS Code terminal, run fresh discovery with the explicit switch:

```powershell
python -m app.cli --management-group '<management-group-id>' `
  --subscription '<subscription-id>' --enable-ai-enrichment
```

Without the switch, no model is called. The toggle is incompatible with
`--reuse-inventory`, which remains an offline, no-model workflow. The experimental enrichment creates a concise set of points for each VNet:
subscription, region, address space, subnets, associated resource types, and
peering details. It may add a cautious, AI-generated possible usage based only
on the associated resource types. This is not a confirmed workload purpose.
It does not produce recommendations, retrieve company standards, or use
Foundry. It sends a compact per-VNet summary to the Ollama server at
`127.0.0.1:11434`; Azure resource IDs are not included in that model prompt or
the AI-generated report points. Invalid model summaries are retried up to
three times for the affected VNet. If all attempts fail, or the server or model
is unavailable, report generation stops with an error; run without the switch
to generate the deterministic report. A retry of the full command performs
fresh discovery again.

Run Ollama locally with cloud features disabled if required by your data
policy. A local endpoint alone does not establish that the Ollama service or
machine is trusted. Customer approval and secure handling are still required.
`OLLAMA_PORT` can select another loopback port if needed.

### Azure Update Manager evidence

The Infrastructure Hardening section includes Azure VM and Azure Arc-enabled
server update assessments, latest retained installation results, in-guest
maintenance schedules and assignment records. A locally generated Pillow image
summarizes collected record counts; it is not a compliance score. Dynamic scope
filters are shown, but membership is not evaluated. Resource Graph access is
required, and unavailable queries are identified in the report. Successful
queries only cover resources visible to the discovery identity and can be
partial; the report records query times and may differ from the live portal. Assessment
and installation results are retained for up to 7 and 30 days respectively;
missing records do not mean that patching is disabled or compliant.

Offline inventory reuse uses only previously saved evidence. Older inventories
without Update Manager data show it as unavailable; run fresh discovery to
collect it.

## Option 2: Run in Azure Cloud Shell after uploading the ZIP

In Azure Portal, open **Cloud Shell** in **Bash** mode. Upload
`azlldgenerator.zip` using **Manage files > Upload**. The ZIP should contain a
top-level `hld_generator/` directory. From the Cloud Shell prompt:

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

Cloud Shell usually has an Azure CLI sign-in already. If `az account show`
fails, run `az login` (or `az login --tenant '<tenant-id>'`) and verify the
intended tenant and account. Then run one of the scope commands above.

## Find and download files

The generator stores runtime files under `hld_generator/temp/`:

| File | Location in Cloud Shell | Purpose |
|---|---|---|
| Word template | `~/hld_generator/template_lld.docx` | Input formatting template included in the ZIP. |
| Generated Word report | `~/hld_generator/temp/Azure_LLD_<timestamp>.docx` | Output to review and deliver. |
| Inventory | `~/hld_generator/temp/inventory.json` | Snapshot of discovered subscriptions and resources. |
| Resources inventory | `~/hld_generator/temp/resources.json` | Alternative inventory file used by offline reuse if `inventory.json` is absent. |
| Discovery snapshot | `~/hld_generator/temp/discovery.json` | Discovery and hierarchy metadata. |

In Cloud Shell, print your home directory and find the generated filenames:

```bash
echo "$HOME"
ls -lt "$HOME/hld_generator/temp/"
```

Use **Manage files > Download** and enter the fully qualified Linux path. In
the examples below, replace `/home/<your-user>` with the value printed by
`echo "$HOME"`; do not enter the `~` form in the download dialog.

- `/home/<your-user>/hld_generator/template_lld.docx` to download the input
  template.
- `/home/<your-user>/hld_generator/temp/Azure_LLD_<timestamp>.docx` to download
  the generated report; replace `<timestamp>` with the actual filename from
  `ls`.
- `/home/<your-user>/hld_generator/temp/inventory.json` to download the
  inventory.

The inventory and report can contain customer resource names and configuration
metadata. Store and share them only through approved, access-controlled
locations. The `temp/` folder is not encrypted or access-controlled by the
generator.

## Optional: regenerate a report from an existing inventory

To render a report from `temp/inventory.json` without Azure discovery:

```bash
python -m app.cli --reuse-inventory
```

This mode does not refresh Azure data. It requires an existing inventory; use
`--subscription '<subscription-id>'` one or more times if only some of its
subscriptions should be included.
