#!/usr/bin/env python3
"""Build the static site: upstream's report (tools/html_report.py), unchanged, from our events log.

Upstream renders the page from <root>/job_search_tracker.csv and <root>/documents/applications/. This glue only derives
that CSV from the events log (tracker/events.csv) in a temporary folder and writes the page to <out>/index.html.
Without an events log, <root>/job_search_tracker.csv is rendered as it is. No LLM, no network.

  python3 tools/build_report.py [--root DIR] [--events FILE] [--out site]
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import html_report  # noqa: E402
import report_data  # noqa: E402
import tracker as t  # noqa: E402


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=t.ROOT, help="folder holding job_search_tracker.csv and documents/applications/")
    p.add_argument("--events", type=Path, help="events log (default <root>/tracker/events.csv when it exists)")
    p.add_argument("--out", type=Path, default=t.ROOT / "site")
    args = p.parse_args(argv)

    events = args.events or (args.root / "tracker" / "events.csv")
    root, tmp = args.root, None
    use_api = False
    api_client = None
    if args.events is None and args.root.resolve() == t.ROOT.resolve():
        try:
            from records.client import RecordsClient
            from records.config import is_api_enabled, load_config

            if is_api_enabled():
                config = load_config()
                if config is not None:
                    use_api = True
                    api_client = RecordsClient(config)
        except Exception:  # noqa: BLE001 - fall back to the file backend below
            use_api = False
            api_client = None
    if use_api:
        roles = t.load_roles()
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        t.sync_csv(roles, root / "job_search_tracker.csv")
        apps = args.root / "documents" / "applications"
        for pack in sorted(apps.iterdir()) if apps.is_dir() else []:
            if pack.is_dir():
                (root / "documents" / "applications" / pack.name).mkdir(parents=True)
                if (pack / "outcome.md").is_file():
                    shutil.copyfile(pack / "outcome.md", root / "documents" / "applications" / pack.name / "outcome.md")
        for row in api_client.list_files(owner_kind="role"):
            if not isinstance(row, dict):
                continue
            doc = row.get("doc") or ""
            r2_key = row.get("r2_key") or ""
            if doc != "outcome.md" and not r2_key.endswith("/outcome.md"):
                continue
            pack_name = Path(row.get("owner_id") or "").name or (r2_key.split("/")[1] if r2_key.count("/") > 1 else "")
            if not pack_name:
                continue
            try:
                status, _, body = api_client.get_file(r2_key)
            except Exception:  # noqa: BLE001 - a missing remote pack must not sink the report
                continue
            if status != 200:
                continue
            dest = root / "documents" / "applications" / pack_name
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "outcome.md").write_bytes(body or b"")
    elif events.exists():
        rows = t.read_events(events)
        errs = t.validate(rows)
        if errs:
            print("\n".join(errs), file=sys.stderr)
            return 1
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        t.sync_csv(t.fold(rows)[0], root / "job_search_tracker.csv")
        # report_data reads only each pack folder and its outcome.md, so mirror just those. A symlink to the
        # real folder needs a privilege Windows withholds by default (WinError 1314).
        apps = args.root / "documents" / "applications"
        for pack in sorted(apps.iterdir()) if apps.is_dir() else []:
            if pack.is_dir():
                (root / "documents" / "applications" / pack.name).mkdir(parents=True)
                if (pack / "outcome.md").is_file():
                    shutil.copyfile(pack / "outcome.md", root / "documents" / "applications" / pack.name / "outcome.md")
    elif not (root / "job_search_tracker.csv").exists():
        print(f"error: neither {events} nor {root / 'job_search_tracker.csv'} exists", file=sys.stderr)
        return 2
    try:
        page = html_report.render(report_data.load(str(root)))
    finally:
        if tmp:
            tmp.cleanup()
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "index.html").write_text(page, encoding="utf-8", newline="\n")
    print(f"ok: {args.out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
