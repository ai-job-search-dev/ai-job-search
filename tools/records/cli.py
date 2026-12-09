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

from .client import RecordsClient, RecordsError, _UNSET
from .config import ConfigError, load_config
from .files_sync import publish_all, publish_changed, publish_paths
from .jobs_sync import SyncConflictError, import_seen_jobs, load_seen_doc, pull_jobs, push_jobs
from .kv_store import import_research_dir, kv_delete, kv_get, kv_list, kv_put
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


def _require_client():
    config = load_config()
    if config is None:
        raise ConfigError("RECORDS_URL is not set")
    return RecordsClient(config)


def _optional_client():
    config = load_config()
    return RecordsClient(config) if config is not None else None


def _state_path(args) -> Path:
    given = getattr(args, "state", None)
    return Path(given) if given else ROOT / "job_scraper" / "seen_jobs.json"


def _remote_status(entry: dict) -> str:
    if isinstance(entry.get("remote_status"), str):
        return entry["remote_status"]
    if isinstance(entry.get("workplace"), str):
        return entry["workplace"]
    remote = entry.get("remote")
    if isinstance(remote, str):
        return remote
    if remote is True:
        return "remote"
    remote_value = entry.get("remote_status", entry.get("workplace", ""))
    return "" if remote_value is None else str(remote_value)


def _local_job_row(key: str, entry: dict) -> dict:
    rank = entry.get("rank_score")
    return {
        "key": key,
        "entry": entry,
        "status": entry.get("status") if isinstance(entry.get("status"), str) else "",
        "rank_score": rank if isinstance(rank, (int, float)) and not isinstance(rank, bool) else None,
        "remote_status": _remote_status(entry),
        "company": entry.get("company") if isinstance(entry.get("company"), str) else "",
        "title": entry.get("title") if isinstance(entry.get("title"), str) else "",
        "first_seen": entry.get("first_seen") if isinstance(entry.get("first_seen"), str) else "",
        "updated_at": entry.get("updated_at") if isinstance(entry.get("updated_at"), str) else None,
        "deleted_at": None,
    }


def _local_jobs(args) -> dict:
    path = ROOT / "job_scraper" / "seen_jobs.json"
    _, seen = load_seen_doc(path)
    rows = []
    for key in sorted(seen):
        if getattr(args, "after", None) and not key > args.after:
            continue
        entry = seen[key] if isinstance(seen[key], dict) else {}
        row = _local_job_row(key, entry)
        if getattr(args, "status", None) is not None and row["status"] != args.status:
            continue
        if getattr(args, "min_score", None) is not None and not (
            isinstance(row["rank_score"], (int, float)) and row["rank_score"] >= args.min_score
        ):
            continue
        if getattr(args, "remote_status", None) is not None and row["remote_status"] != args.remote_status:
            continue
        rows.append(row)
    limit = args.limit if getattr(args, "limit", None) is not None else 100
    page = rows[:limit]
    has_more = len(rows) > len(page)
    return {"jobs": page, "next": page[-1]["key"] if has_more and page else None}


def cmd_import(args: argparse.Namespace) -> int:
    if getattr(args, "seen_jobs", None):
        client = _optional_client()
        summary = import_seen_jobs(Path(args.seen_jobs), client, dry_run=args.dry_run)
        if args.json:
            _print_json(summary)
        else:
            verb = "would import" if summary["dry_run"] else "imported"
            print(f"records: {verb} {summary['count']} jobs from {args.seen_jobs} (dry_run: {str(summary['dry_run']).lower()})")
        return 0
    if getattr(args, "research_dir", None):
        client = _optional_client()
        summary = import_research_dir(Path(args.research_dir), client, dry_run=args.dry_run)
        if args.json:
            _print_json(summary)
        else:
            verb = "would import" if summary["dry_run"] else "imported"
            print(f"records: {verb} {summary['count']} kv entries from {args.research_dir} (dry_run: {str(summary['dry_run']).lower()})")
        return 0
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


def cmd_jobs_list(args: argparse.Namespace) -> int:
    client = _optional_client()
    if client is not None:
        data = client.list_jobs(
            status=args.status,
            min_score=args.min_score,
            remote_status=args.remote_status,
            changed_since=getattr(args, "changed_since", None),
            include_deleted=getattr(args, "include_deleted", False),
            limit=args.limit,
            after=getattr(args, "after", None),
        )
    else:
        data = _local_jobs(args)
    if args.json:
        _print_json(data)
    else:
        for row in data.get("jobs", []):
            print(
                f"{row.get('key')}\t{row.get('status') or ''}\t{row.get('rank_score') if row.get('rank_score') is not None else ''}"
                f"\t{row.get('company') or ''}\t{row.get('title') or ''}"
            )
        if data.get("next"):
            print(f"records: next={data['next']}")
    return 0


def cmd_jobs_get(args: argparse.Namespace) -> int:
    client = _optional_client()
    if client is not None:
        data = client.get_job(args.key, include_deleted=getattr(args, "include_deleted", False))
    else:
        path = ROOT / "job_scraper" / "seen_jobs.json"
        _, seen = load_seen_doc(path)
        if args.key not in seen:
            raise RecordsError(f"No job for {args.key}.", status=404, error="not_found", payload={"error": "not_found", "message": f"No job for {args.key}."})
        data = _local_job_row(args.key, seen[args.key] if isinstance(seen[args.key], dict) else {})
    if args.json:
        _print_json(data)
    else:
        print(json.dumps(data, indent=2, sort_keys=True))
    return 0


def cmd_kv_list(args: argparse.Namespace) -> int:
    client = _optional_client()
    items = kv_list(ROOT, args.ns, client=client)
    data = {"ns": args.ns, "items": items}
    if args.json:
        _print_json(data)
    else:
        for item in items:
            print(f"{item.get('key')}\t{item.get('updated_at') or ''}")
    return 0


def cmd_kv_get(args: argparse.Namespace) -> int:
    client = _optional_client()
    data = kv_get(ROOT, args.ns, args.key, client=client)
    if args.json:
        _print_json(data)
    else:
        print(json.dumps(data.get("value"), indent=2, sort_keys=True))
    return 0


def cmd_kv_put(args: argparse.Namespace) -> int:
    if args.value is not None:
        try:
            value = json.loads(args.value)
        except json.JSONDecodeError as exc:
            raise RecordsError(f"--value is not valid JSON: {exc}", status=400, error="invalid_json") from exc
    elif getattr(args, "file", None):
        try:
            value = json.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordsError(f"could not read --file {args.file}: {exc}", status=400, error="invalid_json") from exc
    else:
        try:
            value = json.loads(sys.stdin.read())
        except json.JSONDecodeError as exc:
            raise RecordsError(f"stdin is not valid JSON: {exc}", status=400, error="invalid_json") from exc
    client = _optional_client()
    expect = getattr(args, "expect_updated_at", _UNSET)
    data = kv_put(ROOT, args.ns, args.key, value, client=client, expect_updated_at=expect)
    if args.json:
        _print_json(data)
    else:
        print(f"records: kv put {args.ns}/{args.key} updated_at={data.get('updated_at')}")
    return 0


def cmd_kv_delete(args: argparse.Namespace) -> int:
    client = _optional_client()
    data = kv_delete(ROOT, args.ns, args.key, client=client)
    if args.json:
        _print_json(data)
    else:
        print(f"records: kv delete {args.ns}/{args.key} deleted={str(data.get('deleted')).lower()}")
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    client = _require_client()
    summary = pull_jobs(_state_path(args), client)
    if args.json:
        _print_json(summary)
    else:
        print(f"records: pulled {summary['count']} jobs to {summary['state_path']}")
    return 0


def cmd_push(args: argparse.Namespace) -> int:
    client = _require_client()
    try:
        summary = push_jobs(_state_path(args), client)
    except SyncConflictError as exc:
        print(f"records: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json(summary)
    else:
        print(
            f"records: pushed {summary['uploaded']} uploaded, {summary['deleted']} deleted, "
            f"{summary['merged']} merged, {summary['retries']} retries"
        )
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

    import_cmd = sub.add_parser("import", help="import a JSONL archive, a seen_jobs file, or a research directory")
    source = import_cmd.add_mutually_exclusive_group(required=True)
    source.add_argument("--from", dest="from_dir", help="archive directory to verify/import")
    source.add_argument("--seen-jobs", dest="seen_jobs", help="seen_jobs.json file to import as jobs")
    source.add_argument("--research-dir", dest="research_dir", help="directory of *.json research files to import as kv")
    import_cmd.add_argument("--dry-run", action="store_true", help="verify and summarise only")
    import_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    import_cmd.set_defaults(func=cmd_import)

    jobs = sub.add_parser("jobs", help="list and inspect jobs")
    jobs_sub = jobs.add_subparsers(dest="jobs_command", required=True)
    jobs_list = jobs_sub.add_parser("list", help="list jobs")
    jobs_list.add_argument("--status", help="exact status filter")
    jobs_list.add_argument("--min-score", type=int, help="minimum rank_score")
    jobs_list.add_argument("--remote-status", help="exact remote_status filter")
    jobs_list.add_argument("--changed-since", help="only jobs updated after this ISO timestamp")
    jobs_list.add_argument("--include-deleted", action="store_true", help="include soft-deleted jobs")
    jobs_list.add_argument("--limit", type=int, default=100, help="page size (default 100)")
    jobs_list.add_argument("--after", help="cursor: only keys after this one")
    jobs_list.add_argument("--json", action="store_true", help="machine-readable output")
    jobs_list.set_defaults(func=cmd_jobs_list)
    jobs_get = jobs_sub.add_parser("get", help="show one job by key")
    jobs_get.add_argument("key", help="job key")
    jobs_get.add_argument("--include-deleted", action="store_true", help="include soft-deleted jobs")
    jobs_get.add_argument("--json", action="store_true", help="machine-readable output")
    jobs_get.set_defaults(func=cmd_jobs_get)

    kv = sub.add_parser("kv", help="read and write namespaced kv documents")
    kv_sub = kv.add_subparsers(dest="kv_command", required=True)
    kv_list_cmd = kv_sub.add_parser("list", help="list keys in a namespace")
    kv_list_cmd.add_argument("ns", help="namespace")
    kv_list_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    kv_list_cmd.set_defaults(func=cmd_kv_list)
    kv_get_cmd = kv_sub.add_parser("get", help="read one kv entry")
    kv_get_cmd.add_argument("ns", help="namespace")
    kv_get_cmd.add_argument("key", help="key")
    kv_get_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    kv_get_cmd.set_defaults(func=cmd_kv_get)
    kv_put_cmd = kv_sub.add_parser("put", help="write one kv entry")
    kv_put_cmd.add_argument("ns", help="namespace")
    kv_put_cmd.add_argument("key", help="key")
    value_source = kv_put_cmd.add_mutually_exclusive_group(required=True)
    value_source.add_argument("--value", help="JSON value to store")
    value_source.add_argument("--file", help="file containing the JSON value")
    value_source.add_argument("--stdin", action="store_true", help="read the JSON value from stdin")
    kv_put_cmd.add_argument("--expect-updated-at", default=_UNSET, help="optimistic concurrency guard (ISO timestamp)")
    kv_put_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    kv_put_cmd.set_defaults(func=cmd_kv_put)
    kv_delete_cmd = kv_sub.add_parser("delete", help="delete one kv entry")
    kv_delete_cmd.add_argument("ns", help="namespace")
    kv_delete_cmd.add_argument("key", help="key")
    kv_delete_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    kv_delete_cmd.set_defaults(func=cmd_kv_delete)

    pull = sub.add_parser("pull", help="download all jobs to the local seen_jobs state file")
    pull.add_argument("--state", help="state file path (default: job_scraper/seen_jobs.json)")
    pull.add_argument("--json", action="store_true", help="machine-readable output")
    pull.set_defaults(func=cmd_pull)

    push = sub.add_parser("push", help="upload local seen_jobs changes to the records API")
    push.add_argument("--state", help="state file path (default: job_scraper/seen_jobs.json)")
    push.add_argument("--json", action="store_true", help="machine-readable output")
    push.set_defaults(func=cmd_push)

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
    except (ConfigError, RecordsError, TransferError, SyncConflictError, ValueError) as exc:
        print(f"records: {exc}", file=sys.stderr)
        return 1
