"""Export subscription-wide Azure ActualCost for the configured calendar months."""

import calendar
import csv
import json
import math
import random
import re
import subprocess
import sys
import time
from collections import defaultdict
from datetime import date
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile


# Each subscription requires Cost Management read access.
SUBSCRIPTIONS = {
    "9e119122-3c66-4d0d-8e11-5a518b3aa173": "Dubai Asset Management",
    "d7a4d1c9-5279-41fe-818e-81d97333800b": "Dubai Holding",
    "cc9732e5-ec79-48ee-bc21-74dd5777035f": "Dubai Holding CoE-AA",
    "614ed360-5ebf-4648-9926-eb275561c219": "Dubai Holding Data Analytics",
    "6a4a458a-f7e1-4157-b1a9-baf2e564a12d": "Dubai Holding Group",
    "7c2620ea-6292-4404-8bd0-2d9e257e6558": "Dubai Properties Group",
    "1cf3e3ed-747c-4384-bf4d-61196f141500": "EJADAH",
    "87cd8921-4d2e-4ef8-ad71-37d00fb18f4b": "Global Village",
    "09aa4d5c-8166-4201-8ec4-b2ae7a61d489": "Jumeirah Analytics",
    "326651b0-f61d-4009-9d2c-280ec279edff": "Tecom Group",
}
YEAR = 2026
MONTH_NUMBERS = range(1, 11)
API_VERSION = "2025-03-01"
OUTPUT_FILE = Path("Azure_Subscription_Cost_Report_2026_FINAL.csv")
EXCEL_FILE = Path("cost_mgmt_final.xlsx")
DEBUG_FOLDER = Path("Azure_Cost_Debug_2026_FINAL")


def validate_subscriptions(values):
    if not values:
        raise ValueError("Add at least one subscription UUID to SUBSCRIPTIONS.")
    try:
        subscriptions = [str(UUID(value)) for value in values]
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError("Each subscription ID must be a UUID.") from error
    if len(set(subscriptions)) != len(subscriptions):
        raise ValueError("SUBSCRIPTIONS contains duplicate IDs.")
    return subscriptions


def month_ranges(year, month_numbers):
    months = {}
    for month in month_numbers:
        start = date(year, month, 1)
        end = date(year, month, calendar.monthrange(year, month)[1])
        label = f"{calendar.month_name[month]} {year}"
        if label in months:
            raise ValueError(f"Duplicate month: {label}")
        months[label] = (f"{start.isoformat()}T00:00:00Z", f"{end.isoformat()}T23:59:59Z")
    if not months:
        raise ValueError("At least one month must be configured.")
    return months


def check_azure_login():
    result = subprocess.run(
        ["az", "account", "show", "--output", "json"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise RuntimeError("Azure authentication failed. Run az login.")
    account = json.loads(result.stdout)
    print(f"Azure CLI tenant: {account.get('tenantId', 'unknown')}")


def query_payload(dates):
    return {
        "type": "ActualCost",
        "timeframe": "Custom",
        "timePeriod": {"from": dates[0], "to": dates[1]},
        "dataset": {
            "granularity": "Monthly",
            "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"}},
        },
    }


def query_url(subscription):
    return (
        f"https://management.azure.com/subscriptions/{subscription}"
        f"/providers/Microsoft.CostManagement/query?api-version={API_VERSION}"
    )


def validate_next_link(url, subscription):
    parts = urlsplit(url)
    expected_path = f"/subscriptions/{subscription}/providers/Microsoft.CostManagement/query"
    if (
        parts.scheme != "https"
        or parts.hostname != "management.azure.com"
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (None, 443)
        or parts.path.casefold() != expected_path.casefold()
        or parts.fragment
    ):
        raise ValueError("Cost Management returned an unsafe or unexpected continuation URL.")
    return url


def call_api(url, payload, context):
    command = [
        "az", "rest", "--method", "post", "--url", url,
        "--headers", "Content-Type=application/json", "--output", "json",
    ]
    if payload is not None:
        command.extend(["--body", json.dumps(payload)])
    for attempt in range(8):
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode == 0:
            try:
                data = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                raise RuntimeError(f"{context}: Azure returned invalid or empty JSON.") from error
            if not isinstance(data, dict):
                raise RuntimeError(f"{context}: Azure returned an invalid response.")
            return data
        error = result.stderr.strip()
        if "TooManyRequests" in error or re.search(r"\b429\b", error):
            if attempt == 7:
                break
            wait = min(60, (2 ** attempt) * 5) + random.uniform(0, 3)
            print(f"Throttled on {context}; retrying in {wait:.1f} seconds.", file=sys.stderr)
            time.sleep(wait)
            continue
        raise RuntimeError(f"{context}: Azure Cost Management query failed: {error}")
    raise RuntimeError(f"{context}: maximum throttling retries exceeded.")


def collect_subscription_month(subscription, month, dates):
    url = query_url(subscription)
    seen = set()
    rows = []
    pages = []
    payload = query_payload(dates)
    while url:
        validate_next_link(url, subscription)
        if url in seen:
            raise RuntimeError(f"{subscription} {month}: repeated pagination URL.")
        seen.add(url)
        response = call_api(url, payload, f"{subscription} {month}")
        pages.append(response)
        properties = response.get("properties")
        if not isinstance(properties, dict):
            raise ValueError(f"{subscription} {month}: missing response properties.")
        columns = properties.get("columns")
        page_rows = properties.get("rows")
        if not isinstance(columns, list) or not isinstance(page_rows, list):
            raise ValueError(f"{subscription} {month}: invalid response columns or rows.")
        names = [column.get("name") if isinstance(column, dict) else None for column in columns]
        if len(set(names)) != len(names) or not {"PreTaxCost", "Currency"}.issubset(names):
            raise ValueError(f"{subscription} {month}: missing or duplicate cost/currency columns.")
        for row in page_rows:
            if not isinstance(row, list) or len(row) != len(names):
                raise ValueError(f"{subscription} {month}: invalid cost row.")
            data = dict(zip(names, row))
            if not isinstance(data["Currency"], str) or not data["Currency"].strip():
                raise ValueError(f"{subscription} {month}: cost row has no currency.")
            if isinstance(data["PreTaxCost"], bool) or not isinstance(data["PreTaxCost"], (int, float)):
                raise ValueError(f"{subscription} {month}: cost row is not numeric.")
            if not math.isfinite(data["PreTaxCost"]):
                raise ValueError(f"{subscription} {month}: cost row is not finite.")
            if not re.fullmatch(r"[A-Za-z]{3}", data["Currency"].strip()):
                raise ValueError(f"{subscription} {month}: invalid currency code.")
            rows.append(data)
        url = properties.get("nextLink")
        if url is not None and not isinstance(url, str):
            raise ValueError(f"{subscription} {month}: invalid pagination URL.")
        payload = None
    return rows, pages


def write_excel(sheets, path):
    def column_name(number):
        name = ""
        while number:
            number, remainder = divmod(number - 1, 26)
            name = chr(65 + remainder) + name
        return name

    def worksheet(rows):
        height = max(len(rows), 1)
        width = max((len(row) for row in rows), default=1)
        dimension = f"A1:{column_name(width)}{height}"
        rendered = []
        for row_number, row in enumerate(rows, 1):
            cells = []
            for column, value in enumerate(row, 1):
                reference = f"{column_name(column)}{row_number}"
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    cells.append(f'<c r="{reference}"><v>{value}</v></c>')
                else:
                    text = escape("" if value is None else str(value))
                    cells.append(
                        f'<c r="{reference}" t="inlineStr"><is>'
                        f'<t xml:space="preserve">{text}</t></is></c>'
                    )
            rendered.append(f'<row r="{row_number}">{"".join(cells)}</row>')
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<dimension ref="{dimension}"/><sheetViews><sheetView workbookViewId="0">'
            '<pane xSplit="1" ySplit="1" topLeftCell="B2" activePane="bottomRight" state="frozen"/>'
            f'</sheetView></sheetViews><sheetData>{"".join(rendered)}</sheetData>'
            f'<autoFilter ref="{dimension}"/></worksheet>'
        )

    types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    types.extend(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    types.append("</Types>")
    sheet_tags = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheets, 1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_tags}</sheets></workbook>"
    )
    relationships = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    relationships.extend(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    relationships.append("</Relationships>")
    root_relationships = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as output:
        output.writestr("[Content_Types].xml", "".join(types))
        output.writestr("_rels/.rels", root_relationships)
        output.writestr("xl/workbook.xml", workbook)
        output.writestr("xl/_rels/workbook.xml.rels", "".join(relationships))
        for i, (_, rows) in enumerate(sheets, 1):
            output.writestr(f"xl/worksheets/sheet{i}.xml", worksheet(rows))


def build_report(subscriptions, months, collected, subscription_names):
    totals = defaultdict(float)
    details = [["Requested Month", "Subscription Name", "Subscription ID", "Raw PreTax Cost", "Currency"]]
    currencies = defaultdict(set)
    for subscription in subscriptions:
        for month in months:
            for row in collected[(subscription, month)]:
                currency = row["Currency"].strip().upper()
                cost = row["PreTaxCost"]
                totals[(subscription, month, currency)] += cost
                currencies[subscription].add(currency)
                details.append([month, subscription_names[subscription], subscription, cost, currency])
    summary = [["Subscription Name", "Subscription ID", "Currency",
                *(f"{month} (PreTaxCost)" for month in months)]]
    for subscription in subscriptions:
        for currency in sorted(currencies[subscription]) or ["No data"]:
            summary.append([
                subscription_names[subscription], subscription, currency,
                *[
                    totals[(subscription, month, currency)]
                    if (subscription, month, currency) in totals else "NO DATA"
                    for month in months
                ],
            ])
    monthly = [["Month", "Currency", "Total PreTax Cost",
                "Subscription coverage"]]
    for month in months:
        month_currencies = sorted({currency for _, current, currency in totals if current == month})
        missing = sum(not collected[(subscription, month)] for subscription in subscriptions)
        coverage = (
            f"{missing} subscription(s) returned no cost rows; verify coverage."
            if missing else "All selected subscriptions returned cost rows."
        )
        if not month_currencies:
            monthly.append([month, "No data", "NO DATA", coverage])
        for currency in month_currencies:
            amount = sum(
                cost for (_, current, unit), cost in totals.items()
                if current == month and unit == currency
            )
            monthly.append([month, currency, amount, coverage])
    return [("Cost Summary", summary), ("Detailed Records", details), ("Monthly Totals", monthly)]


def main():
    try:
        subscriptions = validate_subscriptions(SUBSCRIPTIONS)
        subscription_names = {
            str(UUID(subscription)): name for subscription, name in SUBSCRIPTIONS.items()
        }
        if any(not isinstance(name, str) or not name.strip() for name in subscription_names.values()):
            raise ValueError("Each subscription must have a nonempty name.")
        if any(name.lstrip().startswith(("=", "+", "-", "@")) for name in subscription_names.values()):
            raise ValueError("Subscription names must not begin with a spreadsheet formula character.")
        months = month_ranges(YEAR, MONTH_NUMBERS)
        check_azure_login()
        DEBUG_FOLDER.mkdir(parents=True, exist_ok=True)
        collected = {}
        for subscription in subscriptions:
            for month, dates in months.items():
                print(f"Fetching {subscription_names[subscription]} ({subscription}): "
                      f"{month} ({dates[0]} to {dates[1]})", flush=True)
                rows, pages = collect_subscription_month(subscription, month, dates)
                collected[(subscription, month)] = rows
                debug_file = DEBUG_FOLDER / f"{subscription}_{month.replace(' ', '_')}.json"
                debug_file.write_text(json.dumps(pages, indent=2), encoding="utf-8")
        sheets = build_report(subscriptions, months, collected, subscription_names)
        with OUTPUT_FILE.open("w", newline="", encoding="utf-8-sig") as stream:
            csv.writer(stream).writerows(sheets[0][1])
        write_excel(sheets, EXCEL_FILE)
        print(f"Saved raw subscription PreTaxCost to {OUTPUT_FILE} and {EXCEL_FILE}.")
        print("Raw query responses are in", DEBUG_FOLDER)
        return 0
    except (ValueError, RuntimeError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
