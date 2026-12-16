"""Resolve resource-group subscription UUIDs using read-only Azure CLI queries."""

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote
from uuid import UUID


ROOT = Path(__file__).resolve().parent


def read_groups(path):
    entries = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames and {field.strip().upper() for field in reader.fieldnames} >= {
            "NAME", "SUBSCRIPTION", "RESOURCE LINK",
        }:
            for line_number, row in enumerate(reader, 2):
                if None in row:
                    raise ValueError(f"{path} line {line_number}: unexpected extra CSV columns")
                row = {key.strip().upper(): (value or "").strip() for key, value in row.items()}
                group = row["NAME"]
                match = re.search(
                    r"/subscriptions/([^/]+)/resourcegroups/([^/?#]+)",
                    unquote(row["RESOURCE LINK"]), re.I,
                )
                if not match or not group or match.group(2).casefold() != group.casefold():
                    raise ValueError(f"{path} line {line_number}: resource link and RG name do not match")
                try:
                    subscription_id = str(UUID(match.group(1)))
                except ValueError as error:
                    raise ValueError(f"{path} line {line_number}: invalid subscription UUID in resource link") from error
                entries.append({
                    "line": line_number, "resource_group": group,
                    "subscription_id": subscription_id, "subscription_name": row["SUBSCRIPTION"],
                })
            if not entries:
                raise ValueError(f"{path}: no resource groups supplied")
            return entries
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            delimiter = "\t" if "\t" in line else ","
            cells = [cell.strip() for cell in next(csv.reader([line], delimiter=delimiter))]
            if cells == ["subscription_id", "resource_group"]:
                continue
            if len(cells) != 2:
                raise ValueError(f"{path} line {line_number}: expected two comma- or tab-separated values")
            if delimiter == "\t":
                group, subscription_name = cells
                subscription_id = ""
            else:
                subscription_id, group = cells
                subscription_name = ""
                if subscription_id:
                    try:
                        subscription_id = str(UUID(subscription_id))
                    except ValueError as error:
                        raise ValueError(f"{path} line {line_number}: invalid subscription UUID") from error
            if not group or group.upper().startswith("REPLACE_WITH_"):
                raise ValueError(f"{path} line {line_number}: resource group is missing or a placeholder")
            entries.append({
                "line": line_number, "resource_group": group,
                "subscription_id": subscription_id, "subscription_name": subscription_name,
            })
    if not entries:
        raise ValueError(f"{path}: no resource groups supplied")
    return entries


def az_json(az, arguments):
    try:
        result = subprocess.run(
            [az, *arguments, "--output", "json", "--only-show-errors"],
            capture_output=True, text=True, timeout=180, check=True,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Azure CLI failed: {error.stderr.strip() or 'no error detail returned'}") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("Azure CLI query timed out after 180 seconds") from error
    try:
        values = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("Azure CLI returned invalid JSON") from error
    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
        raise ValueError("Azure CLI returned an invalid list")
    return values


def discover_groups(az):
    subscriptions = az_json(az, ["account", "list", "--all", "--refresh"])
    if not subscriptions:
        raise ValueError("No accessible subscriptions found; run az login for the required tenant")
    groups = []
    failures = []
    seen = set()
    for subscription in subscriptions:
        sid = str(UUID(subscription["id"]))
        if sid in seen:
            continue
        seen.add(sid)
        name = subscription["name"]
        if subscription.get("state") != "Enabled":
            failures.append((sid, name, f"Subscription is not enabled: {subscription.get('state')}"))
            continue
        print(f"Reading resource groups: {name} ({sid})", flush=True)
        try:
            items = az_json(az, ["group", "list", "--subscription", sid])
        except ValueError as error:
            failures.append((sid, name, str(error)))
            print(f"WARNING: {sid}: {error}", file=sys.stderr)
            continue
        for item in items:
            if not isinstance(item.get("name"), str) or not item["name"].strip():
                raise ValueError(f"Azure CLI returned a resource group without a name in {sid}")
            groups.append({
                "resource_group": item["name"],
                "subscription_id": sid, "subscription_name": name,
            })
    return groups, failures


def resolve_groups(entries, groups, failures):
    resolved = []
    review = []
    seen = set()
    for entry in entries:
        matches = [
            group for group in groups
            if group["resource_group"].casefold() == entry["resource_group"].casefold()
            and (not entry["subscription_id"] or group["subscription_id"] == entry["subscription_id"])
            and (not entry["subscription_name"]
                 or group["subscription_name"].casefold() == entry["subscription_name"].casefold())
        ]
        relevant_failures = [
            failure for failure in failures
            if (not entry["subscription_id"] or failure[0] == entry["subscription_id"])
            and (not entry["subscription_name"] or failure[1].casefold() == entry["subscription_name"].casefold())
        ]
        candidates = "; ".join(sorted({group["subscription_id"] for group in matches}))
        if relevant_failures:
            status = "Incomplete subscription coverage; review failures"
        elif not matches:
            status = "Not found in accessible resource groups; check name, tenant and permissions"
        elif len(matches) > 1:
            status = "Ambiguous; supply subscription UUID or exact subscription display name"
        else:
            match = matches[0]
            key = (match["subscription_id"], match["resource_group"].casefold())
            status = "Duplicate; already included" if key in seen else "Resolved"
            if key not in seen:
                seen.add(key)
                resolved.append([match["subscription_id"], match["resource_group"]])
        review.append([
            entry["line"], entry["resource_group"], entry["subscription_id"],
            entry["subscription_name"], status, candidates,
        ])
    for sid, name, error in failures:
        review.append(["", "", sid, name, "Subscription query unavailable", error])
    return resolved, review


def write_csv(path, headers, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "Azureresourcegroups 1.csv")
    parser.add_argument("--output", type=Path, default=ROOT / "resource_groups.resolved.csv")
    args = parser.parse_args(argv)
    review_path = args.output.with_suffix(".review.csv")
    try:
        if args.output.resolve() == args.input.resolve() or review_path.resolve() == args.input.resolve():
            raise ValueError("Output must not overwrite the input")
        if args.output.exists() or review_path.exists():
            raise ValueError(f"Output already exists; choose a new --output name: {args.output} / {review_path}")
        if not args.output.parent.is_dir():
            raise ValueError(f"Output directory does not exist: {args.output.parent}")
        entries = read_groups(args.input)
        az = shutil.which("az")
        if not az:
            raise ValueError("Azure CLI not found; run this script in Azure Cloud Shell or install Azure CLI")
        groups, failures = discover_groups(az)
        resolved, review = resolve_groups(entries, groups, failures)
        write_csv(args.output, ["subscription_id", "resource_group"], resolved)
        write_csv(review_path, [
            "Input line", "Resource group", "Supplied subscription ID",
            "Supplied subscription name", "Status", "Candidate IDs / error",
        ], review)
    except (ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    unresolved = sum(row[4] not in ("Resolved", "Duplicate; already included") for row in review[:len(entries)])
    print(f"Saved {len(resolved)} unique RG/subscription pairs: {args.output}")
    print(f"Unresolved input rows: {unresolved}; unavailable subscriptions: {len(failures)}")
    print(f"Review every status before analysis: {review_path}")
    print("Only resource groups visible to the Azure login are discoverable; missing results do not prove absence.")
    return 1 if unresolved or failures else 0


if __name__ == "__main__":
    sys.exit(main())
