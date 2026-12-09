"""The `tools/records.py` command line: status, publish and watch.

Later records phases add export/import/jobs/kv/pull/push/event/submit/roles/
rebuild-roles/report as more subparsers here; each command lives in its own
function so the list can grow without touching the existing ones.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from .client import RecordsClient, RecordsError
from .config import ConfigError, load_config
from .files_sync import publish_all, publish_changed, publish_paths
from .transfer import TransferError, compare_environments, export_archive, import_archive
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


def _backup_warning(backup) -> str:
    age = backup.get("age_hours") if isinstance(backup, dict) else None
    detail = f"({age} hours old)" if age is not None else "(no backup recorded)"
    return f"WARNING: last D1 backup is stale {detail}; check the daily backup Workflow"


def _status_api(config=None, client=None) -> dict:
    if config is None:
        config = load_config()
    if config is None:
        raise ConfigError("RECORDS_URL is not set")
    client = client or RecordsClient(config)
    health = client.health()
    files = client.list_files()
    data = {"backend": "api", "url": config.url, "health": health, "files_count": len(files)}
    try:
        backup = client.backup_status()
    except RecordsError as exc:
        if exc.status != 404:
            raise
        backup = None  # older server without /api/backup-status: handle cleanly
    if isinstance(backup, dict):
        data["backup"] = backup
        if backup.get("stale"):
            data["warnings"] = [_backup_warning(backup)]
    return data


def _print_status_text(data: dict) -> None:
    if data["backend"] == "file":
        print(f"records backend: file ({data['root']})")
        print(f"  tracker events: {'yes' if data['tracker_events_exists'] else 'no'}")
        print(f"  seen jobs:      {'yes' if data['seen_jobs_exists'] else 'no'}")
        return
    print(f"records backend: api ({data['url']})")
    print(f"  health: {json.dumps(data['health'], sort_keys=True)}")
    print(f"  files:  {data['files_count']}")
    if "backup" in data:
        print(f"  backup: {json.dumps(data['backup'], sort_keys=True)}")
    for warning in data.get("warnings", []):
        print(warning)
    comparison = data.get("compare")
    if comparison is not None:
        print(f"  compare: {'match' if comparison.get('match') else 'mismatch'}")
        for diff in comparison.get("diffs", []):
            print(f"    diff: {diff}")


def cmd_status(args: argparse.Namespace) -> int:
    compare_url = getattr(args, "compare", None)
    if compare_url:
        config = load_config()
        if config is None:
            raise ConfigError("RECORDS_URL is not set (required for status --compare)")
        if not str(compare_url).lower().startswith(("http://", "https://")):
            raise ConfigError("--compare URL must start with http:// or https://")
        primary = RecordsClient(config)
        data = _status_api(config=config, client=primary)
        other = RecordsClient(replace(config, url=str(compare_url).rstrip("/")))
        comparison = compare_environments(primary, other)
        data["compare"] = comparison
        data["match"] = comparison["match"]
        if args.json:
            _print_json(data)
        else:
            _print_status_text(data)
        return 0 if comparison["match"] else 1

    data = _status_api() if load_config() is not None else _status_file()
    if args.json:
        _print_json(data)
    else:
        _print_status_text(data)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    config = load_config()
    client = RecordsClient(config) if config is not None else None
    manifest = export_archive(ROOT, Path(args.out), client=client)
    if args.json:
        _print_json(manifest)
    else:
        counts = manifest["counts"]
        total = sum(counts.values())
        print(f"records: exported {total} rows to {args.out} (source: {manifest['source']})")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    config = load_config()
    client = RecordsClient(config) if config is not None else None
    summary = import_archive(Path(args.from_dir), client=client, dry_run=args.dry_run)
    if args.json:
        _print_json(summary)
    else:
        counts = summary["counts"]
        total = sum(counts.values())
        verb = "would import" if summary["dry_run"] else "verified"
        print(f"records: {verb} {total} rows from {args.from_dir} (dry_run: {str(summary['dry_run']).lower()})")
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
    status.add_argument("--compare", metavar="URL", help="compare against another records API URL")
    status.set_defaults(func=cmd_status)

    export = sub.add_parser("export", help="export all records collections to a JSONL archive")
    export.add_argument("--out", required=True, help="output directory for the archive")
    export.add_argument("--json", action="store_true", help="machine-readable output")
    export.set_defaults(func=cmd_export)

    import_cmd = sub.add_parser("import", help="verify a JSONL archive without mutating API state")
    import_cmd.add_argument("--from", dest="from_dir", required=True, help="archive directory to verify")
    import_cmd.add_argument("--dry-run", action="store_true", help="verify and summarise only")
    import_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    import_cmd.set_defaults(func=cmd_import)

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
    except (ConfigError, RecordsError, TransferError) as exc:
        print(f"records: {exc}", file=sys.stderr)
        return 1
