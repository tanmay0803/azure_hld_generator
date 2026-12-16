import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import cost_mgmt as cost


SUB_ONE = "11111111-1111-4111-8111-111111111111"
SUB_TWO = "22222222-2222-4222-8222-222222222222"


def response(rows, next_link=None):
    return {"properties": {
        "columns": [{"name": "PreTaxCost"}, {"name": "Currency"}],
        "rows": rows,
        "nextLink": next_link,
    }}


class CostReportTests(unittest.TestCase):
    def test_calendar_boundaries_and_subscription_scope(self):
        months = cost.month_ranges(2026, range(1, 7))
        self.assertEqual(months["May 2026"], (
            "2026-05-01T00:00:00Z", "2026-05-31T23:59:59Z",
        ))
        self.assertEqual(months["February 2026"][1], "2026-02-28T23:59:59Z")
        self.assertEqual(cost.month_ranges(2024, [2])["February 2024"][1], "2024-02-29T23:59:59Z")
        next_link = cost.query_url(SUB_ONE) + "&$skiptoken=next"
        with patch.object(cost, "call_api", side_effect=[
            response([[100, "USD"]], next_link), response([[20, "USD"]]),
        ]) as call:
            rows, pages = cost.collect_subscription_month(SUB_ONE, "May 2026", months["May 2026"])
        self.assertEqual(len(pages), 2)
        self.assertEqual(sum(row["PreTaxCost"] for row in rows), 120)
        url, payload, _ = call.call_args_list[0].args
        self.assertIn(f"/subscriptions/{SUB_ONE}/", url)
        self.assertNotIn("filter", payload["dataset"])
        self.assertNotIn("grouping", payload["dataset"])
        self.assertEqual(payload["timePeriod"]["to"], "2026-05-31T23:59:59Z")
        self.assertIsNone(call.call_args_list[1].args[1])

    def test_rejects_bad_pages_and_cross_subscription_links(self):
        dates = cost.month_ranges(2026, [5])["May 2026"]
        for value in (float("nan"), None, "20"):
            with self.subTest(value=value), patch.object(cost, "call_api", return_value=response([[value, "USD"]])):
                with self.assertRaises(ValueError):
                    cost.collect_subscription_month(SUB_ONE, "May 2026", dates)
        with patch.object(cost, "call_api", return_value=response([[1, "USD"]], cost.query_url(SUB_TWO))) as call:
            with self.assertRaisesRegex(ValueError, "unsafe"):
                cost.collect_subscription_month(SUB_ONE, "May 2026", dates)
            self.assertEqual(call.call_count, 1)

    def test_summary_separates_currency_and_does_not_invent_zero(self):
        months = cost.month_ranges(2026, [5, 6])
        collected = {
            (SUB_ONE, "May 2026"): [{"PreTaxCost": 100, "Currency": "USD"}],
            (SUB_TWO, "May 2026"): [{"PreTaxCost": 200, "Currency": "AED"}],
            (SUB_ONE, "June 2026"): [],
            (SUB_TWO, "June 2026"): [{"PreTaxCost": 0, "Currency": "AED"}],
        }
        sheets = cost.build_report(
            [SUB_ONE, SUB_TWO], months, collected, {SUB_ONE: "Alpha", SUB_TWO: "Beta"}
        )
        self.assertEqual(sheets[0][1][0][3], "May 2026 (PreTaxCost)")
        self.assertEqual(sheets[0][1][1], ["Alpha", SUB_ONE, "USD", 100, "NO DATA"])
        self.assertEqual(sheets[0][1][2], ["Beta", SUB_TWO, "AED", 200, 0.0])
        self.assertEqual(sheets[1][1][0], ["Requested Month", "Subscription Name", "Subscription ID", "Raw PreTax Cost", "Currency"])
        self.assertEqual(sheets[1][1][1], ["May 2026", "Alpha", SUB_ONE, 100, "USD"])
        self.assertEqual(sheets[2][1][0][2], "Total PreTax Cost")
        self.assertEqual(sheets[2][1][1][2], 200)
        self.assertIn("1 subscription(s) returned no cost rows", sheets[2][1][-1][3])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.xlsx"
            cost.write_excel(sheets, path)
            book = load_workbook(path)
            self.assertEqual(book.sheetnames, ["Cost Summary", "Detailed Records", "Monthly Totals"])
            self.assertEqual(book["Cost Summary"]["A2"].value, "Alpha")
            self.assertEqual(book["Cost Summary"]["D2"].value, 100)
            self.assertEqual(book["Cost Summary"]["E2"].value, "NO DATA")
            self.assertEqual(book["Detailed Records"]["B2"].value, "Alpha")
            book.close()

    def test_main_writes_per_subscription_and_no_rg_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(cost, "SUBSCRIPTIONS", {SUB_ONE: "Alpha", SUB_TWO: "Beta"}), \
                 patch.object(cost, "MONTH_NUMBERS", [5]), \
                 patch.object(cost, "OUTPUT_FILE", root / "report.csv"), \
                 patch.object(cost, "EXCEL_FILE", root / "report.xlsx"), \
                 patch.object(cost, "DEBUG_FOLDER", root / "debug"), \
                 patch.object(cost, "check_azure_login"), \
                 patch.object(cost, "call_api", return_value=response([[100, "USD"]])) as api:
                self.assertEqual(cost.main(), 0)
            self.assertEqual(api.call_count, 2)
            with (root / "report.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
            self.assertEqual([row[:2] for row in rows[1:]], [["Alpha", SUB_ONE], ["Beta", SUB_TWO]])
            self.assertEqual([row[3] for row in rows[1:]], ["100.0", "100.0"])
            self.assertEqual(len(list((root / "debug").glob("*.json"))), 2)
            self.assertEqual(json.loads(next((root / "debug").glob("*.json")).read_text())[0]["properties"]["rows"], [[100, "USD"]])

    def test_empty_and_duplicate_subscription_inputs_fail(self):
        for values in ([], [SUB_ONE, SUB_ONE.upper()], ["invalid"]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                cost.validate_subscriptions(values)


if __name__ == "__main__":
    unittest.main()
