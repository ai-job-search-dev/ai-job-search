#!/usr/bin/env python3
"""Verify that a generated PDF has the expected pages and extractable text.

Text-layer extraction tries pypdf (BSD, optional `pip install pypdf`) first,
then Poppler `pdftotext` if pypdf is missing, raises, or returns zero
extractable characters. Poppler remains the fallback.

`--contains` compares after `normalize_text()` has folded both sides: whitespace,
Unicode normalization form (NFC), and the typographic substitutions LaTeX makes to
the source text. The fold is comparison-time only - the `--dump-text` output stays
the raw text layer an ATS parser actually sees.

`--ascii-dates` is the one check that deliberately does NOT fold: it scans the raw
layer for a year joined to a Unicode dash - the en-dash LaTeX makes from `--`, which
a Workday import dropped along with the date (`05-cv-templates.md`, "Date fields
must be ASCII ranges") - and fails naming each hit with its code point.

`--check-text-layer` also reads the raw layer, failing when `(cid:NNN)` fallback
glyph tokens or `U+FFFD` Unicode replacement characters appear.

`--keyword` checks advisory keyword coverage against `normalize_text()` output using
case-insensitive, punctuation-safe token boundaries and never exits non-zero on
missing terms. `--json` emits a structured UTF-8 report on stdout.
"""

import argparse
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent

# `.claude/settings.json` pre-approves this tool with any arguments, so where
# `--dump-text` may write is part of that permission. The workflow only dumps a
# CV's text layer beside it (`apply.md` Step 5d writes `cv/main_<company>_<role>.txt`);
# a path anywhere else - a shell rc file, a script the allowlist runs - would be
# an overwrite nobody was asked about.
DUMP_TEXT_DIRS = ("cv", "cover_letters")


class VerificationError(Exception):
    """Raised when a generated PDF does not satisfy its checks."""


def check_dump_target(path, root=ROOT):
    """Return why `--dump-text` may not write to `path`, or None if it may."""
    path = Path(path)
    if path.suffix != ".txt":
        return "must name a .txt file"
    if path.is_symlink():
        return "must not be a symlink"
    parent = path.resolve().parent
    if not any(parent.is_relative_to((root / d).resolve()) for d in DUMP_TEXT_DIRS):
        return "must be inside this repo's " + " or ".join(f"{d}/" for d in DUMP_TEXT_DIRS)
    return None


def run_tool(command):
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        ).stdout
    except FileNotFoundError as exc:
        raise VerificationError(
            f"required command '{command[0]}' was not found. "
            "Install pypdf (`pip install pypdf`) or poppler-utils "
            "(macOS: brew install poppler, Debian/Ubuntu: apt install poppler-utils, "
            "Windows: choco install poppler)"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or (exc.stdout or "").strip()
        detail = detail or "command failed"
        raise VerificationError(f"{command[0]} could not read the PDF: {detail}") from exc


def parse_page_count(pdfinfo_output):
    match = re.search(r"^Pages:\s+(\d+)\s*$", pdfinfo_output, re.MULTILINE)
    if not match:
        raise VerificationError("pdfinfo output did not contain a page count")
    return int(match.group(1))


# Typographic substitutions the moderncv/cover.cls templates produce from plain
# source text, mapped back to what a user types into --contains. LaTeX ligatures
# ' into U+2019 and -- into U+2013, so "Master's degree" and "2016-2024" are
# absent from the text layer of a CV that plainly contains them (#385). Applied
# to both sides of the comparison; the extracted dump is never rewritten.
TYPOGRAPHIC_FOLDS = str.maketrans(
    {
        "\u2018": "'",  # ` -> quoteleft
        "\u2019": "'",  # ' -> quoteright (the possessive apostrophe)
        "\u201c": '"',  # `` -> quotedblleft
        "\u201d": '"',  # '' -> quotedblright
        "\u2013": "-",  # -- -> endash (the \cventry date-range case)
        "\u2014": "-",  # --- -> emdash
        "\u00a0": " ",  # ~ -> no-break space
    }
)


def normalize_text(text):
    """Fold a string for comparison: NFC, typographic punctuation, whitespace.

    NFC covers the pdflatex text layer, which without T1 font encoding stores
    accented letters decomposed (`e` + U+0300) while a user types them
    precomposed (U+00E8); both forms fold to the same string (#384). The fold
    applies to what is compared, never to what is dumped: the date-range rule in
    `05-cv-templates.md` still needs the raw en-dash visible in `--dump-text`.
    """
    text = unicodedata.normalize("NFC", text).translate(TYPOGRAPHIC_FOLDS)
    return " ".join(text.split())


# Dash-like code points a year must never be joined to in a date range. U+2013 is
# what LaTeX makes from `--` and what the documented Workday import dropped; the
# rest are the other Unicode dashes and the minus sign, which a parser that splits
# a range only on U+002D treats the same way.
NON_ASCII_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
# A year is four digits standing alone: without the digit boundaries, `2000`
# inside `120000` or `12000` made a budget or throughput range read as a date.
_YEAR = r"(?<!\d)(?:19|20)\d{2}(?!\d)"
# Horizontal whitespace only between the year and the dash: `\s*` also matched
# a newline, so a year ending one line joined a dash opening the next (a bullet,
# a wrapped prose line) and an ASCII date was reported as U+2013.
NON_ASCII_DATE_RANGE = re.compile(
    rf"{_YEAR}[^\S\n]*[{NON_ASCII_DASHES}]|[{NON_ASCII_DASHES}][^\S\n]*{_YEAR}"
)
# The whitespace-delimited tokens touching the dash on either side. A range whose
# two ends are both BARE numbers is a date only when both are years: `EUR 1500-2000`
# and `2000-5000 requests/s` are quantities that happen to contain a year-shaped
# number, and the guide tells users to keep `--` in exactly those. A composite
# token (`03/2016`, `01.2016`, `2016-03`, `2016/17`) is not a bare number, so a
# numerically formatted date range still falls through to the year rule.
_TOKEN_BEFORE = re.compile(r"(\S+)[^\S\n]*$")
_TOKEN_AFTER = re.compile(r"^[^\S\n]*(\S+)")
_BARE_NUMBER = re.compile(r"\d+(?:[.,]\d+)*[kKmM%]?")
_BARE_YEAR = re.compile(r"(?:19|20)\d{2}")
_OUTER_PUNCTUATION = ".,;:!?()[]{}\"'"


def _bare_number(token):
    """The token with outer punctuation stripped, if it is a bare number, else None.

    A dotted or comma-separated token whose groups include a year (`01.2016`,
    `31.07.2024`) is a date written numerically, not a quantity, and is left to
    the year rule; `1,234.56` and `2.0M` have no year group and stay numbers.
    """
    core = token.strip(_OUTER_PUNCTUATION)
    if not _BARE_NUMBER.fullmatch(core):
        return None
    groups = re.split(r"[.,]", core.rstrip("kKmM%"))
    if len(groups) > 1 and any(_BARE_YEAR.fullmatch(g) for g in groups):
        return None
    return core


def _currency_amount(token):
    """A numeric amount with an attached Unicode currency symbol, or None."""
    core = token.strip(_OUTER_PUNCTUATION)
    if core and unicodedata.category(core[0]) == "Sc":
        core = core[1:]
    elif core and unicodedata.category(core[-1]) == "Sc":
        core = core[:-1]
    else:
        return None
    return core if _BARE_NUMBER.fullmatch(core) else None


_TWO_DIGIT_YEAR = re.compile(r"\d{2}")


def _quantity_range(line, dash_index):
    """True when both sides of the dash are bare numbers and not a date pair.

    A date pair is two years (`2016-2024`) or a year and a two-digit year
    (`2016-17`, `2019-20`): the short form is how academic years and seasons
    are written, and it was caught before the quantity rule existed. Anything
    else with bare numbers on both sides is a quantity (`1500-2000`,
    `2000-5000`) and is left alone. An attached currency symbol makes a
    numeric pair an amount range, even when both amounts resemble years.
    """
    before = _TOKEN_BEFORE.search(line[:dash_index])
    after = _TOKEN_AFTER.search(line[dash_index + 1 :])
    if not before or not after:
        return False
    left_money, right_money = _currency_amount(before.group(1)), _currency_amount(after.group(1))
    left, right = left_money or _bare_number(before.group(1)), right_money or _bare_number(after.group(1))
    if left_money is not None or right_money is not None:
        return left is not None and right is not None
    if left is None or right is None:
        return False
    if _BARE_YEAR.fullmatch(left) and (_BARE_YEAR.fullmatch(right) or _TWO_DIGIT_YEAR.fullmatch(right)):
        return False
    return True


def find_non_ascii_date_ranges(text):
    """Return (line, dash) for every year joined to a non-ASCII dash in raw text.

    Works on the raw text layer, never on `normalize_text()` output: the fold
    maps U+2013 back to `-` so `--contains "2016-2024"` can match what the
    template renders, which is exactly why `--contains` cannot see this defect.
    A year on either side of the dash is enough ("Mar 2016 - Jul 2016",
    "2016 - Present"), so the check is locale-agnostic. A range whose two ends
    are both bare numbers is a date only when both are years: "EUR 600k-1M",
    "EUR 1500-2000" and "2000-5000 requests/s" are quantities and are left
    alone, while a numerically formatted date ("03/2016-07/2024", "2016-03-2024-07")
    is not a bare number on either side and is still caught.
    """
    hits = []
    for match in NON_ASCII_DATE_RANGE.finditer(text):
        dash = next(c for c in match.group(0) if c in NON_ASCII_DASHES)
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        line_end = line_end if line_end != -1 else len(text)
        line = text[line_start:line_end]
        if _quantity_range(line, match.start() + match.group(0).index(dash) - line_start):
            continue
        hits.append((" ".join(line.split()), dash))
    return hits


CID_TOKEN = re.compile(r"\(cid:\d+\)", re.IGNORECASE)
REPLACEMENT_CHAR = "\ufffd"
_MAX_EXCERPT_LEN = 80
_MAX_DEFECT_EXCERPTS = 10
_WORD_CHAR = re.compile(r"\w")


def _excerpt_for_line(line, find_span, limit=_MAX_EXCERPT_LEN):
    """Return a whitespace-collapsed line excerpt of at most `limit` chars showing a hit."""
    collapsed = " ".join(line.split())
    if len(collapsed) <= limit:
        return collapsed
    span = find_span(collapsed)
    if span is None or span[1] <= limit:
        return collapsed[:limit]
    start, end = span
    half = max(0, (limit - (end - start)) // 2)
    win_start = max(0, start - half)
    win_end = min(len(collapsed), win_start + limit)
    win_start = max(0, win_end - limit)
    return collapsed[win_start:win_end]


def find_text_layer_defects(text):
    """Scan raw extracted text for ATS-breaking text-layer encoding defects.

    Detects `(cid:NNN)` font-encoding fallback tokens (case-insensitive) and
    U+FFFD Unicode replacement characters on the raw text layer before
    `normalize_text()` folds anything. Harmless icon-font glyph names and
    ordinary punctuation are intentionally ignored.
    """
    cid_count = 0
    cid_excerpts = []
    repl_count = 0
    repl_excerpts = []

    def _first_cid_span(s):
        m = CID_TOKEN.search(s)
        return m.span() if m else None

    def _first_repl_span(s):
        idx = s.find(REPLACEMENT_CHAR)
        return (idx, idx + 1) if idx != -1 else None

    for line in text.splitlines():
        cid_matches = list(CID_TOKEN.finditer(line))
        if cid_matches:
            cid_count += len(cid_matches)
            if len(cid_excerpts) < _MAX_DEFECT_EXCERPTS:
                cid_excerpts.append(_excerpt_for_line(line, _first_cid_span))

        line_repl = line.count(REPLACEMENT_CHAR)
        if line_repl:
            repl_count += line_repl
            if len(repl_excerpts) < _MAX_DEFECT_EXCERPTS:
                repl_excerpts.append(_excerpt_for_line(line, _first_repl_span))

    return {
        "cid_tokens": {"count": cid_count, "excerpts": cid_excerpts},
        "replacement_chars": {"count": repl_count, "excerpts": repl_excerpts},
    }


def _format_text_layer_defect_error(defects, extractor):
    parts = []
    cid = defects["cid_tokens"]
    if cid["count"]:
        listed = "; ".join(repr(excerpt) for excerpt in cid["excerpts"])
        parts.append(f"{cid['count']} (cid:NNN) token(s) in {listed}")
    repl = defects["replacement_chars"]
    if repl["count"]:
        listed = "; ".join(repr(excerpt) for excerpt in repl["excerpts"])
        parts.append(f"{repl['count']} U+FFFD replacement character(s) in {listed}")
    return (
        "text layer has parseability defects - an ATS will misread or drop affected "
        f"text: {'; '.join(parts)} (extractor: {extractor})"
    )


def _keyword_pattern(term):
    """Compile a case-insensitive, punctuation-safe boundary regex for `term`.

    Boundaries prevent substring false positives (`Go` in `Google`, `R` in `REST`,
    `SQL` in `NoSQL`, `C` in `C++`/`C#`, `.NET` in `example.net`) while allowing
    symbol-bearing technical tokens (`C++`, `C#`, `.NET`, `Node.js`, `CI/CD`) and
    multi-word phrases to match cleanly in normalized text.
    """
    norm = normalize_text(term)
    if not norm:
        raise ValueError("keyword must not be empty")
    if _WORD_CHAR.match(norm[0]):
        left = r"(?<!\w)"
    else:
        left = rf"(?<![\w{re.escape(norm[0])}])"
    if _WORD_CHAR.match(norm[-1]):
        right = r"(?!(?:\w|\+\+|#))"
    else:
        right = rf"(?![\w{re.escape(norm[-1])}])"
    return re.compile(f"{left}{re.escape(norm)}{right}", re.IGNORECASE)


def check_keyword_coverage(normalized_text, keywords):
    """Match advisory keywords against normalized text, preserving caller order.

    Deduplicates inputs case-insensitively after `normalize_text()` folding and
    skips blank entries. Never raises on missing keywords.
    """
    haystack = normalize_text(normalized_text).casefold()
    covered = []
    missing = []

    for display, folded in _dedupe_keywords(keywords):
        pattern = _keyword_pattern(folded)
        if pattern.search(haystack):
            covered.append(display)
        else:
            missing.append(display)

    total = len(covered) + len(missing)
    coverage_pct = round(len(covered) * 100.0 / total, 1) if total else None
    return {
        "covered": covered,
        "missing": missing,
        "unchecked": [],
        "total": total,
        "coverage_pct": coverage_pct,
    }


def _dedupe_keywords(keywords):
    """Yield (display, folded) pairs, skipping blanks and case/fold duplicates."""
    seen = set()
    for raw in keywords:
        display = " ".join(str(raw).split())
        folded = normalize_text(display).casefold()
        if not folded or folded in seen:
            continue
        seen.add(folded)
        yield display, folded


def _unchecked_keyword_report(keywords):
    """Keyword report for runs that never reached a text layer.

    The requested terms stay visible under `unchecked` so a failed run is not
    mistaken for a request with no keywords.
    """
    unchecked = [display for display, _ in _dedupe_keywords(keywords)]
    return {
        "covered": [],
        "missing": [],
        "unchecked": unchecked,
        "total": len(unchecked),
        "coverage_pct": None,
    }


def format_keyword_summary(coverage):
    """Render a compact one-line summary of advisory keyword coverage."""
    total = coverage["total"]
    if total == 0:
        return "Keywords: 0/0"
    covered_str = ", ".join(coverage["covered"]) or "none"
    missing_str = ", ".join(coverage["missing"]) or "none"
    return (
        f"Keywords: {len(coverage['covered'])}/{total} ({coverage['coverage_pct']:.1f}%) "
        f"- covered: {covered_str}; missing: {missing_str}"
    )


def _empty_report(pdf_path, errors=(), keywords=()):
    return {
        "pdf": str(pdf_path),
        "extractor": None,
        "pages": None,
        "chars": 0,
        "passed": False,
        "errors": list(errors),
        "text_layer_defects": {
            "cid_tokens": {"count": 0, "excerpts": []},
            "replacement_chars": {"count": 0, "excerpts": []},
        },
        "keywords": _unchecked_keyword_report(keywords),
    }


def _extract_pypdf(pdf_path):
    """Return (text, pages) or None if pypdf is unavailable, raises, or yields no text."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        reader = PdfReader(str(pdf_path))
        pages = len(reader.pages)
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        return None
    # Harden: treat empty/degraded extraction as failure so we fall back
    if len(normalize_text(text)) == 0:
        return None
    return text, pages


def _extract_pdftotext(pdf_path):
    text = run_tool(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf_path), "-"])
    # Always call pdfinfo here so the fallback path returns a page count
    # even when the caller did not request --pages (same Poppler package).
    pages = parse_page_count(run_tool(["pdfinfo", str(pdf_path)]))
    return text, pages


def extract_text_layer(pdf_path):
    """Extract ATS-readable text. Returns (text, pages, extractor_name)."""
    pypdf_result = _extract_pypdf(pdf_path)
    if pypdf_result is not None:
        text, pages = pypdf_result
        return text, pages, "pypdf"
    text, pages = _extract_pdftotext(pdf_path)
    return text, pages, "pdftotext"


def _evaluate_pdf(
    pdf_path,
    expected_pages=None,
    min_chars=1,
    required_text=(),
    dump_text=None,
    ascii_dates=False,
    check_text_layer=False,
    keywords=(),
):
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        return _empty_report(pdf_path, [f"PDF does not exist: {pdf_path}"], keywords), None

    try:
        extracted_text, actual_pages, extractor = extract_text_layer(pdf_path)
    except VerificationError as exc:
        return _empty_report(pdf_path, [str(exc)], keywords), None

    normalized = normalize_text(extracted_text)
    defects = find_text_layer_defects(extracted_text)
    keyword_report = check_keyword_coverage(normalized, keywords)

    # Write dump *before* the checks so a failed verification still leaves a .txt
    if dump_text is not None:
        dump_path = Path(dump_text)
        try:
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            dump_path.write_text(
                extracted_text if extracted_text.endswith("\n") else extracted_text + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            report = {
                "pdf": str(pdf_path),
                "extractor": extractor,
                "pages": actual_pages,
                "chars": len(normalized),
                "passed": False,
                "errors": [f"could not write --dump-text to {dump_path}: {exc}"],
                "text_layer_defects": defects,
                "keywords": keyword_report,
            }
            return report, extracted_text

    errors = []

    if expected_pages is not None and actual_pages != expected_pages:
        errors.append(
            f"expected {expected_pages} page(s), found {actual_pages} (extractor: {extractor})"
        )

    if len(normalized) < min_chars:
        errors.append(
            f"text layer has {len(normalized)} character(s); expected at least {min_chars} "
            f"(extractor: {extractor})"
        )

    for required in required_text:
        if normalize_text(required) not in normalized:
            errors.append(
                f"text layer is missing required text: {required!r} (extractor: {extractor})"
            )

    if ascii_dates:
        hits = find_non_ascii_date_ranges(extracted_text)
        if hits:
            listed = "; ".join(f"U+{ord(dash):04X} in {line[:80]!r}" for line, dash in hits)
            errors.append(
                f"{len(hits)} date range(s) joined by a non-ASCII dash - an ATS that splits "
                f"ranges on U+002D drops the date; write the date argument with a single "
                f"ASCII hyphen (05-cv-templates.md, 'Date fields must be ASCII ranges'): "
                f"{listed} (extractor: {extractor})"
            )

    if check_text_layer and (
        defects["cid_tokens"]["count"] or defects["replacement_chars"]["count"]
    ):
        errors.append(_format_text_layer_defect_error(defects, extractor))

    report = {
        "pdf": str(pdf_path),
        "extractor": extractor,
        "pages": actual_pages,
        "chars": len(normalized),
        "passed": len(errors) == 0,
        "errors": errors,
        "text_layer_defects": defects,
        "keywords": keyword_report,
    }
    return report, extracted_text


def verify_pdf(
    pdf_path,
    expected_pages=None,
    min_chars=1,
    required_text=(),
    dump_text=None,
    ascii_dates=False,
    check_text_layer=False,
    keywords=(),
):
    report, extracted_text = _evaluate_pdf(
        pdf_path,
        expected_pages=expected_pages,
        min_chars=min_chars,
        required_text=required_text,
        dump_text=dump_text,
        ascii_dates=ascii_dates,
        check_text_layer=check_text_layer,
        keywords=keywords,
    )
    if not report["passed"]:
        raise VerificationError(report["errors"][0])
    return report["extractor"], extracted_text, report["pages"]


def build_parser():
    parser = argparse.ArgumentParser(
        description="Verify a PDF's page count and ATS-readable text layer."
    )
    parser.add_argument("pdf", type=Path, help="PDF file to verify")
    parser.add_argument("--pages", type=int, help="required exact page count")
    parser.add_argument(
        "--min-chars",
        type=int,
        default=1,
        help="minimum non-whitespace text-layer characters (default: 1)",
    )
    parser.add_argument(
        "--contains",
        action="append",
        default=[],
        help=(
            "text that must appear in the text layer; both sides are folded for "
            "whitespace, NFC, and LaTeX's typographic substitutions (curly "
            "apostrophes/quotes, en/em dashes, no-break spaces); repeatable"
        ),
    )
    parser.add_argument(
        "--dump-text",
        type=Path,
        help="write the extracted text layer to this .txt path under cv/ or cover_letters/ (UTF-8)",
    )
    parser.add_argument(
        "--ascii-dates",
        action="store_true",
        help=(
            "fail if the raw text layer has a year joined to a Unicode dash (the "
            "en-dash LaTeX makes from --), which ATS date parsers drop; this check "
            "never folds, unlike --contains"
        ),
    )
    parser.add_argument(
        "--check-text-layer",
        action="store_true",
        help=(
            "fail if the raw text layer contains (cid:NNN) glyph fallback tokens "
            "or U+FFFD replacement characters"
        ),
    )
    parser.add_argument(
        "--keyword",
        action="append",
        default=[],
        help=(
            "advisory job-posting keyword to check against the folded text layer "
            "using punctuation-safe token boundaries; repeatable, never fails exit code"
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit a structured UTF-8 JSON verification report on stdout",
    )
    return parser


def _force_utf8_output() -> None:
    """Write UTF-8 whatever the host's default encoding is.

    A piped stdout on Windows defaults to the ANSI code page (cp1252 on most
    Western installs), so printing a company, title or file name outside it
    raised UnicodeEncodeError before the workflow saw any output.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)  # absent on a StringIO under test
        if reconfigure:
            reconfigure(encoding="utf-8")


def main(argv=None):
    _force_utf8_output()
    args = build_parser().parse_args(argv)
    if args.dump_text is not None:
        reason = check_dump_target(args.dump_text)
        if reason:
            message = f"--dump-text {args.dump_text}: {reason}"
            if args.json:
                print(
                    json.dumps(
                        _empty_report(args.pdf, [message], args.keyword),
                        indent=2,
                        ensure_ascii=False,
                    )
                )
            else:
                print(f"Error: {message}", file=sys.stderr)
            return 1
    if args.json:
        report, _ = _evaluate_pdf(
            args.pdf,
            expected_pages=args.pages,
            min_chars=args.min_chars,
            required_text=args.contains,
            dump_text=args.dump_text,
            ascii_dates=args.ascii_dates,
            check_text_layer=args.check_text_layer,
            keywords=args.keyword,
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["passed"] else 1
    try:
        extractor, text, pages = verify_pdf(
            args.pdf,
            args.pages,
            args.min_chars,
            args.contains,
            dump_text=args.dump_text,
            ascii_dates=args.ascii_dates,
            check_text_layer=args.check_text_layer,
            keywords=args.keyword,
        )
    except VerificationError as exc:
        print(f"Error: {args.pdf}: {exc}", file=sys.stderr)
        return 1
    print(f"Verified {args.pdf} (extractor: {extractor}, pages: {pages})")
    if args.keyword:
        coverage = check_keyword_coverage(normalize_text(text), args.keyword)
        print(format_keyword_summary(coverage))
    return 0


if __name__ == "__main__":
    sys.exit(main())
