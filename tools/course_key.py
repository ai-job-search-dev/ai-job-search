#!/usr/bin/env python3
"""Canonical dedup key for a course edition, built on tools/job_key.py.

`/courses` (like `/scrape`) must key every seen_courses.json entry by a pure,
deterministic function of the course itself - never by however the agent
happened to slugify it that run. Courses add one wrinkle jobs do not have:
the *same* course (same provider, same title) is legitimately re-issued as a
new edition with a new start date, so the start date joins the key when the
portal states one. A course with no stated start date keys on provider+title
alone, exactly like a job keys on company+title.

The slug rules (ASCII fold, length cap + hash disambiguation, non-Latin
fallback) are job_key.make_key's; this module only adds the edition suffix
and the provider/title argument order. Reusing one implementation means a fix
to the slug rules lands for jobs and courses in the same commit.

Usage:
  python3 tools/course_key.py --provider "SEPE" --title "Redes y comunicaciones" --ccaa "Madrid"
  python3 tools/course_key.py --provider "CDM Formación" --title "Operación de redes" --start-date 2027-01-15

Exit 0 when a key is printed.
"""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from job_key import make_key  # noqa: E402

_DATE = re.compile(r"^(\d{4})-(\d{2})")


def make_course_key(provider: str, title: str, url: str = "", start_date: str | None = None) -> str:
    """The canonical seen_courses.json key for one course edition."""
    key = make_key(provider or "", title or "", url or "")
    if start_date:
        match = _DATE.match(str(start_date).strip())
        if match:
            key = f"{key}-{match.group(1)}{match.group(2)}"
    return key


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provider", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--url", default="")
    ap.add_argument("--ccaa", default="", help="accepted for symmetry with /courses output; not part of the key (the same edition listed by SEPE and by a CCAA portal must dedupe to one entry)")
    ap.add_argument("--start-date", default=None)
    args = ap.parse_args()
    print(make_course_key(args.provider, args.title, args.url, args.start_date))
    return 0


if __name__ == "__main__":
    sys.exit(main())
