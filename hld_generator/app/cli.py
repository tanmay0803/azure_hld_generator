"""Run azlldgenerator with the current Azure CLI identity."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from app.discovery.client import ArmClient, ArmError
from app.discovery.subscriptions import list_subscriptions, select_subscriptions, list_inventory_subscriptions


ROOT = Path(__file__).resolve().parent.parent


def azure_cli_token() -> str:
    executable = shutil.which("az")
    if not executable:
        raise ArmError("Azure CLI was not found on PATH.")
    try:
        result = subprocess.run(
            [
                executable, "account", "get-access-token",
                "--resource", "https://management.azure.com/",
                "--output", "json",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        raise ArmError(
            "Could not obtain an Azure CLI token. Check your Cloud Shell login "
            "and access to Azure Resource Manager."
        ) from error
    if not isinstance(data, dict) or not isinstance(data.get("accessToken"), str):
        raise ArmError("Azure CLI did not return an access token.")
    if not data["accessToken"].strip():
        raise ArmError("Azure CLI returned an empty access token.")
    return data["accessToken"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="azlldgenerator",
        description=(
            "Generate an Azure as-is LLD report using subscriptions visible to "
            "the current Azure CLI identity."
        )
    )
    parser.add_argument("--list", action="store_true", help="List visible subscriptions.")
    parser.add_argument(
        "--reuse-inventory", action="store_true",
        help="Render temp/inventory.json (or resources.json) offline, without Azure or model calls.",
    )
    parser.add_argument(
        "--enable-ai-enrichment", action="store_true",
        help="Add experimental network review using local Ollama gemma3:1b (fresh discovery only).",
    )
    parser.add_argument(
        "--management-group",
        help="Management group whose hierarchy is queried; does not restrict subscription scope.",
    )
    parser.add_argument(
        "--subscription",
        action="append",
        default=[],
        metavar="ID",
        help="Subscription ID to include; repeat to select multiple. Omit for all visible.",
    )
    parser.add_argument("--template", type=Path, default=ROOT / "template_lld.docx")
    parser.add_argument(
        "--output", type=Path,
        help="Report filename inside temp (default: timestamped filename).",
    )
    args = parser.parse_args(argv)
    reuse = not args.list and (args.reuse_inventory or os.environ.get("REUSE_INVENTORY") == "1")
    if not args.list and not args.management_group and not reuse:
        parser.error("--management-group is required unless --list or --reuse-inventory is used")
    if args.list and args.subscription:
        parser.error("--subscription cannot be combined with --list")
    if args.list and args.reuse_inventory:
        parser.error("--reuse-inventory cannot be combined with --list")
    if args.enable_ai_enrichment and (args.list or reuse):
        parser.error("--enable-ai-enrichment requires fresh discovery, not --list or offline reuse")

    try:
        management_group = args.management_group
        if reuse:
            inventory = ROOT / "temp" / "inventory.json"
            if not inventory.is_file():
                inventory = ROOT / "temp" / "resources.json"
            if not inventory.is_file():
                raise ValueError("Reuse requires temp/inventory.json or temp/resources.json.")
            data = json.loads(inventory.read_text(encoding="utf-8"))
            available = list_inventory_subscriptions(data)
            stored_group = data.get("management_group_id")
            if stored_group is not None and (not isinstance(stored_group, str) or not stored_group.strip()):
                raise ValueError("Inventory contains an invalid management_group_id.")
            if stored_group:
                if management_group and management_group != stored_group:
                    print("Reuse uses the Management Group context recorded in the imported inventory.")
                management_group = stored_group
            if not management_group:
                raise ValueError("Specify --management-group when the inventory has no Management Group context.")
        else:
            available = list_subscriptions(ArmClient(azure_cli_token))
        if args.list:
            for subscription in available:
                print(f"{subscription.id}\t{subscription.state}\t{subscription.name}")
            if not available:
                print("No subscriptions are visible in the current Azure tenant.")
            return 0

        selected = select_subscriptions(available, args.subscription)
        if not selected:
            raise ValueError("No subscriptions are visible in the current Azure tenant.")
        if not args.template.is_file():
            raise ValueError(f"Template not found: {args.template}")
        output_dir = (ROOT / "temp").resolve()
        filename = args.output or Path(
            f"Azure_LLD_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
        )
        output = (output_dir / filename).resolve()
        if output.parent != output_dir:
            raise ValueError("--output must be a filename inside the generator temp directory.")
        if output.exists():
            raise ValueError(f"Output already exists: {output}")
        script = ROOT / "generate_evidences.sh"
        if not script.is_file():
            raise ValueError(f"Generator not found: {script}")
        output_dir.mkdir(parents=True, exist_ok=True)

        scope_message = (
            "Offline reuse: subscriptions and Management Group context come from the saved inventory."
            if reuse else
            "Subscription scope remains account-visible; the management-group hierarchy is queried separately."
        )
        print(f"Running the generator for {len(selected)} subscription(s). {scope_message}", flush=True)
        result = subprocess.run(
            [
                "bash", str(script), management_group,
                str(args.template.resolve()), str(output.resolve()),
                "--inventory-only" if reuse else "--account-visible",
                ",".join(item.id for item in selected),
                "1" if args.enable_ai_enrichment else "0",
            ],
            check=False,
            env={
                **os.environ, "HLD_PYTHON": sys.executable,
                "HLD_TEMP_DIR": str(output_dir),
            },
        )
        if result.returncode:
            print(f"Generator failed with exit code {result.returncode}.", file=sys.stderr)
        return result.returncode
    except (ArmError, ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
