"""Exercise the documented Excel -> converter CLI -> salary JSON path."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    import openpyxl
except ImportError:
    openpyxl = None

from salary_lookup import collect_validation_issues, format_entry, search_company

TOOL = Path(__file__).resolve().parent.parent / "tools" / "convert_salary_excel.py"


@unittest.skipUnless(openpyxl, "requires optional openpyxl (installed in CI)")
class ConverterCLI(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.workbook = self.root / "salary input.xlsx"
        self.output = self.root / "salary output.json"

    def run_converter(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), str(self.workbook),
             "--output", str(self.output), *args],
            cwd=self.root, capture_output=True, text=True,
        )

    def test_real_workbook_round_trips_multiple_sheets_and_metadata(self):
        book = openpyxl.Workbook()
        try:
            first = book.active
            first.title = "All employees"
            first.append(["Company", "City", "Count", "Index"])
            first.append(["Acme Corp", "Copenhagen", 500, 108.5])
            first.append(["Café Étoile", "Paris", 12, "102,5"])
            second = book.create_sheet("Engineering")
            second.append(["Company", "City", "Engineering Count", "Engineering Index"])
            second.append(["Acme Corp", "Copenhagen", 20, 114.5])
            second.append(["Other Corp", "Berlin", 8, 112.5])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter(
            "--source", "Integration fixture", "--baseline", "100",
            "--baseline-desc", "Index 100 = median salary",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(data["metadata"], {
            "source": "Integration fixture", "index_baseline": 100,
            "index_label": "Index", "baseline_description": "Index 100 = median salary",
        })
        self.assertEqual(data["companies"], [
            {"company": "Acme Corp", "city": "Copenhagen", "categories": {
                "all_employees": {"count": 500, "index": 108.5},
                "engineering": {"count": 20, "index": 114.5}}},
            {"company": "Café Étoile", "city": "Paris", "categories": {
                "all_employees": {"count": 12, "index": 102.5}}},
            {"company": "Other Corp", "city": "Berlin", "categories": {
                "engineering": {"count": 8, "index": 112.5}}},
        ])
        self.assertEqual(collect_validation_issues(data), ([], []))
        rendered = format_entry(data["companies"][0], data["metadata"])
        self.assertIn("All Employees", rendered)
        self.assertIn("Engineering", rendered)
        self.assertIn("+8.5%", rendered)
        self.assertNotIn("N/A*", rendered)

    def test_conflicting_categories_preserve_original_rows_per_location(self):
        book = openpyxl.Workbook()
        try:
            first = book.active
            first.title = "2025 data"
            first.append(["Company", "City", "Count", "Index"])
            first.append(["Acme Corp", "Copenhagen", 84, 103.5])
            first.append(["Acme Corp", "Aarhus", 0, None])
            first.append(["Acme Corp", "Odense", 42, None])
            second = book.create_sheet("2026 data")
            second.append(["Company", "City", "Count", "Index"])
            second.append(["Acme Corp", "Copenhagen", 116, 121.5])
            second.append(["Acme Corp", "Aarhus", 0, 102.5])
            second.append(["Acme Corp", "Odense", None, 95.5])
            second.append(["Acme Corp", None, 21, None])
            third = book.create_sheet("Engineering")
            third.append(["Company", "City", "Engineering Count", "Engineering Index"])
            third.append(["Acme Corp", "Copenhagen", 20, 114.5])
            third.append(["Acme Corp", None, 3, 100])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(data["companies"], [
            {"company": "Acme Corp", "city": "Copenhagen", "categories": {
                "all_employees": {"count": 84, "index": 103.5}}},
            {"company": "Acme Corp", "city": "Aarhus", "categories": {
                "all_employees": {"count": 0, "index": None}}},
            {"company": "Acme Corp", "city": "Odense", "categories": {
                "all_employees": {"count": 42, "index": None}}},
            {"company": "Acme Corp", "city": "Copenhagen", "categories": {
                "all_employees": {"count": 116, "index": 121.5}}},
            {"company": "Acme Corp", "city": "Aarhus", "categories": {
                "all_employees": {"count": 0, "index": 102.5}}},
            {"company": "Acme Corp", "city": "Odense", "categories": {
                "all_employees": {"count": None, "index": 95.5}}},
            {"company": "Acme Corp", "city": "", "categories": {
                "all_employees": {"count": 21, "index": None},
                "engineering": {"count": 3, "index": 100}}},
            {"company": "Acme Corp", "city": "Copenhagen", "categories": {
                "engineering": {"count": 20, "index": 114.5}}},
        ])
        errors, warnings = collect_validation_issues(data)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 4)
        self.assertEqual(search_company(data, "Acme Corp", city="Copenhagen"),
                         [data["companies"][i] for i in (0, 3, 7)])

    def test_matching_category_observations_can_merge(self):
        book = openpyxl.Workbook()
        try:
            first = book.active
            first.append(["Company", "City", "Count", "Index"])
            first.append(["Acme Corp", "Copenhagen", 84, None])
            first.append(["Acme Corp", "Aarhus", 30, 105])
            second = book.create_sheet("Second")
            second.append(["Company", "City", "Count", "Index", "Engineering Count", "Engineering Index"])
            second.append(["Acme Corp", "Copenhagen", 84, None, 20, 114.5])
            third = book.create_sheet("Third")
            third.append(["Company", "City", "Count", "Index"])
            third.append(["Acme Corp", "Aarhus", 30, 105])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(data["companies"], [
            {"company": "Acme Corp", "city": "Copenhagen", "categories": {
                "all_employees": {"count": 84, "index": None},
                "engineering": {"count": 20, "index": 114.5}}},
            {"company": "Acme Corp", "city": "Aarhus", "categories": {
                "all_employees": {"count": 30, "index": 105}}},
        ])
        self.assertEqual(collect_validation_issues(data), ([], []))

    def test_distinct_rows_for_same_location_in_one_sheet_stay_separate(self):
        book = openpyxl.Workbook()
        try:
            sheet = book.active
            sheet.append(["ID", "Company", "City", "Count", "Index"])
            sheet.append(["unit-100", "Acme Corp", "Copenhagen", 32, 98.5])
            sheet.append(["unit-200", "Acme Corp", "Copenhagen", 46, 117.5])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        matches = search_company(data, "Acme Corp", city="Copenhagen")
        self.assertEqual([entry["categories"]["all_employees"] for entry in matches], [
            {"count": 32, "index": 98.5},
            {"count": 46, "index": 117.5},
        ])

    def test_later_sheet_with_repeated_location_keeps_earlier_rows_separate(self):
        book = openpyxl.Workbook()
        try:
            first = book.active
            first.append(["Company", "City", "Engineering Count", "Engineering Index"])
            first.append(["Acme Corp", "Copenhagen", 20, 114.5])
            second = book.create_sheet("Sales")
            second.append(["Company", "City", "Sales Count", "Sales Index"])
            second.append(["Acme Corp", "Copenhagen", 8, 90])
            third = book.create_sheet("All employees")
            third.append(["ID", "Company", "City", "Count", "Index"])
            third.append(["unit-100", "Acme Corp", "Copenhagen", 32, 98.5])
            third.append(["unit-200", "Acme Corp", "Copenhagen", 46, 117.5])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([entry["categories"] for entry in data["companies"]], [
            {"engineering": {"count": 20, "index": 114.5}},
            {"sales": {"count": 8, "index": 90}},
            {"all_employees": {"count": 32, "index": 98.5}},
            {"all_employees": {"count": 46, "index": 117.5}},
        ])

    def test_validation_accepts_multiple_cities_after_cross_sheet_merge(self):
        company = "Rambøll Danmark A/S, Øst"
        book = openpyxl.Workbook()
        try:
            first = book.active
            first.append(["Firmanavn og by", "Antal", "Lønindeks"])
            first.append([f"{company}, København", 500, 108.5])
            first.append([f"{company}, Aarhus", 100, 105])
            second = book.create_sheet("Engineering")
            second.append(["Company", "City", "Engineering Count", "Engineering Index"])
            second.append([company, "København", 20, 114.5])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([entry["city"] for entry in data["companies"]], ["København", "Aarhus"])
        self.assertEqual(collect_validation_issues(data), ([], []))
        matches = search_company(data, company, city="København")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["categories"], {
            "all_employees": {"count": 500, "index": 108.5},
            "engineering": {"count": 20, "index": 114.5},
        })

    def test_workbook_without_salary_headers_fails_without_writing_output(self):
        book = openpyxl.Workbook()
        try:
            book.active.append(["Notes", "Comments"])
            book.active.append(["No salary data", "Just a worksheet"])
            book.save(self.workbook)
        finally:
            book.close()

        result = self.run_converter()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("No data could be parsed", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
