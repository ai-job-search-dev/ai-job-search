"""Run the converter on workbooks whose stored used range is wrong or missing."""
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import zipfile

try:
    import openpyxl
except ImportError:
    openpyxl = None


TOOL = Path(__file__).resolve().parent.parent / "tools" / "convert_salary_excel.py"
SHEET = "xl/worksheets/sheet1.xml"


@unittest.skipUnless(openpyxl, "requires optional openpyxl (installed in CI)")
class DimensionCLI(unittest.TestCase):
    def convert(self, dimension):
        """Convert a three-company table whose sheet XML carries `dimension` as its used range."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            saved = root / "saved.xlsx"
            workbook = root / "salaries.xlsx"
            output = root / "salaries.json"
            book = openpyxl.Workbook()
            try:
                sheet = book.active
                sheet.append(["Salary survey 2025"])
                sheet.append([])
                sheet.append(["Company", "City", "Count", "Index"])
                sheet.append(["Acme Corp", "Aarhus", 12, 105])
                sheet.append(["Other Corp", None, 20, 108])
                sheet.append(["Third Corp", "Odense", 30])
                book.save(saved)
            finally:
                book.close()
            with zipfile.ZipFile(saved) as source, zipfile.ZipFile(workbook, "w") as target:
                for name in source.namelist():
                    data = source.read(name)
                    if name == SHEET:
                        data, replaced = re.subn(rb"<dimension [^>]*/>", dimension, data)
                        self.assertEqual(replaced, 1)
                    target.writestr(name, data)

            result = subprocess.run(
                [sys.executable, str(TOOL), str(workbook), "--output", str(output)],
                cwd=root, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(output.read_text(encoding="utf-8"))["companies"]

    def assert_whole_table(self, dimension):
        self.assertEqual(self.convert(dimension), [
            {"company": "Acme Corp", "city": "Aarhus", "categories": {
                "all_employees": {"count": 12, "index": 105.0}}},
            {"company": "Other Corp", "city": "", "categories": {
                "all_employees": {"count": 20, "index": 108.0}}},
            {"company": "Third Corp", "city": "Odense", "categories": {
                "all_employees": {"count": 30, "index": None}}},
        ])

    def test_used_range_of_one_cell(self):
        self.assert_whole_table(b'<dimension ref="A1"/>')

    def test_used_range_missing_the_last_rows(self):
        self.assert_whole_table(b'<dimension ref="A1:D4"/>')

    def test_used_range_missing_the_last_columns(self):
        self.assert_whole_table(b'<dimension ref="A1:C6"/>')

    def test_used_range_larger_than_the_table(self):
        self.assert_whole_table(b'<dimension ref="A1:Z500"/>')

    def test_no_used_range(self):
        self.assert_whole_table(b"")

    def test_correct_used_range(self):
        self.assert_whole_table(b'<dimension ref="A1:D6"/>')


if __name__ == "__main__":
    unittest.main()
