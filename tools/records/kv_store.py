"""KV access over the API when configured, else the local file layout (stdlib only).

Local mapping (root-relative):
    company_research       -> company_research/<key>.json
    gmail_sync/job_scraper/system -> <ns>/<key>.json
    anything else          -> .records_kv/<ns>/<key>.json
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .client import RecordsClient, RecordsError, _UNSET

FILE_NAMESPACES = ("gmail_sync", "job_scraper", "system")


def _validate_key(key) -> str:
    key = str(key)
    if not key or "/" in key or "\\" in key or key in (".", ".."):
        raise ValueError(f"invalid kv key: {key!r}")
    return key


def _validate_ns(ns) -> str:
    ns = str(ns)
    if not ns or "/" in ns or "\\" in ns or ns in (".", ".."):
        raise ValueError(f"invalid kv namespace: {ns!r}")
    return ns


def local_kv_path(root: Path, ns: str, key: str) -> Path:
    ns = _validate_ns(ns)
    key = _validate_key(key)
    root = Path(root)
    if ns == "company_research":
        return root / "company_research" / f"{key}.json"
    if ns in FILE_NAMESPACES:
        return root / ns / f"{key}.json"
    return root / ".records_kv" / ns / f"{key}.json"


def _local_dir(root: Path, ns: str) -> Path:
    ns = _validate_ns(ns)
    root = Path(root)
    if ns == "company_research":
        return root / "company_research"
    if ns in FILE_NAMESPACES:
        return root / ns
    return root / ".records_kv" / ns


def _format_ns_utc(mtime_ns: int) -> str:
    sec, nsec = divmod(mtime_ns, 1_000_000_000)
    moment = datetime.fromtimestamp(sec, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{nsec // 1_000_000:03d}Z"


def _local_updated_at(path: Path):
    if not path.is_file():
        return None
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return None
    return _format_ns_utc(mtime_ns)


def _write_json_atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def kv_list(root: Path, ns: str, client=None) -> list:
    _validate_ns(ns)
    if client is not None:
        return client.list_kv(ns)
    directory = _local_dir(Path(root), ns)
    if not directory.is_dir():
        return []
    rows = []
    for path in sorted(directory.glob("*.json"), key=lambda p: p.name):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"could not read {path}: {exc}") from exc
        rows.append({"key": path.stem, "value": value, "updated_at": _local_updated_at(path)})
    return rows


def kv_get(root: Path, ns: str, key: str, client=None) -> dict:
    _validate_ns(ns)
    _validate_key(key)
    if client is not None:
        return client.get_kv(ns, key)
    path = local_kv_path(Path(root), ns, key)
    if not path.is_file():
        raise RecordsError(f"kv {ns}/{key} not found", status=404, error="not_found", payload={"error": "not_found"})
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not read {path}: {exc}") from exc
    return {"ns": ns, "key": key, "value": value, "updated_at": _local_updated_at(path)}


def kv_put(root: Path, ns: str, key: str, value, client=None, *, expect_updated_at=_UNSET) -> dict:
    _validate_ns(ns)
    _validate_key(key)
    if client is not None:
        if expect_updated_at is _UNSET:
            return client.put_kv(ns, key, value)
        return client.put_kv(ns, key, value, expect_updated_at=expect_updated_at)
    path = local_kv_path(Path(root), ns, key)
    prev_ns = None
    prev_updated = None
    if path.is_file():
        try:
            prev_ns = path.stat().st_mtime_ns
            prev_updated = _format_ns_utc(prev_ns)
        except OSError:
            prev_ns = None
            prev_updated = None
    if expect_updated_at is not _UNSET and expect_updated_at != prev_updated:
        current_row = None
        if path.is_file():
            try:
                current_value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                current_value = None
            current_row = {"ns": ns, "key": key, "value": current_value, "updated_at": prev_updated}
        raise RecordsError(
            "KV entry changed concurrently.",
            status=409,
            error="conflict",
            payload={"error": "conflict", "message": "KV entry changed concurrently.", "current": current_row},
        )
    _write_json_atomic(path, value)
    curr_updated = _local_updated_at(path)
    if prev_updated is not None and (curr_updated is None or curr_updated <= prev_updated):
        st = path.stat()
        next_ns = ((max(st.st_mtime_ns, prev_ns or 0) // 1_000_000) + 1) * 1_000_000
        os.utime(path, ns=(st.st_atime_ns, next_ns))
    return {"ok": True, "ns": ns, "key": key, "value": copy.deepcopy(value), "updated_at": _local_updated_at(path)}


def kv_delete(root: Path, ns: str, key: str, client=None) -> dict:
    _validate_ns(ns)
    _validate_key(key)
    if client is not None:
        return client.delete_kv(ns, key)
    path = local_kv_path(Path(root), ns, key)
    existed = path.is_file()
    if existed:
        path.unlink()
    return {"ok": True, "deleted": existed, "ns": ns, "key": key}


def import_research_dir(research_dir: Path, client, *, dry_run: bool = False) -> dict:
    research_dir = Path(research_dir)
    files = sorted(research_dir.glob("*.json"), key=lambda p: p.name) if research_dir.is_dir() else []
    if not dry_run and client is None:
        raise ValueError("import_research_dir requires a records client (set RECORDS_URL)")
    count = 0
    for path in files:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"could not read {path}: {exc}") from exc
        key = _validate_key(path.stem)
        count += 1
        if not dry_run:
            client.put_kv("company_research", key, value)
    return {"count": count, "imported": 0 if dry_run else count, "ns": "company_research", "dry_run": bool(dry_run)}
