#!/usr/bin/env python3
"""Keep /courses' history out of the agent context, like tools/scrape_state.py.

Pass a JSON array of search hits to `candidates` before fetching details, then
pass the enriched entries to `store`. Both commands deduplicate against the
current history (course_scraper/seen_courses.json); `store` writes the
history atomically and keys every entry with tools/course_key.py.

A course's identity is its URL plus the (provider, title) pair, plus the
canonical course key - the same triple scrape_state.py uses for jobs. The
same edition listed twice (once via the SEPE-national entry point, once via
a CCAA portal) shares provider+title and, when a start date is stated, the
key, so it is stored once.

Usage:
  python3 tools/course_state.py candidates --results hits.json
  python3 tools/course_state.py store --results courses.json
  python3 tools/course_state.py history --portal sepe-cursos-search --domain sepe.es
"""

import argparse
import json
import os
import sys
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from course_key import make_course_key  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "course_scraper" / "seen_courses.json"

FITS = ("high", "medium", "low")
STATUSES = ("new", "skipped", "expired")
SOURCES = ("cli", "websearch")
# What the *listing itself* says the course costs. "unknown" is a real answer:
# most CCAA listings state "gratuito/subvencionado" outright, but a listing
# that says nothing is unknown - never upgraded to "free" by inference.
COSTS = ("free", "subsidised", "paid", "unknown")


def norm(value) -> str:
    return unicodedata.normalize("NFC", str(value or "")).strip().casefold()


def _force_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8")


def load_state(path: Path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    seen = doc.get("seen", doc) if isinstance(doc, dict) else doc
    if not isinstance(seen, dict):
        raise ValueError(f"{path}: expected an object of course entries")
    for key, entry in seen.items():
        if not isinstance(entry, dict):
            raise ValueError("seen_courses.json contains a non-object entry")
    return doc, seen


def save_state(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_courses(path: Path) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("results")
    if not isinstance(data, list):
        raise ValueError("results must be a JSON array of courses")
    return data


def _start_month(course: dict) -> str:
    start = course.get("start_date")
    return str(start)[:7] if isinstance(start, str) and len(start) >= 7 else ""


def identity(course: dict) -> tuple[str, tuple[str, str, str]]:
    for field in ("title", "url"):
        if not isinstance(course.get(field), str) or not course[field].strip():
            raise ValueError(f"course needs a non-empty {field}")
    provider = course.get("provider")
    if provider is not None and not isinstance(provider, str):
        raise ValueError("course has a non-string provider")
    url = course["url"].strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"course has an invalid URL: {url}")
    # The start month joins the pair: the same course re-issued as a new
    # edition is a new course to offer, while the same edition listed by
    # SEPE and by a CCAA portal (same start month) still dedupes to one.
    return url.rstrip("/"), (norm(provider), norm(course["title"]), _start_month(course))


def select(courses: list, seen: dict, *, strict: bool = False) -> tuple[list[dict], dict]:
    urls, pairs = set(), set()
    for entry in seen.values():
        if isinstance(entry.get("url"), str):
            urls.add(entry["url"].rstrip("/"))
        pairs.add((norm(entry.get("provider")), norm(entry.get("title")), _start_month(entry)))

    selected = []
    counts = {"already_seen": 0, "repeated_in_batch": 0, "invalid": []}
    batch_urls, batch_pairs, batch_keys = set(), set(), set()
    for index, course in enumerate(courses):
        try:
            if not isinstance(course, dict):
                raise ValueError("course is not an object")
            url, pair = identity(course)
        except ValueError as exc:
            if strict:
                raise ValueError(f"course {index + 1}: {exc}") from exc
            counts["invalid"].append({"index": index, "error": str(exc)})
            continue
        key = make_course_key(course.get("provider"), course["title"], course["url"], course.get("start_date"))
        if url in urls or pair in pairs or key in seen:
            counts["already_seen"] += 1
        elif url in batch_urls or pair in batch_pairs or key in batch_keys:
            counts["repeated_in_batch"] += 1
        else:
            selected.append(course)
            batch_urls.add(url)
            batch_pairs.add(pair)
            batch_keys.add(key)
    return selected, counts


def run(args) -> int:
    if args.state.exists():
        doc, seen = load_state(args.state)
    else:
        doc = {"seen": {}}
        seen = doc["seen"]

    if args.command == "history":
        domain = (args.domain or "").lower().strip(".")
        if not args.portal or not domain:
            raise ValueError("history needs --portal and --domain")
        count = 0
        for entry in seen.values():
            if entry.get("portal") == args.portal:
                count += 1
            elif not entry.get("portal"):
                url = entry.get("url")
                try:
                    host = (urlsplit(url if isinstance(url, str) else "").hostname or "").lower()
                except ValueError:
                    continue
                if host == domain or host.endswith("." + domain):
                    count += 1
        print(json.dumps({"portal": args.portal, "prior_entries": count}))
        return 0

    courses = read_courses(args.results)
    selected, counts = select(courses, seen, strict=args.command == "store")

    if args.command == "candidates":
        print(json.dumps({"selected": selected, **counts}, ensure_ascii=False))
        return 0

    added = []
    for course in selected:
        for field in ("first_seen", "fit", "status", "portal", "source"):
            if field not in course:
                raise ValueError(f"course needs {field} before storage")
        if course["fit"] not in FITS or course["status"] not in STATUSES:
            raise ValueError("course has an invalid fit or status")
        if course["source"] not in SOURCES or not isinstance(course["portal"], str):
            raise ValueError("course has an invalid portal or source")
        cost = course.get("cost", "unknown")
        if cost not in COSTS:
            raise ValueError("course has an invalid cost")
        course.setdefault("cost", "unknown")
        key = make_course_key(course.get("provider"), course["title"], course["url"], course.get("start_date"))
        if key in seen:
            counts["already_seen"] += 1
            continue
        seen[key] = course
        added.append(key)
    if added:
        save_state(args.state, doc)
    print(json.dumps({"added": added, **counts}, ensure_ascii=False))
    return 0


def main() -> int:
    _force_utf8_output()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("candidates", "store", "history"))
    ap.add_argument("--results", type=Path)
    ap.add_argument("--portal")
    ap.add_argument("--domain")
    ap.add_argument("--state", type=Path, default=STATE, help="state file (default: course_scraper/seen_courses.json)")
    args = ap.parse_args()
    try:
        if args.command != "history" and args.results is None:
            ap.error("candidates and store need --results")
        return run(args)
    except ValueError as exc:
        print(f"course_state: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
