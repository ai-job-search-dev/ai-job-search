"""Append events through the records API (and file fallback), rebuild roles, import logs (stdlib only).

tracker.py owns every lifecycle rule; this module reads the whole log, merges
the new rows in (date, seq) order, validates with tracker.validate, folds the
touched role projections, and posts them with the head_seq optimistic guard.
A 409 means another writer landed first: re-read and re-validate (which fails
cleanly, without appending, when the concurrent write made ours invalid).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

_TOOLS = Path(__file__).resolve().parents[1]
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import tracker  # noqa: E402

from .client import RecordsClient, RecordsError
from .report_gen import generate_and_publish_report

ROOT = Path(__file__).resolve().parents[2]
POST_CHUNK = 500


def _normalize_row(item: dict, *, seq=None) -> dict:
    row = {}
    for column in tracker.EVENT_COLUMNS:
        value = item.get(column, "")
        row[column] = "" if value is None else str(value)
    if not row["id"] and item.get("rid") is not None:
        row["id"] = str(item["rid"])
    if seq is not None:
        row["seq"] = seq
    elif isinstance(item.get("seq"), int) and not isinstance(item.get("seq"), bool):
        row["seq"] = item["seq"]
    return row


def _rid_of(item: dict) -> str:
    return str(item.get("id") or item.get("rid") or "")


def append_events_api(items, client: RecordsClient, *, root=ROOT, max_retries=3, trigger_report=True) -> dict:
    """Append items through /api/events with optimistic-concurrency retries.

    Returns {ok, head_seq, inserted, seqs, roles, attempts}. Validation errors
    (including a concurrent double-`applied`) raise RecordsError immediately,
    without a retry and without appending anything.
    """
    items = list(items)
    if not items:
        raise RecordsError("append_events_api needs at least one event row")
    attempts_max = max(1, int(max_retries))
    touched_ids = {_rid_of(item) for item in items}
    last_error: Optional[RecordsError] = None
    for attempt in range(1, attempts_max + 1):
        head_seq, existing_raw = client.iter_all_events()
        existing = [_normalize_row(row) for row in existing_raw if isinstance(row, dict)]
        new_rows = [_normalize_row(item, seq=head_seq + index + 1) for index, item in enumerate(items)]
        merged = tracker.sort_events_chronological(existing + new_rows)
        errs = tracker.validate(merged)
        if errs:
            raise RecordsError("invalid events:\n" + "\n".join(errs), status=400, error="invalid_event")
        folded, fold_errs = tracker.fold(merged)
        if fold_errs:  # pragma: no cover - validate() already ran fold
            raise RecordsError("invalid events:\n" + "\n".join(fold_errs), status=400, error="invalid_event")
        touched_roles = [role for role in folded if role["id"] in touched_ids]
        posted = [{c: row[c] for c in tracker.EVENT_COLUMNS} for row in new_rows]
        try:
            response = client.post_events(head_seq, posted, touched_roles)
        except RecordsError as exc:
            if exc.status == 409:
                last_error = exc
                continue
            raise
        result = {
            "ok": True,
            "head_seq": response.get("head_seq", head_seq + len(posted)) if isinstance(response, dict) else head_seq + len(posted),
            "inserted": len(posted),
            "seqs": response.get("seqs", []) if isinstance(response, dict) else [],
            "roles": folded,
            "attempts": attempt,
        }
        if trigger_report:
            try:
                generate_and_publish_report(Path(root), client)
            except Exception as exc:  # noqa: BLE001 - the event is committed; a report failure must not undo it
                print(f"records: warning: report generation failed after the event write: {exc}", file=sys.stderr)
        return result
    raise RecordsError(
        f"events log changed concurrently {attempts_max} time(s); nothing was appended. Re-run the command.",
        status=409,
        error="conflict",
    ) from last_error


def retract_event(events_path, rid, seq, note, *, on=None, client=None):
    """Append a retract event naming seq in value, with note as the required reason."""
    if isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
        raise ValueError(f"retract seq must be a positive integer, got {seq!r}")
    if not str(note or "").strip():
        raise ValueError("retract requires a note (the reason for the retraction)")
    item = {
        "date": on or tracker.today(),
        "id": str(rid),
        "type": "retract",
        "company": "",
        "role": "",
        "field": "",
        "value": str(seq),
        "note": str(note),
        "artifact": "",
        "commit": "",
    }
    if client is not None:
        roles = append_events_api([item], client)["roles"]
        return next((r for r in roles if r["id"] == str(rid)), None)
    roles = tracker.append_events(Path(events_path), [item])
    return next((r for r in roles if r["id"] == str(rid)), None)


def rebuild_roles_api(client: RecordsClient) -> dict:
    """Fold the whole log and replace the /api/roles projections with the result."""
    head_seq, rows_raw = client.iter_all_events()
    rows = [_normalize_row(row) for row in rows_raw if isinstance(row, dict)]
    ordered = tracker.sort_events_chronological(rows)
    errs = tracker.validate(ordered)
    if errs:
        raise RecordsError("invalid events:\n" + "\n".join(errs), status=400, error="invalid_event")
    roles, _ = tracker.fold(ordered)
    response = client.rebuild_roles(roles, expect_head_seq=head_seq)
    return {
        "ok": True,
        "count": len(roles),
        "head_seq": response.get("head_seq", head_seq) if isinstance(response, dict) else head_seq,
        "roles": roles,
    }


def url_match_key(url) -> str:
    """Normalized host+path for URL matching: case-insensitive host, no trailing slash."""
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").rstrip("/")
    if host:
        return f"{host}{path}"
    return path.lower() or text.lower()


def _job_key_and_url(row):
    entry = row.get("entry") if isinstance(row, dict) and isinstance(row.get("entry"), dict) else row
    if not isinstance(entry, dict):
        return "", ""
    key = row.get("key") or entry.get("key") or ""
    url = entry.get("url") or row.get("url") or ""
    return str(key), str(url)


def import_events_csv(events_path: Path, client: Optional[RecordsClient], *, root=ROOT, dry_run=False, backfill_job_key=True) -> dict:
    """Validate a CSV events log and upload it (in <=500-row chunks) with its folded roles.

    Roles lacking job_key are matched to jobs by URL (exact first, then the
    normalized host+path) and get a synthetic `set job_key` event dated at the
    role's latest event, so the chronological check stays valid.
    """
    rows = tracker.read_events(Path(events_path))
    errs = tracker.validate(rows)
    if errs:
        raise RecordsError("invalid events:\n" + "\n".join(errs), status=400, error="invalid_event")
    roles, _ = tracker.fold(rows)

    exact: dict = {}
    normalized: dict = {}
    if backfill_job_key and client is not None:
        for job in client.iter_all_jobs():
            if not isinstance(job, dict) or job.get("deleted_at") is not None:
                continue
            key, url = _job_key_and_url(job)
            if key and url:
                exact.setdefault(url, key)
                normalized.setdefault(url_match_key(url), key)

    synthetic = []
    job_keys: dict = {}
    unmatched_roles = []
    for role in roles:
        rid = role["id"]
        if role.get("job_key"):
            continue
        url = str(role.get("url", ""))
        key = exact.get(url) or (normalized.get(url_match_key(url)) if url else None)
        if key:
            job_keys[rid] = key
            latest = max((ev["date"] for ev in role.get("events", [])), default=role.get("found_on", tracker.today()))
            synthetic.append({
                "date": latest, "id": rid, "type": "set", "company": "", "role": "",
                "field": "job_key", "value": key, "note": "", "artifact": "", "commit": "",
                "_line": len(rows) + len(synthetic) + 2,
            })
        else:
            unmatched_roles.append(rid)

    merged = tracker.sort_events_chronological(list(rows) + synthetic)
    errs = tracker.validate(merged)
    if errs:
        raise RecordsError("invalid events:\n" + "\n".join(errs), status=400, error="invalid_event")
    final_roles, _ = tracker.fold(merged)
    posted_rows = [{c: str(row.get(c, "")) for c in tracker.EVENT_COLUMNS} for row in merged]

    head_seq = None
    if not dry_run:
        if client is None:
            raise RecordsError("import_events_csv requires a records client (set RECORDS_URL)", status=400, error="invalid_client")
        head_seq, _existing = client.iter_all_events()
        for start in range(0, len(posted_rows), POST_CHUNK):
            chunk = posted_rows[start:start + POST_CHUNK]
            is_last = start + POST_CHUNK >= len(posted_rows)
            response = client.post_events(head_seq, chunk, final_roles if is_last else [])
            if isinstance(response, dict) and isinstance(response.get("head_seq"), int):
                head_seq = response["head_seq"]
            else:
                head_seq = (head_seq or 0) + len(chunk)
    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "events": len(posted_rows),
        "imported_events": 0 if dry_run else len(posted_rows),
        "roles": len(final_roles),
        "job_keys": job_keys,
        "unmatched_roles": unmatched_roles,
        "head_seq": head_seq,
    }


def _demo_job_op(role: dict) -> dict:
    fit = role.get("fit")
    location = role.get("location_mode")
    return {
        "op": "upsert",
        "key": f"demo-{role['id']}",
        "entry": {
            "title": role.get("role", ""),
            "company": role.get("company", ""),
            "url": role.get("url", ""),
            "status": "ranked",
            "rank_score": fit if isinstance(fit, int) else 70,
            "remote_status": location if location in ("remote", "hybrid", "onsite") else "",
            "first_seen": role.get("found_on", ""),
        },
    }


def seed_demo_data(root: Path, client: Optional[RecordsClient], *, dry_run=False) -> dict:
    """Seed jobs, events (with job_key backfill) and the report from tracker/examples/events.csv."""
    root = Path(root)
    events_path = root / "tracker" / "examples" / "events.csv"
    rows = tracker.read_events(events_path)
    errs = tracker.validate(rows)
    if errs:
        raise RecordsError("invalid example events:\n" + "\n".join(errs), status=400, error="invalid_event")
    roles, _ = tracker.fold(rows)
    ops = [_demo_job_op(role) for role in roles]

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "jobs": len(ops),
            "roles": len(roles),
            "events": len(rows),
            "seeded_events": False,
            "head_seq": None,
        }
    if client is None:
        raise RecordsError("seed-demo requires a records client (set RECORDS_URL)", status=400, error="invalid_client")
    for start in range(0, len(ops), 100):
        client.batch_jobs(ops[start:start + 100])
    head_seq, _existing = client.iter_all_events()
    seeded = False
    if head_seq == 0:
        imported = import_events_csv(events_path, client, root=root)
        head_seq = imported.get("head_seq") or 0
        seeded = True
    generate_and_publish_report(root, client)
    return {
        "ok": True,
        "dry_run": False,
        "jobs": len(ops),
        "roles": len(roles),
        "events": len(rows),
        "seeded_events": seeded,
        "head_seq": head_seq,
    }
