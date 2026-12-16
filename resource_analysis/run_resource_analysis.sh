#!/bin/bash

set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

INPUT_FILE="${1:-resource_groups.resolved.csv}"
if [ "$#" -gt 1 ]; then
    echo "ERROR: Expected at most one resource-group CSV path." >&2
    exit 1
fi
OUTPUT_FILE="resources.csv"
ERROR_FILE="resource_analysis_errors.csv"

if [ ! -f "$INPUT_FILE" ]; then
    echo "ERROR: $INPUT_FILE not found."
    exit 1
fi

if ! az account show >/dev/null 2>&1; then
    echo "ERROR: Please login using az login"
    exit 1
fi

python3 - "$INPUT_FILE" <<'PY'
import csv
import json
import subprocess
import sys
from uuid import UUID

INPUT_FILE = sys.argv[1]
OUTPUT_FILE = "resources.csv"
ERROR_FILE = "resource_analysis_errors.csv"

with open(INPUT_FILE, encoding="utf-8-sig", newline="") as f:
    groups = list(csv.DictReader(f))

if not groups:
    raise SystemExit("ERROR: RG list is empty.")

required = {"subscription_id", "resource_group"}
if not required.issubset(groups[0].keys()):
    raise SystemExit("ERROR: Missing required CSV headers.")

rows = []
errors = []

print(f"Total entries: {len(groups)}")
print("-" * 60)

for index, group in enumerate(groups, 1):
    raw_sid = (group.get("subscription_id") or "").strip()
    rg = (group.get("resource_group") or "").strip()

    # Validate required fields
    if not raw_sid or not rg:
        errors.append([raw_sid, rg, "Missing subscription ID or resource group"])
        print(f"[{index}] SKIPPED: Empty subscription/RG")
        continue

    # Validate UUID
    try:
        sid = str(UUID(raw_sid))
    except (ValueError, AttributeError):
        errors.append([raw_sid, rg, "Invalid subscription UUID"])
        print(f"[{index}] SKIPPED: Invalid UUID for {rg}: {raw_sid}")
        continue

    if rg.upper().startswith("REPLACE_WITH_"):
        errors.append([sid, rg, "Placeholder resource group"])
        print(f"[{index}] SKIPPED: Placeholder RG")
        continue

    print(f"[{index}/{len(groups)}] Reading {rg}...", flush=True)

    result = subprocess.run(
        [
            "az", "resource", "list",
            "--subscription", sid,
            "--resource-group", rg,
            "--output", "json"
        ],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        error = result.stderr.strip()
        errors.append([sid, rg, error])
        print(f"  FAILED: {error[:300]}")
        continue

    try:
        resources = json.loads(result.stdout)
    except json.JSONDecodeError:
        errors.append([sid, rg, "Invalid JSON response"])
        continue
    if not isinstance(resources, list) or not all(isinstance(item, dict) for item in resources):
        errors.append([sid, rg, "Invalid resource list response"])
        continue

    print(f"  Found {len(resources)} resources")

    for r in resources:
        rows.append([
            sid,
            r.get("resourceGroup", rg),
            r.get("name", ""),
            r.get("type", ""),
            r.get("id", ""),
            json.dumps(r.get("tags") or {})
        ])

# Save results - overwrite existing files
with open(OUTPUT_FILE, "w", encoding="utf-8", newline="") as f:
    writer = csv.writer(f)
    writer.writerow([
        "subscription_id",
        "resource_group",
        "resource_name",
        "resource_type",
        "resource_id",
        "tags"
    ])
    writer.writerows(rows)

with open(ERROR_FILE, "w", encoding="utf-8", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["subscription_id", "resource_group", "error"])
    writer.writerows(errors)

print("\n" + "=" * 60)
print("RESOURCE ANALYSIS COMPLETED")
print("=" * 60)
print(f"Total RG entries: {len(groups)}")
print(f"Resources collected: {len(rows)}")
print(f"Failed/skipped entries: {len(errors)}")
print(f"Output: {OUTPUT_FILE}")
print(f"Errors: {ERROR_FILE}")
print("=" * 60)
if errors:
    raise SystemExit("ERROR: Inventory is incomplete. Review the error CSV and rerun before generating an assessment.")
PY
