#!/usr/bin/env python3
"""Totals for /story: how big a job search was, without saying what it was.

Privacy contract: the output holds counts only. No company, role, URL, key, portal name,
date or file path ever appears, and the notes are fixed strings, never an error message
(a path or exception text could carry a company name). /story prints this and nothing else.

    python3 tools/story_stats.py [--root PATH]
"""
import argparse
import csv
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import report_data  # noqa: E402

NO_SCRAPE = "no scrape history found"
BAD_SCRAPE = "scrape history could not be read"
NO_TRACKER = "no application tracker found"
BAD_TRACKER = "application data could not be read"
RESOLVED = re.compile(r"\*\*Date resolved:\*\*\s*(\d{4}-\d{2}-\d{2})")


def _day(s, today):
    parsed = report_data.when(str(s)[:10], today) if isinstance(s, str) else None
    return parsed[0] if parsed else None


def _seen(root, today, notes):
    """(scanned, scored, portals, first_seen dates); the counts are None when unreadable."""
    path = os.path.join(root, "job_scraper", "seen_jobs.json")
    if not os.path.isfile(path):
        notes.append(NO_SCRAPE)
        return None, None, None, []
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError):  # ValueError covers JSONDecodeError and UnicodeDecodeError
        data = None
    entries = data.get("seen") if isinstance(data, dict) and isinstance(data.get("seen"), dict) else data
    if not isinstance(entries, dict):
        notes.append(BAD_SCRAPE)
        return None, None, None, []
    vals = [e for e in entries.values() if isinstance(e, dict)]
    scored = sum(1 for e in vals if "rank_score" in e)
    portals = {e["portal"] for e in vals if isinstance(e.get("portal"), str) and e["portal"].strip()}
    days = [d for d in (_day(e.get("first_seen"), today) for e in vals) if d]
    return len(entries), scored, len(portals), days


def _hire_date(data, today):
    """Latest 'Date resolved' among hired rows' outcome.md files; read errors are swallowed."""
    found = []
    for r in data["rows"]:
        if r["status"].strip().lower() != "hired" or not r["_a"]:
            continue
        dirs = data["archives"][r["_a"]][0]
        for d_path in ([dirs] if isinstance(dirs, str) else dirs):
            try:
                with open(os.path.join(d_path, "outcome.md"), encoding="utf-8") as fh:
                    m = RESOLVED.search(fh.read())
            except (OSError, ValueError):
                continue
            d = _day(m.group(1), today) if m else None
            if d and d <= today:  # a typo'd future date would inflate the days
                found.append(d)
    return max(found) if found else None


def collect(root=".", today=None):
    today = today or datetime.date.today()
    notes = []
    scanned, scored, portals, seen_days = _seen(root, today, notes)
    funnel = [None] * 4
    tracker_days, hire = [], None
    if not os.path.isfile(os.path.join(root, "job_search_tracker.csv")):
        notes.append(NO_TRACKER)
    else:
        try:
            data = report_data.load(root)
        except (SystemExit, OSError, ValueError, csv.Error):  # messages and paths name the folder; say nothing of them
            notes.append(BAD_TRACKER)
        else:
            funnel = [n for _, n in data["funnel"]]
            tracker_days = [d for d in (_day(r["date"], today) for r in data["rows"]) if d]
            hire = _hire_date(data, today)
    start = min(seen_days + tracker_days) if seen_days or tracker_days else None
    days, basis = None, None
    if start:
        end, basis = (hire, "hire") if hire else (today, "today")
        days = (end - start).days
        if days < 0:
            days, basis = None, None
    return {
        "postings_scanned": scanned, "postings_scored": scored, "portals_used": portals,
        "applications": funnel[0], "interviews": funnel[1], "offers": funnel[2], "hired": funnel[3],
        "days_to_hire": days, "days_basis": basis, "notes": notes,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Totals of a job search for /story, with no names in them.")
    ap.add_argument("--root", default=".")
    args = ap.parse_args(argv)
    print(json.dumps(collect(args.root), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
