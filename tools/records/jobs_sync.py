"""Snapshot sync for seen_jobs.json against /api/jobs (stdlib only).

Two worktrees may edit the same seen_jobs file between pulls. `pull_jobs`
rewrites the local file plus a `<name>.base.json` sidecar holding the seen
map and the server `updated_at` per key that it came from. `push_jobs` diffs
the local file against that base, sends optimistic batch ops, and on a 409
runs a field-level three-way merge (base/local/remote) so disjoint edits
combine instead of one overwriting the other. A genuine same-field conflict
raises SyncConflictError without touching either side.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

from .client import RecordsClient, RecordsError

BATCH_LIMIT = 100


class _MissingType:
    def __repr__(self):  # pragma: no cover - cosmetic
        return "<missing>"


_MISSING = _MissingType()


def _fmt(value) -> str:
    if value is _MISSING:
        return "<missing>"
    return repr(value)


class SyncConflictError(RuntimeError):
    """Local and remote jobs diverged on the same fields; neither was overwritten."""

    def __init__(self, conflicts=None, message=None):
        if isinstance(conflicts, str) and message is None:
            message = conflicts
            conflicts = []
        self.conflicts = list(conflicts or [])
        if message is None:
            lines = []
            for conflict in self.conflicts:
                if not isinstance(conflict, dict):
                    lines.append(str(conflict))
                    continue
                key = conflict.get("key", "<unknown key>")
                fields = conflict.get("fields")
                if isinstance(fields, list) and fields:
                    parts = []
                    for item in fields:
                        if isinstance(item, dict):
                            parts.append(
                                f"{item.get('field')} "
                                f"(base={_fmt(item.get('base', _MISSING))}, "
                                f"local={_fmt(item.get('local', _MISSING))}, "
                                f"remote={_fmt(item.get('remote', _MISSING))})"
                            )
                        else:
                            parts.append(str(item))
                    lines.append(f"{key}: " + "; ".join(parts))
                else:
                    lines.append(
                        f"{key}: base={_fmt(conflict.get('base', _MISSING))}, "
                        f"local={_fmt(conflict.get('local', _MISSING))}, "
                        f"remote={_fmt(conflict.get('remote', _MISSING))}"
                    )
            message = "sync conflict on job(s): " + " | ".join(lines) if lines else "sync conflict"
        super().__init__(message)


def _write_json_atomic(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def base_path_for(state_path: Path) -> Path:
    state_path = Path(state_path)
    return state_path.with_name(f"{state_path.stem}.base{state_path.suffix}")


def load_seen_doc(path: Path):
    """Return (doc, seen-map) for a {"seen": {...}} doc or a flat map.

    A missing file yields ({"seen": {}}, {}); unreadable or wrongly-shaped
    content raises ValueError (never sys.exit, unlike the file-only loader).
    """
    path = Path(path)
    if not path.is_file():
        return {"seen": {}}, {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not read {path}: {exc}") from exc
    if isinstance(doc, dict) and isinstance(doc.get("seen"), dict):
        return doc, doc["seen"]
    if isinstance(doc, dict):
        return {"seen": doc}, doc
    raise ValueError(f"{path}: expected an object of job entries")


def _load_base(base_path: Path):
    base_path = Path(base_path)
    if not base_path.is_file():
        return {}, {}
    doc, seen = load_seen_doc(base_path)
    updated = doc.get("updated_at") if isinstance(doc, dict) else None
    if not isinstance(updated, dict):
        updated = {}
    return copy.deepcopy(seen), dict(updated)


def _row_entry(row):
    if isinstance(row, dict) and isinstance(row.get("entry"), dict):
        return copy.deepcopy(row["entry"])
    if isinstance(row, dict):
        skip = {"key", "entry", "status", "rank_score", "remote_status", "company", "title", "first_seen", "updated_at", "deleted_at"}
        derived = {k: v for k, v in row.items() if k not in skip}
        # Flat rows (an older export) carry the entry fields at the top level.
        entry = dict(derived)
        for field in ("status", "company", "title"):
            if field in row and field not in entry:
                entry[field] = row[field]
        return entry
    return {}


def pull_jobs(state_path: Path, client: RecordsClient) -> dict:
    state_path = Path(state_path)
    seen_map = {}
    updated_map = {}
    for row in client.iter_all_jobs():
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key:
            continue
        if row.get("deleted_at") is not None:
            continue
        seen_map[key] = _row_entry(row)
        if isinstance(row.get("updated_at"), str):
            updated_map[key] = row["updated_at"]
    seen_map = {key: seen_map[key] for key in sorted(seen_map)}
    updated_map = {key: updated_map[key] for key in sorted(updated_map) if key in seen_map}
    state_path.parent.mkdir(parents=True, exist_ok=True)
    base_path = base_path_for(state_path)
    _write_json_atomic(state_path, {"seen": seen_map})
    _write_json_atomic(base_path, {"seen": seen_map, "updated_at": updated_map})
    return {"count": len(seen_map), "state_path": str(state_path), "base_path": str(base_path)}


def three_way_merge(base_entry: dict, local_entry: dict, remote_entry: dict):
    base_entry = base_entry or {}
    local_entry = local_entry or {}
    remote_entry = remote_entry or {}
    merged = {}
    conflicts = []
    for field in sorted(set(base_entry) | set(local_entry) | set(remote_entry)):
        base_val = base_entry.get(field, _MISSING)
        local_val = local_entry.get(field, _MISSING)
        remote_val = remote_entry.get(field, _MISSING)
        local_changed = local_val != base_val
        remote_changed = remote_val != base_val
        if not local_changed and not remote_changed:
            if base_val is not _MISSING:
                merged[field] = copy.deepcopy(base_val)
        elif local_changed and not remote_changed:
            if local_val is not _MISSING:
                merged[field] = copy.deepcopy(local_val)
        elif remote_changed and not local_changed:
            if remote_val is not _MISSING:
                merged[field] = copy.deepcopy(remote_val)
        else:
            if local_val == remote_val:
                if local_val is not _MISSING:
                    merged[field] = copy.deepcopy(local_val)
            else:
                conflicts.append(
                    {
                        "field": field,
                        "base": None if base_val is _MISSING else copy.deepcopy(base_val),
                        "local": None if local_val is _MISSING else copy.deepcopy(local_val),
                        "remote": None if remote_val is _MISSING else copy.deepcopy(remote_val),
                    }
                )
                if base_val is not _MISSING:
                    merged[field] = copy.deepcopy(base_val)
    return merged, conflicts


def compute_diff(local_seen: dict, base_seen: dict, base_updated: dict) -> list:
    ops = []
    for key in sorted(set(local_seen) | set(base_seen)):
        if key in local_seen and key not in base_seen:
            ops.append({"op": "upsert", "key": key, "entry": local_seen[key], "expect_updated_at": None})
        elif key in local_seen and key in base_seen:
            if local_seen[key] != base_seen[key]:
                ops.append(
                    {
                        "op": "upsert",
                        "key": key,
                        "entry": local_seen[key],
                        "expect_updated_at": base_updated.get(key),
                    }
                )
        else:
            ops.append({"op": "delete", "key": key, "expect_updated_at": base_updated.get(key)})
    return ops


def _result_updated_at(payload, results_by_key, key):
    if key in results_by_key:
        value = results_by_key[key]
        if isinstance(value, dict) and isinstance(value.get("updated_at"), str):
            return value["updated_at"]
        if isinstance(value, str):
            return value
    if isinstance(payload, dict) and isinstance(payload.get("updated_at"), str):
        return payload["updated_at"]
    return None


def _fetch_remote(client, key, conflict):
    """Return (remote_entry_or_None, remote_updated_at_or_None, remote_deleted)."""
    entry_present = isinstance(conflict, dict) and "entry" in conflict
    if entry_present and conflict.get("entry") is not None:
        remote_entry = copy.deepcopy(conflict["entry"]) if isinstance(conflict["entry"], dict) else {}
        deleted_at = conflict.get("deleted_at")
        if deleted_at is not None:
            return remote_entry, None, True
        actual = conflict.get("actual_updated_at")
        return remote_entry, actual if isinstance(actual, str) else None, False
    # Entry absent (or null): ask the server for the current row.
    try:
        row = client.get_job(key, include_deleted=True)
    except RecordsError as exc:
        if exc.status == 404:
            return None, None, True
        raise
    if not isinstance(row, dict):
        return None, None, True
    if row.get("deleted_at") is not None:
        entry = row.get("entry") if isinstance(row.get("entry"), dict) else None
        return (copy.deepcopy(entry) if entry is not None else None), None, True
    entry = row.get("entry") if isinstance(row.get("entry"), dict) else _row_entry(row)
    updated = row.get("updated_at") if isinstance(row.get("updated_at"), str) else None
    return copy.deepcopy(entry), updated, False


def push_jobs(state_path: Path, client: RecordsClient, *, max_retries: int = 3) -> dict:
    state_path = Path(state_path)
    _, local_seen = load_seen_doc(state_path)
    working_seen = copy.deepcopy(local_seen)
    base_seen, base_updated = _load_base(base_path_for(state_path))

    uploaded = 0
    deleted = 0
    merged = 0
    attempts = max(1, int(max_retries))
    last_conflicts: list = []

    for attempt in range(attempts):
        ops = compute_diff(working_seen, base_seen, base_updated)
        if not ops:
            if attempt == 0 and uploaded == 0 and deleted == 0 and merged == 0:
                return {"uploaded": 0, "deleted": 0, "merged": 0, "retries": 0}
            # Everything already synced (e.g. an identical-value merge).
            pruned = {k: v for k, v in base_updated.items() if k in working_seen}
            _write_json_atomic(
                base_path_for(state_path),
                {"seen": copy.deepcopy(working_seen), "updated_at": pruned},
            )
            return {"uploaded": uploaded, "deleted": deleted, "merged": merged, "retries": attempt}

        conflict_error = None
        conflict_chunk = None
        for start in range(0, len(ops), BATCH_LIMIT):
            chunk = ops[start : start + BATCH_LIMIT]
            try:
                payload = client.batch_jobs(chunk)
            except RecordsError as exc:
                if exc.status != 409:
                    raise
                conflict_error = exc
                conflict_chunk = chunk
                break
            results_by_key = {}
            if isinstance(payload, dict) and isinstance(payload.get("results"), list):
                for item in payload["results"]:
                    if isinstance(item, dict) and isinstance(item.get("key"), str):
                        results_by_key[item["key"]] = item
            for op in chunk:
                key = op["key"]
                stamp = _result_updated_at(payload, results_by_key, key)
                if op["op"] == "upsert":
                    uploaded += 1
                    base_seen[key] = copy.deepcopy(working_seen[key])
                    if stamp is not None:
                        base_updated[key] = stamp
                else:
                    deleted += 1
                    base_seen.pop(key, None)
                    base_updated.pop(key, None)

        if conflict_error is None:
            pruned = {k: v for k, v in base_updated.items() if k in working_seen}
            _write_json_atomic(
                base_path_for(state_path),
                {"seen": copy.deepcopy(working_seen), "updated_at": pruned},
            )
            return {"uploaded": uploaded, "deleted": deleted, "merged": merged, "retries": attempt}

        # --- 409: resolve against the conflicting keys, then retry. ---
        payload = conflict_error.payload if isinstance(conflict_error.payload, dict) else {}
        raw_conflicts = payload.get("conflicts") if isinstance(payload.get("conflicts"), list) else []
        by_key = {}
        for item in raw_conflicts:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                by_key[item["key"]] = item
        if not by_key:
            for op in conflict_chunk or []:
                if "expect_updated_at" not in op:
                    continue
                try:
                    row = client.get_job(op["key"], include_deleted=True)
                except RecordsError as exc:
                    if exc.status == 404:
                        by_key[op["key"]] = {"key": op["key"], "expected_updated_at": op.get("expect_updated_at"), "actual_updated_at": None, "deleted_at": None, "entry": None}
                        continue
                    raise
                actual = row.get("updated_at") if isinstance(row, dict) and row.get("deleted_at") is None else None
                if actual != op.get("expect_updated_at"):
                    conf = {"key": op["key"], "expected_updated_at": op.get("expect_updated_at"), "actual_updated_at": actual, "deleted_at": row.get("deleted_at") if isinstance(row, dict) else None}
                    if isinstance(row, dict) and isinstance(row.get("entry"), dict):
                        conf["entry"] = row["entry"]
                    by_key[op["key"]] = conf
        if not by_key:
            raise conflict_error

        pending = {}  # key -> (merged_entry, remote_entry, remote_updated_at)
        identical = []  # keys resolved with no content merge
        unresolvable = []
        for key in sorted(by_key):
            conflict = by_key[key]
            remote_entry, remote_updated, remote_deleted = _fetch_remote(client, key, conflict)
            base_entry = base_seen.get(key)
            local_deleted = key not in working_seen
            local_entry = working_seen.get(key)

            if local_deleted and remote_deleted:
                identical.append(("delete-both", key, None, None, None))
            elif local_deleted and not remote_deleted:
                if base_entry is not None and remote_entry == base_entry:
                    identical.append(("delete-with-unchanged-remote", key, remote_entry, remote_updated, None))
                else:
                    unresolvable.append(
                        {
                            "key": key,
                            "fields": [{"field": "__entry__", "base": copy.deepcopy(base_entry), "local": None, "remote": copy.deepcopy(remote_entry)}],
                            "base": copy.deepcopy(base_entry),
                            "local": None,
                            "remote": copy.deepcopy(remote_entry),
                        }
                    )
            elif not local_deleted and remote_deleted:
                if base_entry is not None and local_entry == base_entry:
                    identical.append(("modify-unchanged-vs-delete", key, None, None, None))
                else:
                    unresolvable.append(
                        {
                            "key": key,
                            "fields": [{"field": "__entry__", "base": copy.deepcopy(base_entry), "local": copy.deepcopy(local_entry), "remote": None}],
                            "base": copy.deepcopy(base_entry),
                            "local": copy.deepcopy(local_entry),
                            "remote": None,
                        }
                    )
            else:
                if remote_entry == local_entry:
                    identical.append(("upsert-identical", key, remote_entry, remote_updated, None))
                else:
                    merged_entry, field_conflicts = three_way_merge(base_entry or {}, local_entry or {}, remote_entry or {})
                    if field_conflicts:
                        unresolvable.append(
                            {
                                "key": key,
                                "fields": field_conflicts,
                                "base": copy.deepcopy(base_entry or {}),
                                "local": copy.deepcopy(local_entry or {}),
                                "remote": copy.deepcopy(remote_entry or {}),
                            }
                        )
                    else:
                        pending[key] = (merged_entry, remote_entry, remote_updated)

        if unresolvable:
            # Do not overwrite the local state file or the remote.
            raise SyncConflictError(unresolvable)

        for kind, key, remote_entry, remote_updated, _ in identical:
            merged += 1
            if kind in ("delete-both", "modify-unchanged-vs-delete"):
                # Local kept its value only in the second kind; both sides
                # now agree the base is gone/unmoved -- for the
                # modify-unchanged case the local copy equals the base, so
                # dropping it from the base would delete it on retry.
                if kind == "delete-both":
                    base_seen.pop(key, None)
                    base_updated.pop(key, None)
                elif remote_updated is not None:
                    base_updated[key] = remote_updated
            else:
                base_seen[key] = copy.deepcopy(remote_entry)
                if remote_updated is not None:
                    base_updated[key] = remote_updated
        for key, (merged_entry, remote_entry, remote_updated) in pending.items():
            merged += 1
            working_seen[key] = merged_entry
            base_seen[key] = copy.deepcopy(remote_entry)
            if remote_updated is not None:
                base_updated[key] = remote_updated
            else:
                base_updated.pop(key, None)
        if pending:
            _write_json_atomic(state_path, {"seen": working_seen})
        last_conflicts = raw_conflicts
        # loop: recompute the diff against the refreshed base and retry

    raise SyncConflictError(last_conflicts or [{"key": "<unknown>", "fields": [{"field": "__entry__", "base": None, "local": None, "remote": None}]}])


def import_seen_jobs(seen_path: Path, client, *, dry_run: bool = False) -> dict:
    seen_path = Path(seen_path)
    _, seen_map = load_seen_doc(seen_path)
    keys = sorted(seen_map)
    batches = (len(keys) + BATCH_LIMIT - 1) // BATCH_LIMIT if keys else 0
    if dry_run:
        return {"count": len(keys), "batches": batches, "dry_run": True}
    if client is None:
        raise ValueError("import_seen_jobs requires a records client (set RECORDS_URL)")
    updated_map = {}
    for start in range(0, len(keys), BATCH_LIMIT):
        chunk_keys = keys[start : start + BATCH_LIMIT]
        ops = [{"op": "upsert", "key": key, "entry": seen_map[key]} for key in chunk_keys]
        payload = client.batch_jobs(ops)
        results_by_key = {}
        if isinstance(payload, dict) and isinstance(payload.get("results"), list):
            for item in payload["results"]:
                if isinstance(item, dict) and isinstance(item.get("key"), str):
                    results_by_key[item["key"]] = item
        for key in chunk_keys:
            stamp = _result_updated_at(payload, results_by_key, key)
            if stamp is not None:
                updated_map[key] = stamp
    _write_json_atomic(base_path_for(seen_path), {"seen": copy.deepcopy(seen_map), "updated_at": {k: updated_map[k] for k in sorted(updated_map)}})
    return {"count": len(keys), "batches": batches, "dry_run": False}
