"""Export, verify, import and compare records archives (stdlib only).

An archive is a directory of JSONL collections plus a manifest:

    events.jsonl  jobs.jsonl  roles.jsonl  kv.jsonl  files.jsonl  manifest.json

The manifest records the format version, export time, source (`api` or
`file`), per-collection row counts and the SHA-256 of every JSONL file, so an
archive can be checked before anything is imported from it. A live import
uploads jobs, kv rows, events and their folded role projections; a dry run
(or a file-backend import) only verifies and summarises.
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .client import RecordsClient, RecordsError
from .files_sync import classify_repo_path, discover_publishable_paths, resolve_source_sha256, sha256_file

COLLECTIONS = ("events", "jobs", "roles", "kv", "files")


class TransferError(RuntimeError):
    """An archive is missing, malformed, or does not match its manifest."""


def _sha256_file(path: Path) -> str:
    return sha256_file(path)


def _write_jsonl(path: Path, rows) -> int:
    count = 0
    with Path(path).open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            record = row if isinstance(row, dict) else {"value": row}
            handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
            count += 1
    return count


def _entry_rows(mapping) -> list:
    rows = []
    for key in sorted(mapping):
        entry = mapping[key]
        if isinstance(entry, dict):
            rows.append({"key": key, **entry} if "key" not in entry else dict(entry))
        else:
            rows.append({"key": key, "value": entry})
    return rows


def _collection_rows(payload, name: str) -> list:
    if isinstance(payload, list):
        return list(payload)
    if isinstance(payload, dict):
        for key in (name, "items", "rows", "results", "data"):
            if key in payload:
                value = payload[key]
                if isinstance(value, list):
                    return list(value)
                if isinstance(value, dict):
                    return _entry_rows(value)
                return []
        return []
    return []


def _fetch_optional(client: RecordsClient, name: str):
    """GET /api/<name>; a 404 means the collection is not built yet (empty)."""
    try:
        payload = client.request_json("GET", f"/api/{name}")
    except RecordsError as exc:
        if exc.status == 404:
            return [], False
        raise
    return _collection_rows(payload, name), True


def _api_jobs(client: RecordsClient):
    """All jobs via cursor pagination; a 404 means the route is not built yet."""
    try:
        rows = list(client.iter_all_jobs())
    except RecordsError as exc:
        if exc.status == 404:
            return [], False
        raise
    return rows, True


def _api_events(client: RecordsClient):
    """All events via since_seq pagination; a 404 means the route is not built yet."""
    try:
        _head_seq, rows = client.iter_all_events()
    except RecordsError as exc:
        if exc.status == 404:
            return [], False
        raise
    return list(rows), True


def _api_roles(client: RecordsClient):
    """All role projections; a 404 means the route is not built yet."""
    try:
        rows = client.list_roles()
    except RecordsError as exc:
        if exc.status == 404:
            return [], False
        raise
    return list(rows), True


def _api_collections(client: RecordsClient):
    collections = {}
    available = {}
    collections["files"] = client.list_files()
    available["files"] = True
    jobs, ok = _api_jobs(client)
    collections["jobs"] = jobs
    available["jobs"] = ok
    events, ok = _api_events(client)
    collections["events"] = events
    available["events"] = ok
    roles, ok = _api_roles(client)
    collections["roles"] = roles
    available["roles"] = ok
    rows, ok = _fetch_optional(client, "kv")
    collections["kv"] = rows
    available["kv"] = ok
    return collections, available


def _file_events(root: Path) -> list:
    path = root / "tracker" / "events.csv"
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _file_jobs(root: Path) -> list:
    path = root / "job_scraper" / "seen_jobs.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TransferError(f"could not read {path}: {exc}") from exc
    if isinstance(data, list):
        return list(data)
    if isinstance(data, dict):
        for key in ("jobs", "seen"):
            if key in data:
                value = data[key]
                if isinstance(value, list):
                    return list(value)
                if isinstance(value, dict):
                    return _entry_rows(value)
                return []
        return _entry_rows(data)
    return []


def _file_kv(root: Path) -> list:
    directory = root / "company_research"
    if not directory.is_dir():
        return []
    rows = []
    for path in sorted(directory.glob("*.json"), key=lambda p: p.name):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TransferError(f"could not read {path}: {exc}") from exc
        rows.append({"ns": "company_research", "key": path.stem, "value": value})
    return rows


def _file_files(root: Path) -> list:
    rows = []
    for path in discover_publishable_paths(root):
        spec = classify_repo_path(root, path)
        if spec is None:
            continue
        content_sha = sha256_file(spec.path)
        rows.append(
            {
                "r2_key": spec.r2_key,
                "git_path": spec.git_path,
                "sha256": content_sha,
                "source_sha256": resolve_source_sha256(root, spec, content_sha),
                "size": spec.path.stat().st_size,
                "content_type": spec.content_type,
                "owner_kind": spec.owner_kind,
                "owner_id": spec.owner_id,
                "doc": spec.doc,
                "kind": spec.kind,
            }
        )
    return rows


def _file_collections(root: Path):
    available = {
        "events": (root / "tracker" / "events.csv").is_file(),
        "jobs": (root / "job_scraper" / "seen_jobs.json").is_file(),
        "roles": False,
        "kv": (root / "company_research").is_dir(),
        "files": True,
    }
    collections = {
        "events": _file_events(root),
        "jobs": _file_jobs(root),
        "roles": [],
        "kv": _file_kv(root),
        "files": _file_files(root),
    }
    return collections, available


def export_archive(root: Path, out_dir: Path, client: Optional[RecordsClient] = None) -> dict:
    """Write every collection as JSONL plus a manifest; return the manifest."""
    root = Path(root)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if client is not None:
        collections, available = _api_collections(client)
        source = "api"
    else:
        collections, available = _file_collections(root)
        source = "file"

    counts = {}
    digests = {}
    for name in COLLECTIONS:
        path = out_dir / f"{name}.jsonl"
        counts[name] = _write_jsonl(path, collections.get(name, []))
        digests[path.name] = _sha256_file(path)

    manifest = {
        "format_version": 1,
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "counts": counts,
        "sha256": digests,
        "available": {name: bool(available.get(name, False)) for name in COLLECTIONS},
        "partial": not all(available.get(name, False) for name in COLLECTIONS),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_manifest(archive_dir: Path) -> dict:
    """Load the manifest and check every listed JSONL file against its digest."""
    archive_dir = Path(archive_dir)
    manifest_path = archive_dir / "manifest.json"
    if not manifest_path.is_file():
        raise TransferError(f"no manifest.json in {archive_dir}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TransferError(f"could not read {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise TransferError(f"{manifest_path}: manifest must be a JSON object")
    if manifest.get("format_version") != 1:
        raise TransferError(
            f"{manifest_path}: unsupported format_version {manifest.get('format_version')!r} (expected 1)"
        )
    digests = manifest.get("sha256")
    if not isinstance(digests, dict) or not digests:
        raise TransferError(f"{manifest_path}: manifest has no sha256 entries")
    for filename, expected in sorted(digests.items()):
        path = archive_dir / filename
        if not path.is_file():
            raise TransferError(f"archive file listed in manifest is missing: {filename}")
        actual = _sha256_file(path)
        if not isinstance(expected, str) or actual.lower() != expected.lower():
            raise TransferError(
                f"sha256 mismatch for {filename}: manifest has {expected}, file hashes to {actual}"
            )
    return manifest


def _archive_counts(archive_dir: Path) -> dict:
    counts = {}
    for name in COLLECTIONS:
        path = archive_dir / f"{name}.jsonl"
        if not path.is_file():
            counts[name] = 0
            continue
        total = 0
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except json.JSONDecodeError as exc:
                raise TransferError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
            total += 1
        counts[name] = total
    return counts


def _read_jsonl(archive_dir: Path, name: str) -> list:
    path = Path(archive_dir) / f"{name}.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise TransferError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
    return rows


def _job_op(row):
    if not isinstance(row, dict) or not isinstance(row.get("key"), str) or not row["key"]:
        return None
    if isinstance(row.get("entry"), dict):
        entry = row["entry"]
    else:
        entry = {k: v for k, v in row.items() if k != "key"}
    return {"op": "upsert", "key": row["key"], "entry": entry}


def _import_archive_events(client: RecordsClient, rows) -> tuple:
    """Validate archived events and post the not-yet-present ones with folded roles."""
    import sys

    tools_dir = str(Path(__file__).resolve().parents[1])
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import tracker

    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = {c: ("" if row.get(c) is None else str(row.get(c))) for c in tracker.EVENT_COLUMNS}
        if not (item["date"] and item["id"] and item["type"]):
            continue  # not an event row (e.g. a stub CSV an archive counted but never folded)
        if isinstance(row.get("seq"), int) and not isinstance(row.get("seq"), bool):
            item["seq"] = row["seq"]
        normalized.append(item)
    if not normalized:
        return 0, 0
    ordered = tracker.sort_events_chronological(normalized)
    errs = tracker.validate(ordered)
    if errs:
        raise TransferError("archived events do not validate:\n" + "\n".join(errs))
    final_roles, _ = tracker.fold(ordered)

    head_seq, existing = client.iter_all_events()
    existing_seqs = {r.get("seq") for r in existing if isinstance(r, dict) and isinstance(r.get("seq"), int)}
    if head_seq == 0:
        fresh = ordered
    else:
        fresh = [r for r in ordered if isinstance(r.get("seq"), int) and r["seq"] not in existing_seqs]
    if not fresh:
        return 0, 0
    posted = [{c: str(r.get(c, "")) for c in tracker.EVENT_COLUMNS} for r in fresh]
    for start in range(0, len(posted), 500):
        chunk = posted[start:start + 500]
        is_last = start + 500 >= len(posted)
        response = client.post_events(head_seq, chunk, final_roles if is_last else [])
        if isinstance(response, dict) and isinstance(response.get("head_seq"), int):
            head_seq = response["head_seq"]
        else:
            head_seq += len(chunk)
    return len(posted), len(final_roles)


def import_archive(
    archive_dir: Path,
    client: Optional[RecordsClient] = None,
    *,
    dry_run: bool = False,
) -> dict:
    """Verify an archive and, for a live API import, upload jobs, kv rows, events and roles.

    A dry run (or a file-backend import) only verifies and summarises.
    """
    manifest = verify_manifest(archive_dir)
    counts = _archive_counts(Path(archive_dir))
    applied = False
    jobs_imported = 0
    kv_imported = 0
    events_imported = 0
    roles_imported = 0
    if client is not None and not dry_run:
        job_ops = [op for op in (_job_op(row) for row in _read_jsonl(archive_dir, "jobs")) if op is not None]
        for start in range(0, len(job_ops), 100):
            client.batch_jobs(job_ops[start : start + 100])
        jobs_imported = len(job_ops)
        for row in _read_jsonl(archive_dir, "kv"):
            if not isinstance(row, dict):
                continue
            ns = row.get("ns", "company_research")
            key = row.get("key")
            if not isinstance(ns, str) or not isinstance(key, str) or not key:
                continue
            value = row["value"] if "value" in row else row
            client.put_kv(ns, key, value)
            kv_imported += 1
        events_imported, roles_imported = _import_archive_events(client, _read_jsonl(archive_dir, "events"))
        applied = True
    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "applied": applied,
        "jobs_imported": jobs_imported,
        "kv_imported": kv_imported,
        "events_imported": events_imported,
        "roles_imported": roles_imported,
        "source": manifest.get("source"),
        "exported_at": manifest.get("exported_at"),
        "counts": counts,
        "manifest_counts": manifest.get("counts", {}),
        "files_checked": sorted((manifest.get("sha256") or {}).keys()),
        "client": "api" if client is not None else "file",
    }


def _snapshot(client: RecordsClient) -> dict:
    health = client.health()
    schema_version = health.get("schema_version") if isinstance(health, dict) else None
    files = client.list_files()
    file_digests = {}
    for row in files:
        if isinstance(row, dict) and row.get("r2_key"):
            file_digests[row["r2_key"]] = row.get("sha256")
    counts = {"files": len(files)}
    jobs, jobs_available = _api_jobs(client)
    counts["jobs"] = len(jobs) if jobs_available else None
    events, events_available = _api_events(client)
    counts["events"] = len(events) if events_available else None
    roles, roles_available = _api_roles(client)
    counts["roles"] = len(roles) if roles_available else None
    return {
        "schema_version": schema_version,
        "files_count": len(files),
        "counts": counts,
        "files": file_digests,
    }


def compare_environments(primary_client: RecordsClient, other_client: RecordsClient) -> dict:
    primary = _snapshot(primary_client)
    other = _snapshot(other_client)
    diffs = []

    if primary["schema_version"] != other["schema_version"]:
        diffs.append(
            f"schema_version: primary={primary['schema_version']!r} other={other['schema_version']!r}"
        )

    for name in ("files", "events", "jobs", "roles"):
        primary_count = primary["counts"].get(name)
        other_count = other["counts"].get(name)
        if primary_count is None or other_count is None:
            continue
        if primary_count != other_count:
            diffs.append(f"{name} count: primary={primary_count} other={other_count}")

    primary_files = primary["files"]
    other_files = other["files"]
    for key in sorted(set(primary_files) | set(other_files)):
        if key not in other_files:
            diffs.append(f"files[{key}]: only in primary")
        elif key not in primary_files:
            diffs.append(f"files[{key}]: only in other")
        elif primary_files[key] != other_files[key]:
            diffs.append(
                f"files[{key}].sha256: primary={primary_files[key]} other={other_files[key]}"
            )

    return {"match": not diffs, "diffs": diffs, "primary": primary, "other": other}
