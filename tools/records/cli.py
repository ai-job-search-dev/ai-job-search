"""The `tools/records.py` command line: status, publish and watch.

Later records phases add export/import/jobs/kv/pull/push/event/submit/roles/
rebuild-roles/report as more subparsers here; each command lives in its own
function so the list can grow without touching the existing ones.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .client import RecordsClient, RecordsError
from .config import ConfigError, load_config
from .files_sync import publish_all, publish_changed, publish_paths
from .watch import watch_docs

ROOT = Path(__file__).resolve().parents[2]


def _print_json(data) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def _status_file() -> dict:
    return {
        "backend": "file",
        "root": str(ROOT),
        "tracker_events_exists": (ROOT / "tracker" / "events.csv").is_file(),
        "seen_jobs_exists": (ROOT / "job_scraper" / "seen_jobs.json").is_file(),
    }


def _status_api() -> dict:
    config = load_config()
    if config is None:
        raise ConfigError("RECORDS_URL is not set")
    client = RecordsClient(config)
    health = client.health()
    files = client.list_files()
    return {"backend": "api", "url": config.url, "health": health, "files_count": len(files)}


def cmd_status(args: argparse.Namespace) -> int:
    data = _status_api() if load_config() is not None else _status_file()
    if args.json:
        _print_json(data)
    elif data["backend"] == "file":
        print(f"records backend: file ({data['root']})")
        print(f"  tracker events: {'yes' if data['tracker_events_exists'] else 'no'}")
        print(f"  seen jobs:      {'yes' if data['seen_jobs_exists'] else 'no'}")
    else:
        print(f"records backend: api ({data['url']})")
        print(f"  health: {json.dumps(data['health'], sort_keys=True)}")
        print(f"  files:  {data['files_count']}")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    if not args.all and not args.changed and not args.paths:
        print("records: choose --all, --changed, or one or more paths", file=sys.stderr)
        return 2
    if args.all and args.changed:
        print("records: --all and --changed are mutually exclusive", file=sys.stderr)
        return 2

    config = load_config()
    if config is None:
        print("RECORDS_URL not set; skipping publish")
        return 1 if args.require_api else 0

    client = RecordsClient(config)
    if args.all:
        summary = publish_all(ROOT, client, dry_run=args.dry_run)
    elif args.changed:
        summary = publish_changed(ROOT, client, rev=args.rev, dry_run=args.dry_run)
    else:
        paths = [Path(path) for path in args.paths]
        summary = publish_paths(ROOT, paths, client, dry_run=args.dry_run)

    if args.json:
        _print_json(summary)
    else:
        verb = "would publish" if summary["dry_run"] else "published"
        print(
            f"records: {verb} {summary['uploaded']} uploaded, "
            f"{summary['skipped']} skipped, {summary['ignored']} ignored"
        )
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    config = load_config()
    client = RecordsClient(config) if config is not None else None
    if client is None:
        print("RECORDS_URL not set; watching and building only")
    watch_docs(ROOT, client=client, interval=args.interval, once=args.once)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="records.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="show the active records backend")
    status.add_argument("--json", action="store_true", help="machine-readable output")
    status.set_defaults(func=cmd_status)

    publish = sub.add_parser("publish", help="upload application artifacts to the records API")
    selector = publish.add_mutually_exclusive_group()
    selector.add_argument("--all", action="store_true", help="every publishable file")
    selector.add_argument("--changed", action="store_true", help="files changed by one commit")
    publish.add_argument("--rev", default="HEAD", help="commit for --changed (default: HEAD)")
    publish.add_argument("paths", nargs="*", help="specific files or directories")
    publish.add_argument("--dry-run", action="store_true", help="classify and hash, but upload nothing")
    publish.add_argument("--require-api", action="store_true", help="fail when RECORDS_URL is unset")
    publish.add_argument("--json", action="store_true", help="machine-readable output")
    publish.set_defaults(func=cmd_publish)

    watch = sub.add_parser("watch", help="rebuild and publish changed documents")
    watch.add_argument("--interval", type=float, default=1.0, help="seconds between scans")
    watch.add_argument("--once", action="store_true", help="run a single cycle and exit")
    watch.set_defaults(func=cmd_watch)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, RecordsError) as exc:
        print(f"records: {exc}", file=sys.stderr)
        return 1
