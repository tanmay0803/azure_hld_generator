"""Run the existing HLD generator with the current Azure CLI identity."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from app.discovery.client import ArmClient, ArmError
from app.discovery.subscriptions import list_subscriptions, select_subscriptions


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
        description=(
            "Generate an HLD using subscriptions visible to the current Azure CLI "
            "identity. Existing inventory reuse is controlled by REUSE_INVENTORY."
        )
    )
    parser.add_argument("--list", action="store_true", help="List visible subscriptions.")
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
    parser.add_argument("--template", type=Path, default=ROOT / "template_hld.docx")
    parser.add_argument(
        "--output", type=Path,
        help="Report filename inside hld_generator/temp (default: timestamped filename).",
    )
    args = parser.parse_args(argv)
    if not args.list and not args.management_group:
        parser.error("--management-group is required unless --list is used")
    if args.list and args.subscription:
        parser.error("--subscription cannot be combined with --list")

    try:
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
            f"Azure_HLD_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
        )
        output = (output_dir / filename).resolve()
        if output.parent != output_dir:
            raise ValueError("--output must be a filename inside hld_generator/temp.")
        if output.exists():
            raise ValueError(f"Output already exists: {output}")
        script = ROOT / "generate_evidences.sh"
        if not script.is_file():
            raise ValueError(f"Generator not found: {script}")
        output_dir.mkdir(parents=True, exist_ok=True)

        print(
            f"Running the generator for {len(selected)} subscription(s). "
            "Subscription scope remains account-visible; the management-group "
            "hierarchy is queried separately.",
            flush=True,
        )
        result = subprocess.run(
            [
                "bash", str(script), args.management_group,
                str(args.template.resolve()), str(output.resolve()),
                "--account-visible", ",".join(item.id for item in selected),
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
