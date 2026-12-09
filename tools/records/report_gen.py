"""Build the dashboard report payload from roles, and publish it (stdlib only).

The payload is upstream's report_data.load() over a temporary tree holding the
derived job_search_tracker.csv plus each pack's outcome.md (local copies, and
the API's copies when a client is given), rendered by html_report. The JSON
form converts dates to ISO strings and counters/sets to plain containers while
preserving every computed key and value.
"""
from __future__ import annotations

import datetime
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Optional

_TOOLS = Path(__file__).resolve().parents[1]
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import html_report  # noqa: E402
import report_data  # noqa: E402
import tracker  # noqa: E402

from .client import RecordsClient

ROOT = Path(__file__).resolve().parents[2]


def _json_safe(value, key=None):
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if key == "archives":
            safe = []
            for item in value:
                if isinstance(item, (list, tuple)) and item and isinstance(item[0], (str, Path)):
                    # A pack's folder path in the temp tree names the machine, not the data.
                    item = [Path(item[0]).name, *item[1:]]
                safe.append(_json_safe(item))
            return safe
        return [_json_safe(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(str(item) for item in value)
    if isinstance(value, Path):
        return str(value)
    return value


def _roles_for(root: Path, client: Optional[RecordsClient]) -> list:
    if client is not None:
        roles = [dict(r) for r in client.list_roles() if isinstance(r, dict)]
        if roles:
            return [{k: v for k, v in role.items() if k != "head_seq"} for role in roles]
        _, rows = client.iter_all_events()
        normalized = [tracker._api_row_to_event(r) for r in rows if isinstance(r, dict)]
        folded, errs = tracker.fold(tracker.sort_events_chronological(normalized))
        if errs:
            raise ValueError("invalid events log\n" + "\n".join(errs))
        return folded
    local_events = Path(root) / "tracker" / "events.csv"
    if Path(root).resolve() != tracker.ROOT.resolve() and local_events.is_file():
        return tracker.load_roles(local_events)
    return tracker.load_roles()


def build_report_payload(root: Path, client: Optional[RecordsClient] = None) -> tuple[dict, str]:
    """Return (JSON-safe report data, rendered HTML) built from the roles at root/client."""
    root = Path(root)
    roles = _roles_for(root, client)
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        (tmp / "job_search_tracker.csv").write_text(tracker.legacy_csv(roles), encoding="utf-8", newline="")
        apps_dir = tmp / "documents" / "applications"
        local_apps = root / "documents" / "applications"
        if local_apps.is_dir():
            for pack in sorted(local_apps.iterdir(), key=lambda p: p.name):
                outcome = pack / "outcome.md"
                if pack.is_dir() and outcome.is_file():
                    dest = apps_dir / pack.name
                    dest.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(outcome, dest / "outcome.md")
        if client is not None:
            for row in client.list_files(owner_kind="role"):
                if not isinstance(row, dict):
                    continue
                doc = row.get("doc") or ""
                r2_key = row.get("r2_key") or ""
                if doc != "outcome.md" and not r2_key.endswith("/outcome.md"):
                    continue
                owner_id = row.get("owner_id") or ""
                pack_name = Path(owner_id).name if owner_id else (r2_key.split("/")[1] if r2_key.count("/") > 1 else "")
                if not pack_name:
                    continue
                try:
                    status, _, body = client.get_file(r2_key)
                except Exception:  # noqa: BLE001 - a missing remote pack must not sink the report
                    continue
                if status != 200:
                    continue
                dest = apps_dir / pack_name
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "outcome.md").write_bytes(body or b"")
        data = report_data.load(str(tmp))
        page = html_report.render(data)
        return _json_safe(data), page


def generate_and_publish_report(
    root: Path,
    client: Optional[RecordsClient] = None,
    *,
    out_dir: Optional[Path] = None,
) -> dict:
    """Build the report, optionally write it under out_dir, and upload it when a client is given."""
    data, page = build_report_payload(root, client)
    uploaded = []
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(
            json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (out / "report.html").write_text(page, encoding="utf-8", newline="\n")
    if client is not None:
        json_bytes = (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        client.put_file(
            "global/report.json", json_bytes, "application/json",
            owner_kind="global", owner_id="global", doc="report.json", kind="json",
        )
        uploaded.append("global/report.json")
        client.put_file(
            "global/report.html", page.encode("utf-8"), "text/html",
            owner_kind="global", owner_id="global", doc="report.html", kind="html",
        )
        uploaded.append("global/report.html")
    return {
        "ok": True,
        "rows": len(data.get("rows", [])),
        "sent": len(data.get("sent", [])),
        "counts": data.get("counts", {}),
        "funnel": data.get("funnel", []),
        "timeline_unit": data.get("timeline", [None])[0] if data.get("timeline") else None,
        "out_dir": str(out_dir) if out_dir is not None else None,
        "uploaded": uploaded,
        "data": data,
        "html": page,
    }
