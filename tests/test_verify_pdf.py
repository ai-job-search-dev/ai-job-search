import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools.verify_pdf import (
    ROOT,
    VerificationError,
    _keyword_pattern,
    build_parser,
    check_dump_target,
    check_keyword_coverage,
    extract_text_layer,
    find_non_ascii_date_ranges,
    find_text_layer_defects,
    format_keyword_summary,
    main,
    normalize_text,
    parse_page_count,
    run_tool,
    verify_pdf,
)


class ParsePageCountTests(unittest.TestCase):
    def test_parses_pdfinfo_page_count(self):
        self.assertEqual(parse_page_count("Title: Example\nPages:          2\n"), 2)

    def test_rejects_output_without_page_count(self):
        with self.assertRaisesRegex(VerificationError, "did not contain a page count"):
            parse_page_count("Title: Example\n")


class NormalizeTextTests(unittest.TestCase):
    """`--contains` must see through what LaTeX does to plain source text.

    Measured on the stock CV compiled with the documented `lualatex` command
    (#385): the apostrophe in `Master's` reaches the text layer as U+2019 and
    the `--` in `2016--2024` as U+2013, so a whitespace-only fold reports both
    keywords missing from a CV that plainly contains them. Under pdflatex
    without T1 font encoding, accents arrive decomposed (`e` + U+0300) instead
    of precomposed (#384).
    """

    def test_folds_curly_apostrophe_to_ascii(self):
        self.assertEqual(normalize_text("Master\u2019s degree"), "Master's degree")
        self.assertEqual(normalize_text("\u2018quoted\u2019"), "'quoted'")

    def test_folds_curly_double_quotes_to_ascii(self):
        self.assertEqual(normalize_text("\u201cSix Sigma\u201d"), '"Six Sigma"')

    def test_folds_en_and_em_dashes_to_hyphen(self):
        self.assertEqual(normalize_text("2016\u20132024"), "2016-2024")
        self.assertEqual(normalize_text("role\u2014title"), "role-title")

    def test_folds_no_break_space_to_space(self):
        self.assertEqual(normalize_text("EUR\u00a0600k"), "EUR 600k")

    def test_folds_decomposed_accents_to_nfc(self):
        decomposed = "Gene\u0300ve Universite\u0301"
        precomposed = "Gen\u00e8ve Universit\u00e9"
        self.assertEqual(normalize_text(decomposed), precomposed)

    def test_still_collapses_whitespace(self):
        self.assertEqual(normalize_text("Professional\n   Experience "), "Professional Experience")

    def test_fold_is_symmetric(self):
        # A user who pastes the curly form from a posting must match an ASCII layer too.
        self.assertEqual(normalize_text("Master\u2019s"), normalize_text("Master's"))


class FindNonAsciiDateRangesTests(unittest.TestCase):
    """The date-range rule reads the raw layer; `--contains` folds and cannot.

    `05-cv-templates.md` documents a Workday import that dropped a role's end
    date because `2016--2024` reaches the text layer as `2016<U+2013>2024`, and
    asks Step 5d to confirm every entry's years are joined by an ASCII hyphen.
    The fold that makes `--contains "2016-2024"` pass on that layer (#458) is
    what makes `--contains` unable to detect it - so this check never folds.

    The newline cases are yang2632's finding on the PR: `\\s*` between year and
    dash also matched a line break, so a heading ending in an ASCII date joined
    a dash that merely opened the next line.
    """

    def test_en_dash_between_years_is_reported_with_its_code_point(self):
        hits = find_non_ascii_date_ranges("Six Sigma Green Belt, 2016\u20132024.\n")
        self.assertEqual(hits, [("Six Sigma Green Belt, 2016\u20132024.", "\u2013")])

    def test_ascii_hyphen_range_is_clean(self):
        self.assertEqual(find_non_ascii_date_ranges("2016-2024\nMar 2016 - Jul 2016\n"), [])

    def test_a_year_on_either_side_of_the_dash_is_enough(self):
        # Month-qualified and open-ended ranges: the year is only on one side.
        for text in ("Mar 2016 \u2013 Jul 2016", "2016 \u2013 Present", "\u2013 2024"):
            with self.subTest(text=text):
                self.assertEqual(len(find_non_ascii_date_ranges(text)), 1)

    def test_other_unicode_dashes_and_the_minus_sign_are_caught(self):
        for dash in ("\u2010", "\u2011", "\u2012", "\u2014", "\u2015", "\u2212"):
            with self.subTest(dash=dash):
                self.assertEqual(find_non_ascii_date_ranges(f"2016{dash}2024")[0][1], dash)

    def test_numeric_range_without_a_year_is_not_a_date(self):
        # 05-cv-templates.md keeps `--` in prose ranges like EUR 600k--1M.
        self.assertEqual(find_non_ascii_date_ranges("EUR 600k\u20131M, 12\u201315 people"), [])

    def test_year_like_digits_inside_a_longer_number_are_not_a_year(self):
        # `2000` sits inside `120000`, `200000`, `12000`, `15000`: a budget or
        # throughput range typed with `--` is not a date and must not fail 5d.
        for text in ("Grew budget DKK 120000\u2013200000", "Scaled ingestion from 12000\u201315000 events/s"):
            with self.subTest(text=text):
                self.assertEqual(find_non_ascii_date_ranges(text), [])

    def test_numeric_range_with_year_shaped_ends_is_a_quantity_not_a_date(self):
        # Four-digit numbers that are not both years: #512 bounded the year but
        # a salary band or a throughput range still read as a date range.
        for text in (
            "Salary EUR 1500\u20132000 per month",
            "Scaled the API to serve 2000\u20135000 requests per second",
            "Grew users from 2000\u20135000",
            "Budget 1.5\u20132.0M, headcount 20\u201325",
        ):
            with self.subTest(text=text):
                self.assertEqual(find_non_ascii_date_ranges(text), [])

    def test_attached_currency_symbols_make_numeric_ranges_quantities(self):
        # The real PDF CLI previously reported these budget amounts as dates.
        # Currency symbols identify amounts even when both values resemble years.
        for symbol in ("€", "£", "$", "¥"):
            for text in (f"Budget {symbol}2000–{symbol}5000 per month",
                         f"Budget 1500{symbol}–2000{symbol} per month",
                         f"Budget {symbol}2000–{symbol}2024 per month"):
                with self.subTest(text=text):
                    self.assertEqual(find_non_ascii_date_ranges(text), [])

    def test_numerically_formatted_date_ranges_are_still_caught(self):
        # A composite token (slashed, dotted, hyphenated) is not a bare number,
        # so the quantity rule does not apply and the year rule still fires.
        # These are the Workday-drops-the-date shape the flag exists for.
        for text in (
            "03/2016\u201307/2024",
            "01.2016 \u2013 12.2024",
            "2016-03\u20132024-07",
            "2016/17\u20132018/19",
            "2016/03\u20132024/07",
            "01.03.2016\u201331.07.2024",
            "2016\u201307/2024",
        ):
            with self.subTest(text=text):
                self.assertEqual(len(find_non_ascii_date_ranges(text)), 1)

    def test_year_and_two_digit_year_is_a_date_range(self):
        # The academic-year and season form, caught before the quantity rule
        # (#533) and suppressed by it because `17` is a bare non-year number.
        for text in ("MSc Physics, 2016\u201317", "Sep 2016\u201317", "2019\u201320 season", "2016 \u2013 17"):
            with self.subTest(text=text):
                self.assertEqual(len(find_non_ascii_date_ranges(text)), 1)

    def test_two_digit_number_before_a_year_is_still_a_quantity(self):
        # Only year-first is the date form; `17-2016` is not a date anyone writes.
        self.assertEqual(find_non_ascii_date_ranges("items 17\u20132016"), [])

    def test_two_years_joined_by_a_dash_are_still_a_date_range(self):
        for text in ("2016\u20132024", "1990\u20132010 programme", "Roles 2000\u20132024"):
            with self.subTest(text=text):
                self.assertEqual(len(find_non_ascii_date_ranges(text)), 1)

    def test_a_standalone_year_next_to_a_longer_number_is_still_caught(self):
        self.assertEqual(find_non_ascii_date_ranges("2016\u20132024 (120000 users)")[0][1], "\u2013")

    def test_year_ending_a_line_is_not_joined_to_the_next_lines_dash(self):
        text = "Heading 1988-1994\n\u2013 note\n"
        self.assertEqual(find_non_ascii_date_ranges(text), [])

    def test_dash_ending_a_line_is_not_joined_to_the_next_lines_year(self):
        text = "Six Sigma \u2013\n2016 onwards\n"
        self.assertEqual(find_non_ascii_date_ranges(text), [])

    def test_same_line_spaces_around_the_dash_are_still_caught(self):
        self.assertEqual(len(find_non_ascii_date_ranges("1988 \u2013 1994")), 1)

    def test_hits_are_reported_in_document_order_one_per_range(self):
        text = "2016\u20132024 role\nmore text\nJan 2010 \u2013 Dec 2012 degree\n"
        self.assertEqual(
            [line for line, _ in find_non_ascii_date_ranges(text)],
            ["2016\u20132024 role", "Jan 2010 \u2013 Dec 2012 degree"],
        )


class VerifyPdfTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.pdf = Path(self.temp_dir.name) / "example.pdf"
        self.pdf.touch()

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_accepts_expected_pages_and_text(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = [
            "Professional\nExperience   [your.email@example.com]\n",
            "Pages:          2\n",
        ]

        verify_pdf(
            self.pdf,
            expected_pages=2,
            min_chars=20,
            required_text=("Professional Experience", "[your.email@example.com]"),
        )

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_rejects_wrong_page_count(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = ["ok", "Pages:          3\n"]

        with self.assertRaisesRegex(VerificationError, "expected 2 page.*found 3"):
            verify_pdf(self.pdf, expected_pages=2)

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_rejects_too_little_extractable_text(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = ["short", "Pages:          1\n"]

        with self.assertRaisesRegex(VerificationError, "expected at least 20"):
            verify_pdf(self.pdf, min_chars=20)

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_rejects_missing_required_text(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = [
            "Readable text, but not the expected section.",
            "Pages:          1\n",
        ]

        with self.assertRaisesRegex(VerificationError, "Professional Experience"):
            verify_pdf(self.pdf, required_text=("Professional Experience",))

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_required_text_matches_latex_typographic_substitutions(self, mock_run_tool, _pypdf):
        # What the stock template's lualatex text layer actually contains for the
        # source `Master's degree ... 2016--2024` (code points measured, see class
        # docstring of NormalizeTextTests).
        mock_run_tool.side_effect = [
            "Master\u2019s degree in Statistics. Six Sigma Green Belt, 2016\u20132024.\n",
            "Pages:          1\n",
        ]

        verify_pdf(self.pdf, required_text=("Master's degree", "2016-2024"))

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_required_text_matches_decomposed_pdflatex_accents(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = [
            "Universite\u0301 de Gene\u0300ve\n",  # pdflatex without T1 fontenc
            "Pages:          1\n",
        ]

        verify_pdf(self.pdf, required_text=("Universit\u00e9 de Gen\u00e8ve",))

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_dump_text_keeps_the_raw_layer_unfolded(self, mock_run_tool, _pypdf):
        # The fold is comparison-time only: the ATS parser sees the raw layer, and
        # the date-range rule in 05-cv-templates.md needs the en-dash visible here.
        mock_run_tool.side_effect = ["2016\u20132024\n", "Pages:          1\n"]
        dump = Path(self.temp_dir.name) / "dump.txt"

        verify_pdf(self.pdf, required_text=("2016-2024",), dump_text=dump)

        self.assertEqual(dump.read_text(encoding="utf-8"), "2016\u20132024\n")

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_ascii_dates_rejects_the_en_dash_range_that_contains_accepts(self, mock_run_tool, _pypdf):
        # The same layer, two verdicts: --contains folds U+2013 to "-" and passes;
        # --ascii-dates reads the raw layer and fails, naming the code point.
        layer = "Role Title 2016\u20132024\n"
        mock_run_tool.side_effect = [layer, "Pages:          1\n", layer, "Pages:          1\n"]

        verify_pdf(self.pdf, required_text=("2016-2024",))

        with self.assertRaisesRegex(VerificationError, r"U\+2013.*2016\u20132024"):
            verify_pdf(self.pdf, required_text=("2016-2024",), ascii_dates=True)

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_ascii_dates_accepts_hyphen_ranges(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = ["Role Title 2016-2024\nMar 2016 - Jul 2016\n", "Pages:          1\n"]

        verify_pdf(self.pdf, ascii_dates=True)

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_ascii_dates_still_writes_the_dump_before_failing(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = ["2016\u20132024\n", "Pages:          1\n"]
        dump = Path(self.temp_dir.name) / "dump.txt"

        with self.assertRaises(VerificationError):
            verify_pdf(self.pdf, dump_text=dump, ascii_dates=True)

        self.assertEqual(dump.read_text(encoding="utf-8"), "2016\u20132024\n")

    def test_ascii_dates_flag_is_off_by_default_and_parses(self):
        self.assertFalse(build_parser().parse_args(["x.pdf"]).ascii_dates)
        self.assertTrue(build_parser().parse_args(["x.pdf", "--ascii-dates"]).ascii_dates)

    def test_rejects_missing_pdf(self):
        with self.assertRaisesRegex(VerificationError, "PDF does not exist"):
            verify_pdf(Path(self.temp_dir.name) / "missing.pdf")

    @patch("tools.verify_pdf._extract_pypdf", return_value=("Hello ATS body", 1))
    def test_pypdf_is_preferred_over_poppler(self, _pypdf):
        text, pages, extractor = extract_text_layer(self.pdf)
        self.assertEqual(extractor, "pypdf")
        self.assertEqual(text, "Hello ATS body")
        self.assertEqual(pages, 1)

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_falls_back_to_pdftotext(self, mock_run_tool, _pypdf):
        mock_run_tool.side_effect = ["poppler text", "Pages:          2\n"]
        text, pages, extractor = extract_text_layer(self.pdf)
        self.assertEqual(extractor, "pdftotext")
        self.assertEqual(text, "poppler text")
        self.assertEqual(pages, 2)
        self.assertEqual(mock_run_tool.call_args_list[0][0][0][:3], ["pdftotext", "-layout", "-enc"])


class RunToolTests(unittest.TestCase):
    @patch("tools.verify_pdf.subprocess.run", side_effect=FileNotFoundError)
    def test_reports_missing_poppler_command(self, _mock_run):
        with self.assertRaisesRegex(VerificationError, "pip install pypdf"):
            run_tool(["pdftotext", "example.pdf", "-"])

    @patch("tools.verify_pdf.subprocess.run")
    def test_reports_unreadable_pdf(self, mock_run):
        mock_run.side_effect = subprocess.CalledProcessError(
            1, ["pdfinfo", "example.pdf"], stderr="invalid PDF"
        )

        with self.assertRaisesRegex(VerificationError, "invalid PDF"):
            run_tool(["pdfinfo", "example.pdf"])


class DumpTargetTests(unittest.TestCase):
    """`.claude/settings.json` pre-approves verify_pdf.py with any arguments, so
    `--dump-text` was a prompt-free write to any path on disk (it also created
    missing parent directories). The CLI now writes only a .txt under the
    repo's cv/ or cover_letters/, the place apply.md Step 5d documents."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        (self.root / "cv").mkdir()

    def test_documented_target_is_allowed(self):
        self.assertIsNone(check_dump_target(self.root / "cv" / "main_acme_analyst.txt", self.root))
        self.assertIsNone(check_dump_target(ROOT / "cv" / "main_acme_analyst.txt"))

    def test_targets_outside_the_output_dirs_are_refused(self):
        outside = Path(self.temp_dir.name).parent / "elsewhere.txt"
        for path, reason in [
            (outside, "inside this repo's cv/"),
            (self.root / "tools" / "notes.txt", "inside this repo's cv/"),
            (self.root / "cv" / ".." / "tools" / "x.txt", "inside this repo's cv/"),
            (self.root / "cv" / "main_acme.py", "must name a .txt file"),
            (Path.home() / ".zshrc", "must name a .txt file"),
        ]:
            with self.subTest(path=path):
                self.assertIn(reason, check_dump_target(path, self.root))

    def test_symlink_out_of_cv_is_refused(self):
        link = self.root / "cv" / "main_acme.txt"
        try:
            link.symlink_to(self.root / "outside.txt")
        except OSError as exc:  # Windows without Developer Mode or admin rights (WinError 1314)
            self.skipTest(f"cannot create symlinks here: {exc}")
        self.assertEqual(check_dump_target(link, self.root), "must not be a symlink")

    @patch("tools.verify_pdf.verify_pdf")
    def test_cli_refuses_before_extracting_or_writing(self, mock_verify):
        target = Path(self.temp_dir.name) / "victim" / "rc.txt"
        with patch("sys.stderr"):
            code = main(["cv/main_example.pdf", "--dump-text", str(target)])
        self.assertEqual(code, 1)
        mock_verify.assert_not_called()
        self.assertFalse(target.parent.exists(), "the CLI must not create the parent directory")


def _pdf_escape(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_minimal_pdf(lines):
    """Build a minimal valid 1-page PDF containing ASCII text lines."""
    stream_ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            stream_ops.append("0 -16 Td")
        stream_ops.append(f"({_pdf_escape(line)}) Tj")
    stream_ops.append("ET")
    stream_bytes = ("\n".join(stream_ops) + "\n").encode("ascii")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        ),
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


class FindTextLayerDefectsTests(unittest.TestCase):
    def test_clean_stock_like_text_with_icon_glyph_names_has_no_defects(self):
        text = (
            "MOBILE-ALT [+45 12 34 56 78] \u2022 Envelope [your.email@example.com]\n"
            "Professional Experience\n"
            "Senior Analyst, 2020-2024 - Built Python & SQL analytics pipelines.\n"
            "Universit\u00e9 de Gen\u00e8ve\n"
        )
        self.assertEqual(
            find_text_layer_defects(text),
            {
                "cid_tokens": {"count": 0, "excerpts": []},
                "replacement_chars": {"count": 0, "excerpts": []},
            },
        )

    def test_detects_cid_tokens_case_insensitively_with_counts_and_excerpts(self):
        text = (
            "Skills: (cid:42) Python (CID:7)\n"
            "Clean line\n"
            "Summary: (Cid:128) analytics\n"
        )
        defects = find_text_layer_defects(text)
        self.assertEqual(defects["cid_tokens"]["count"], 3)
        self.assertEqual(
            defects["cid_tokens"]["excerpts"],
            ["Skills: (cid:42) Python (CID:7)", "Summary: (Cid:128) analytics"],
        )
        self.assertEqual(defects["replacement_chars"], {"count": 0, "excerpts": []})

    def test_detects_unicode_replacement_characters(self):
        text = "Header\nLed \ufffd\ufffd migration\nBuilt \ufffd pipeline\n"
        defects = find_text_layer_defects(text)
        self.assertEqual(defects["cid_tokens"], {"count": 0, "excerpts": []})
        self.assertEqual(defects["replacement_chars"]["count"], 3)
        self.assertEqual(
            defects["replacement_chars"]["excerpts"],
            ["Led \ufffd\ufffd migration", "Built \ufffd pipeline"],
        )

    def test_non_cid_parentheticals_are_not_flagged(self):
        text = "Reference (id:42) and (cid:abc) and cid:42 without parens\n"
        defects = find_text_layer_defects(text)
        self.assertEqual(defects["cid_tokens"]["count"], 0)
        self.assertEqual(defects["replacement_chars"]["count"], 0)

    def test_long_line_excerpt_is_bounded_and_preserves_defect(self):
        long_cid = ("A" * 110) + " (cid:99) trailing"
        long_repl = ("B" * 110) + " \ufffd trailing"
        defects = find_text_layer_defects(f"{long_cid}\n{long_repl}\n")
        cid_excerpt = defects["cid_tokens"]["excerpts"][0]
        repl_excerpt = defects["replacement_chars"]["excerpts"][0]
        self.assertLessEqual(len(cid_excerpt), 80)
        self.assertIn("(cid:99)", cid_excerpt)
        self.assertLessEqual(len(repl_excerpt), 80)
        self.assertIn("\ufffd", repl_excerpt)


class KeywordCoverageTests(unittest.TestCase):
    def test_technical_symbol_tokens_match_without_false_positives(self):
        text = "Systems: C++, C#/.NET, Node.js, CI/CD pipelines, and machine\n  learning."
        result = check_keyword_coverage(
            text,
            ["C++", "C#", ".NET", "Node.js", "CI/CD", "machine learning", "Rust"],
        )
        self.assertEqual(
            result["covered"],
            ["C++", "C#", ".NET", "Node.js", "CI/CD", "machine learning"],
        )
        self.assertEqual(result["missing"], ["Rust"])
        self.assertEqual(result["total"], 7)
        self.assertEqual(result["coverage_pct"], 85.7)

    def test_word_boundaries_reject_substring_false_positives(self):
        text = (
            "Google Cloud, Golang, REST APIs, React, HR analytics, NoSQL, PostgreSQL, "
            "C++ and C#, contact@example.net, Node.jsx, metadata pipeline"
        )
        result = check_keyword_coverage(
            text,
            ["Go", "R", "SQL", "C", ".NET", "Node.js", "data pipeline"],
        )
        self.assertEqual(result["covered"], [])
        self.assertEqual(
            result["missing"],
            ["Go", "R", "SQL", "C", ".NET", "Node.js", "data pipeline"],
        )
        self.assertEqual(result["coverage_pct"], 0.0)

    def test_standalone_short_tokens_match_with_common_separators(self):
        text = "Languages: Go, R/Python, C/C++, SQL and NoSQL, (.NET), C++"
        result = check_keyword_coverage(text, ["Go", "R", "C", "SQL", ".NET", "C++"])
        self.assertEqual(result["covered"], ["Go", "R", "C", "SQL", ".NET", "C++"])
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["coverage_pct"], 100.0)

    def test_symbol_boundary_rejects_repeated_trailing_or_leading_symbols(self):
        text = "C+++ C## ..NET xC++ ObjectiveC#"
        result = check_keyword_coverage(text, ["C++", "C#", ".NET"])
        self.assertEqual(result["covered"], [])
        self.assertEqual(result["missing"], ["C++", "C#", ".NET"])

    def test_typographic_and_nfc_folding_in_keyword_matching(self):
        text = "Master\u2019s degree at Universite\u0301 de Gene\u0300ve (2016\u20132024)"
        result = check_keyword_coverage(
            text,
            ["Master's degree", "Universit\u00e9 de Gen\u00e8ve", "2016-2024"],
        )
        self.assertEqual(
            result["covered"],
            ["Master's degree", "Universit\u00e9 de Gen\u00e8ve", "2016-2024"],
        )
        self.assertEqual(result["missing"], [])

    def test_deduplicates_case_insensitively_preserving_caller_order_and_skips_blanks(self):
        text = "Experienced in Python and data pipeline engineering."
        result = check_keyword_coverage(
            text,
            ["Python", "data  pipeline", "python", "  PYTHON ", "", "   ", "Rust", "rust"],
        )
        self.assertEqual(result["covered"], ["Python", "data pipeline"])
        self.assertEqual(result["missing"], ["Rust"])
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["coverage_pct"], 66.7)

    def test_empty_keywords_returns_null_percentage(self):
        result = check_keyword_coverage("Python SQL", [])
        self.assertEqual(
            result,
            {"covered": [], "missing": [], "unchecked": [], "total": 0, "coverage_pct": None},
        )
        self.assertEqual(format_keyword_summary(result), "Keywords: 0/0")

    def test_keyword_pattern_rejects_empty_term(self):
        with self.assertRaises(ValueError):
            _keyword_pattern("   ")


class VerifyPdfNewChecksAndCliTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.pdf = Path(self.temp_dir.name) / "example.pdf"
        self.pdf.touch()

    def test_new_flags_parse_with_safe_defaults(self):
        default_args = build_parser().parse_args(["x.pdf"])
        self.assertFalse(default_args.check_text_layer)
        self.assertEqual(default_args.keyword, [])
        self.assertFalse(default_args.json)

        parsed = build_parser().parse_args(
            ["x.pdf", "--check-text-layer", "--keyword", "Python", "--keyword", "C++", "--json"]
        )
        self.assertTrue(parsed.check_text_layer)
        self.assertEqual(parsed.keyword, ["Python", "C++"])
        self.assertTrue(parsed.json)

    @patch("tools.verify_pdf._extract_pypdf", return_value=None)
    @patch("tools.verify_pdf.run_tool")
    def test_check_text_layer_rejects_cid_and_replacement_chars_and_writes_dump_first(
        self, mock_run_tool, _pypdf
    ):
        layer = "Skills: (cid:42) Python\nSummary: Led \ufffd team\n"
        mock_run_tool.side_effect = [layer, "Pages:          1\n", layer, "Pages:          1\n"]
        dump = Path(self.temp_dir.name) / "dump.txt"

        # Default (check_text_layer=False) stays backward-compatible.
        verify_pdf(self.pdf)

        with self.assertRaisesRegex(
            VerificationError,
            r"1 \(cid:NNN\) token\(s\).*\(cid:42\).*1 U\+FFFD replacement character\(s\)",
        ):
            verify_pdf(self.pdf, dump_text=dump, check_text_layer=True)

        self.assertEqual(dump.read_text(encoding="utf-8"), layer)

    @patch("tools.verify_pdf._extract_pypdf", return_value=("Python and C++ engineer", 2))
    def test_cli_keyword_is_advisory_and_exits_zero_on_missing_terms(self, _pypdf):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [str(self.pdf), "--keyword", "Python", "--keyword", "C++", "--keyword", "Rust"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("Verified", lines[0])
        self.assertEqual(
            lines[1],
            "Keywords: 2/3 (66.7%) - covered: Python, C++; missing: Rust",
        )

    @patch("tools.verify_pdf._extract_pypdf", return_value=("Python and C++ engineer", 2))
    def test_cli_without_keywords_keeps_single_line_output(self, _pypdf):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(self.pdf)])
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(
            out.getvalue().splitlines(),
            [f"Verified {self.pdf} (extractor: pypdf, pages: 2)"],
        )

    @patch("tools.verify_pdf._extract_pypdf", return_value=("Python and C++ engineer", 2))
    def test_cli_json_pass_report_schema(self, _pypdf):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [
                    str(self.pdf),
                    "--pages",
                    "2",
                    "--check-text-layer",
                    "--keyword",
                    "Python",
                    "--keyword",
                    "Rust",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        payload = json.loads(out.getvalue())
        self.assertEqual(
            set(payload.keys()),
            {
                "pdf",
                "extractor",
                "pages",
                "chars",
                "passed",
                "errors",
                "text_layer_defects",
                "keywords",
            },
        )
        self.assertEqual(payload["pdf"], str(self.pdf))
        self.assertEqual(payload["extractor"], "pypdf")
        self.assertEqual(payload["pages"], 2)
        self.assertEqual(payload["chars"], len("Python and C++ engineer"))
        self.assertTrue(payload["passed"])
        self.assertEqual(payload["errors"], [])
        self.assertEqual(
            payload["text_layer_defects"],
            {
                "cid_tokens": {"count": 0, "excerpts": []},
                "replacement_chars": {"count": 0, "excerpts": []},
            },
        )
        self.assertEqual(
            payload["keywords"],
            {
                "covered": ["Python"],
                "missing": ["Rust"],
                "unchecked": [],
                "total": 2,
                "coverage_pct": 50.0,
            },
        )

    @patch(
        "tools.verify_pdf._extract_pypdf",
        return_value=("Skills: (cid:42) Python\nSummary: \ufffd\n", 1),
    )
    def test_cli_json_fail_report_exits_one_and_preserves_keywords_and_defects(self, _pypdf):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [
                    str(self.pdf),
                    "--pages",
                    "2",
                    "--check-text-layer",
                    "--keyword",
                    "Python",
                    "--keyword",
                    "Rust",
                    "--json",
                ]
            )
        self.assertEqual(code, 1)
        self.assertEqual(err.getvalue(), "")
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["passed"])
        self.assertEqual(len(payload["errors"]), 2)
        self.assertEqual(payload["text_layer_defects"]["cid_tokens"]["count"], 1)
        self.assertEqual(payload["text_layer_defects"]["replacement_chars"]["count"], 1)
        self.assertEqual(payload["keywords"]["covered"], ["Python"])
        self.assertEqual(payload["keywords"]["missing"], ["Rust"])

    def test_cli_json_reports_missing_pdf_and_refused_dump_target(self):
        missing = Path(self.temp_dir.name) / "missing.pdf"
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(missing), "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["passed"])
        self.assertIsNone(payload["extractor"])
        self.assertIsNone(payload["pages"])
        self.assertTrue(any("PDF does not exist" in e for e in payload["errors"]))

        bad_dump = Path(self.temp_dir.name) / "outside" / "dump.txt"
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(self.pdf), "--dump-text", str(bad_dump), "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["passed"])
        self.assertTrue(any("--dump-text" in e for e in payload["errors"]))
        self.assertFalse(bad_dump.parent.exists())

    def test_cli_json_keeps_requested_keywords_when_no_text_layer_was_read(self):
        expected = {
            "covered": [],
            "missing": [],
            "unchecked": ["Python", "C++"],
            "total": 2,
            "coverage_pct": None,
        }
        keyword_args = ["--keyword", "Python", "--keyword", "C++", "--keyword", "python"]

        missing = Path(self.temp_dir.name) / "missing.pdf"
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(missing), *keyword_args, "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["keywords"], expected)

        bad_dump = Path(self.temp_dir.name) / "outside" / "dump.txt"
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(self.pdf), "--dump-text", str(bad_dump), *keyword_args, "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["keywords"], expected)

        out = io.StringIO()
        with patch("tools.verify_pdf._extract_pypdf", return_value=None), patch(
            "tools.verify_pdf.run_tool", side_effect=VerificationError("pdftotext not found")
        ), redirect_stdout(out):
            code = main([str(self.pdf), *keyword_args, "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertIn("pdftotext not found", payload["errors"][0])
        self.assertEqual(payload["keywords"], expected)

    @patch(
        "tools.verify_pdf._extract_pypdf",
        return_value=("Skills: (cid:42) Python\nSummary: \ufffd\n", 1),
    )
    def test_cli_plain_output_forwards_check_text_layer(self, _pypdf):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(self.pdf)])
        self.assertEqual(code, 0, "without the flag the defects are not checked")

        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(self.pdf), "--check-text-layer"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertRegex(
            err.getvalue(),
            r"1 \(cid:NNN\) token\(s\).*1 U\+FFFD replacement character\(s\)",
        )

    def test_subprocess_cli_json_writes_utf8_under_legacy_cp1252_stdout(self):
        driver = Path(self.temp_dir.name) / "drive_verify_pdf.py"
        driver.write_text(
            "import sys\n"
            "from unittest.mock import patch\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from tools import verify_pdf as vp\n"
            "with patch.object(vp, '_extract_pypdf', return_value=('Universit\u00e9 \u017babka Python', 1)):\n"
            f"    sys.exit(vp.main([{str(self.pdf)!r}, '--keyword', 'Universit\u00e9', '--keyword', '\u017babka', '--json']))\n",
            encoding="utf-8",
        )
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        proc = subprocess.run(
            [sys.executable, str(driver)],
            env=env,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.assertNotIn(b"UnicodeEncodeError", proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertTrue(payload["passed"])
        self.assertEqual(payload["keywords"]["covered"], ["Universit\u00e9", "\u017babka"])

    @unittest.skipUnless(
        shutil.which("pdftotext") and shutil.which("pdfinfo"),
        "requires Poppler pdftotext and pdfinfo",
    )
    def test_real_pdf_subprocess_detects_cid_defect_and_checks_keywords(self):
        corrupted = Path(self.temp_dir.name) / "corrupted.pdf"
        corrupted.write_bytes(
            _make_minimal_pdf(["Skills: (cid:42) Python, C++, Google Cloud, NoSQL"])
        )

        # Without --check-text-layer, existing CLI behavior still exits 0.
        baseline = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "verify_pdf.py"), str(corrupted)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(baseline.returncode, 0, baseline.stderr)

        # With --check-text-layer, the CLI catches the real extracted (cid:42) token.
        checked = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "verify_pdf.py"),
                str(corrupted),
                "--check-text-layer",
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(checked.returncode, 1)
        payload = json.loads(checked.stdout)
        self.assertFalse(payload["passed"])
        self.assertEqual(payload["text_layer_defects"]["cid_tokens"]["count"], 1)
        self.assertIn("(cid:42)", payload["text_layer_defects"]["cid_tokens"]["excerpts"][0])

        # Clean PDF passes --check-text-layer and reports boundary-safe keyword coverage.
        clean = Path(self.temp_dir.name) / "clean.pdf"
        clean.write_bytes(
            _make_minimal_pdf(
                [
                    "Professional Experience 2020-2024",
                    "Skills: Python, C++, Google Cloud, NoSQL, Node.js, CI/CD",
                ]
            )
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "verify_pdf.py"),
                str(clean),
                "--pages",
                "1",
                "--ascii-dates",
                "--check-text-layer",
                "--keyword",
                "Python",
                "--keyword",
                "C++",
                "--keyword",
                "Node.js",
                "--keyword",
                "CI/CD",
                "--keyword",
                "Go",
                "--keyword",
                "SQL",
                "--keyword",
                "Rust",
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["passed"])
        self.assertEqual(report["keywords"]["covered"], ["Python", "C++", "Node.js", "CI/CD"])
        self.assertEqual(report["keywords"]["missing"], ["Go", "SQL", "Rust"])
        self.assertEqual(report["keywords"]["total"], 7)
        self.assertEqual(report["keywords"]["coverage_pct"], 57.1)


class ApplyStep5dWiringTests(unittest.TestCase):
    def test_step_5d_invokes_check_text_layer_and_documents_keyword_flag(self):
        apply_text = (ROOT / ".claude" / "commands" / "apply.md").read_text(encoding="utf-8")
        heading = "### 5d. ATS & keyword verification (CV)"
        start = apply_text.index(heading) + len(heading)
        rest = apply_text[start:]
        end = re.search(r"^#{1,4} ", rest, re.MULTILINE)
        step_5d = rest[: end.start()] if end else rest

        self.assertIn(
            "python3 tools/verify_pdf.py cv/main_<company>_<role>.pdf "
            "--ascii-dates --check-text-layer --dump-text cv/main_<company>_<role>.txt",
            step_5d,
        )
        self.assertIn("--keyword", step_5d)
        self.assertRegex(step_5d, r"python3 tools/verify_pdf\.py .*--keyword")


if __name__ == "__main__":
    unittest.main()
