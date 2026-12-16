#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

usage() {
    echo "Usage: bash run_cloud_shell.sh [--groups PATH] [--output PATH] [--days 1-90] [--log-workspace WORKSPACE-UUID ...]"
    echo "Fresh run: replaces resources.csv, then writes a new report and evidence JSON under reports/."
    echo "Uses resource_groups.resolved.csv and your current Azure CLI login. Azure resources are read-only."
}

days=90
groups=resource_groups.resolved.csv
output=""
workspaces=()
while [ "$#" -gt 0 ]; do
    case "$1" in
        --groups)
            if [ "$#" -lt 2 ] || [ -z "$2" ]; then
                echo "ERROR: --groups requires a resolved resource-group CSV path." >&2
                exit 1
            fi
            groups="$2"
            shift 2
            ;;
        --output)
            if [ "$#" -lt 2 ] || [ -z "$2" ]; then
                echo "ERROR: --output requires a new workbook path." >&2
                exit 1
            fi
            output="$2"
            shift 2
            ;;
        --days)
            if [ "$#" -lt 2 ] || ! [[ "$2" =~ ^[1-9][0-9]?$ ]] || [ "$2" -gt 90 ]; then
                echo "ERROR: --days requires a number from 1 to 90." >&2
                exit 1
            fi
            days="$2"
            shift 2
            ;;
        --log-workspace)
            if [ "$#" -lt 2 ] || [ -z "$2" ]; then
                echo "ERROR: --log-workspace requires a workspace customer UUID." >&2
                exit 1
            fi
            workspaces+=("$2")
            shift 2
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

for tool in python3 az; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: $tool is required. Run this package in Azure Cloud Shell Bash." >&2
        exit 1
    fi
done
if [ ! -f "$groups" ]; then
    echo "ERROR: $groups is missing. Supply or resolve the RG list first." >&2
    exit 1
fi
python3 -c 'from uuid import UUID; import sys; [UUID(value) for value in sys.argv[1:]]' "${workspaces[@]}"
az account show --query '{subscription:name,subscriptionId:id,tenantId:tenantId}' --output table

echo "[1/3] Preparing the local Python environment..."
if [ ! -x .venv/bin/python ]; then
    python3 -m venv --copies .venv
fi
if ! .venv/bin/python -c 'import openpyxl' >/dev/null 2>&1; then
    .venv/bin/python -m pip install -r requirements.txt
fi

echo "[2/3] Collecting fresh inventory (replaces resources.csv)..."
bash run_resource_analysis.sh "$groups"

echo "[3/3] Collecting read-only evidence and generating the report..."
if [ -z "$output" ]; then
    output="reports/resource_assessment_$(date -u +%Y%m%d_%H%M%S)_$$.xlsx"
fi
args=(--groups "$groups" --resources resources.csv
      --collect-evidence --collect-dependencies --collect-usage
      --days "$days" --output "$output")
for workspace in "${workspaces[@]}"; do
    args+=(--log-workspace "$workspace")
done
.venv/bin/python analysis.py "${args[@]}"
echo "Download: $output and ${output%.xlsx}.evidence.json"
