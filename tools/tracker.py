#!/usr/bin/env python3
"""Job search tracker: an append-only events log is the source of truth.

`tracker/events.csv` (override with TRACKER_EVENTS or --events) holds one dated row per action. Roles, their
status and history are *derived* by folding the log, and `job_search_tracker.csv` (the file the upstream
commands read) is regenerated from it after every write. Fictional samples live in `tracker/examples/`.
Nothing edits the log by hand: `add`, `event` and `set` validate the whole log before appending, and
`validate` re-checks it (the unit tests run it). Git history is the backstop; rows are never rewritten.

Columns: date,id,type,company,role,field,value,note,artifact,commit
  found              company+role required (first row for an id)
  set                field+value: one of the editable role fields (latest wins)
  skipped            value = skip reason
  interview          value = stage (optional)
  validated          employer-page check (also stamps validated_on)
  artifact           repo path of the evidence (PDF, posting snapshot, record); commit = commit that holds it

Lifecycle (status):
  found -> considering -> drafted -> applied -> interview -> offer -> hired
  any non-final status -> skipped (needs a reason)
  applied/interview/offer -> rejected | no_response | withdrawn;  offer -> hired | offer_declined
Rule: a role may only leave `found` after it was checked against the employer's own career page
(`validated` event + url; a referral needs only the validated event).

Usage:
  python3 tools/tracker.py validate
  python3 tools/tracker.py add --company X --role Y [--url U --fit 70 ...] [--date D]
  python3 tools/tracker.py event <id> <type> [--date D] [--value V] [--note N] [--artifact PATH] [--commit SHA]
  python3 tools/tracker.py set <id> field=value ...
  python3 tools/tracker.py list [--status S ...] [--open]
  python3 tools/tracker.py export-json | export-csv | export-md     # derived views on stdout
  python3 tools/tracker.py sync-csv                                  # rewrite job_search_tracker.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from datetime import date
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from job_key import make_key  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
_SCHEMA = json.loads((ROOT / "tracker" / "schema.json").read_text(encoding="utf-8"))
SCHEMA_VERSION = _SCHEMA["schema_version"]
STATUSES = tuple(_SCHEMA["statuses"])
FINAL = set(_SCHEMA["final"])
TRANSITIONS = {k: set(v) for k, v in _SCHEMA["transitions"].items()}
STAGES = tuple(_SCHEMA["stages"])
SKIP_REASONS = tuple(_SCHEMA["skip_reasons"])
EVENT_TYPES = tuple(_SCHEMA["event_types"])
EVENT_STATUS = dict(_SCHEMA["event_status"])
EVENT_COLUMNS = list(_SCHEMA["event_columns"])
CATEGORIES = tuple(_SCHEMA["categories"])
SENIORITY = tuple(_SCHEMA["seniority"])
CHANNELS = tuple(_SCHEMA["channels"])
CURRENCIES = tuple(_SCHEMA["currencies"])
PRIORITIES = tuple(_SCHEMA["priorities"])
LOCATION_MODES = tuple(_SCHEMA["location_modes"])
WORK_AUTH = tuple(_SCHEMA["work_auth"])
NEEDS_VALIDATION = set(STATUSES) - {"found", "skipped"}
EDITABLE = set(_SCHEMA["editable"])
INT_FIELDS = set(_SCHEMA["int_fields"])
ENUM_FIELDS = {"priority": PRIORITIES, "location_mode": LOCATION_MODES, "work_auth": WORK_AUTH,
               "skip_reason": SKIP_REASONS, "category": CATEGORIES, "seniority": SENIORITY,
               "channel": CHANNELS, "comp_currency": CURRENCIES}
DATE_FIELDS = ("validated_on", "deadline", "posted_on", "closed_on")

DEFAULT_EVENTS = Path(os.environ.get("TRACKER_EVENTS") or ROOT / "tracker" / "events.csv")
DEFAULT_CSV = Path(os.environ.get("TRACKER_CSV") or ROOT / "job_search_tracker.csv")

# Upstream's job_search_tracker.csv header (see .claude/commands/outcome.md).
LEGACY_COLS = ["date", "company", "sector", "role", "role_type", "channel", "status",
               "contact_person", "fit_rating", "notes", "cv_file", "cover_letter_file",
               "source", "deadline"]
LEGACY_CHANNEL = {"linkedin": "portal", "employer_site": "online", "referral": "referral"}

# Statuses that never became an application, so they get no legacy tracker row.
UNSENT = {"found", "considering", "skipped"}
# Communication events whose notes belong in the legacy tracker row's notes.
CONTACT_EVENTS = {"outreach_sent", "response_received", "follow_up_sent", "screen_scheduled"}


class TrackerValidationError(SystemExit):
    """The events log (existing rows plus the new ones) does not validate."""


def today() -> str:
    return date.today().isoformat()


def is_date(value) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- log I/O

def _default_api_mode(path: Path = DEFAULT_EVENTS) -> bool:
    """True when the caller targets the default events path and RECORDS_URL is set.

    Tests pass explicit temp paths, so they keep exercising the file backend
    even in a shell where RECORDS_URL happens to be exported.
    """
    try:
        from records.config import is_api_enabled
    except Exception:  # noqa: BLE001 - the records package is optional here
        return False
    if not is_api_enabled():
        return False
    try:
        return Path(path).resolve() == Path(DEFAULT_EVENTS).resolve()
    except OSError:
        return Path(path) == Path(DEFAULT_EVENTS)


def _api_client():
    from records.client import RecordsClient
    from records.config import ConfigError, load_config

    try:
        config = load_config()
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc
    if config is None:
        raise SystemExit("error: RECORDS_URL is not set")
    return RecordsClient(config)


def _api_row_to_event(row: dict) -> dict:
    out = {c: ("" if row.get(c) is None else str(row.get(c))) for c in EVENT_COLUMNS}
    seq = row.get("seq")
    if isinstance(seq, int) and not isinstance(seq, bool):
        out["seq"] = seq
        out["_line"] = seq
    return out


def sort_events_chronological(rows: list) -> list:
    """Rows ordered by (date, seq); file rows without a seq keep their order.

    API reads come back ordered by (date, seq) already. Sorting before
    validating folds a late backfill (an early date with a high seq) into its
    chronological slot instead of reporting it as out of order.
    """
    indexed = list(enumerate(rows))

    def key(item):
        index, row = item
        seq = row.get("seq") if isinstance(row, dict) else None
        effective = seq if isinstance(seq, int) and not isinstance(seq, bool) else index
        return (str(row.get("date", "")), effective)

    return [row for _, row in sorted(indexed, key=key)]


def read_events(path: Path = DEFAULT_EVENTS) -> list:
    if _default_api_mode(path):
        from records.client import RecordsError

        try:
            _, api_rows = _api_client().iter_all_events()
        except RecordsError as exc:
            raise SystemExit(f"error: {exc}") from exc
        return [_api_row_to_event(row) for row in api_rows if isinstance(row, dict)]
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh)
        if rd.fieldnames != EVENT_COLUMNS:
            raise SystemExit(f"error: {path}: header must be {','.join(EVENT_COLUMNS)}")
        rows = []
        for n, row in enumerate(rd, start=2):
            if None in row or None in row.values():
                raise SystemExit(f"error: {path}:{n}: wrong number of fields")
            row["_line"] = n
            rows.append(row)
        return rows


def write_text_atomic(path: Path, text: str) -> None:
    """Write text via a `.part` sibling replaced atomically, so a crash mid-write never truncates the log."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, path)


def write_events(rows: list, path: Path = DEFAULT_EVENTS) -> None:
    path = Path(path)
    buf = StringIO()
    w = csv.DictWriter(buf, fieldnames=EVENT_COLUMNS, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    write_text_atomic(path, buf.getvalue())


# ---------------------------------------------------------------- folding

def fold(rows: list) -> tuple:
    """Fold the event log into role dicts. Returns (roles, errors); roles are sorted by id.

    Two passes: pass 1 validates every `retract` row (its note is the reason, its
    value -- or note -- names the target seq) and collects the seqs it removes;
    pass 2 folds the surviving rows in the given order, skipping retracted rows
    and the retract rows themselves, so a retracted event never takes effect.
    """
    rows = list(rows)
    roles: dict = {}
    errs: list = []
    # Effective seq: the API seq when present, else the 1-based log position.
    effective_seqs = []
    for index, row in enumerate(rows, start=1):
        seq = row.get("seq") if isinstance(row, dict) else None
        effective_seqs.append(seq if isinstance(seq, int) and not isinstance(seq, bool) else index)
    by_seq = {}
    for seq, row in zip(effective_seqs, rows):
        by_seq.setdefault(seq, row)
    retracted: set = set()
    for seq, row in zip(effective_seqs, rows):
        if not isinstance(row, dict) or str(row.get("type", "")).strip() != "retract":
            continue
        where = f"line {row.get('_line', row.get('seq', '?'))}"
        rid = str(row.get("id", "")).strip()
        note = str(row.get("note", "")).strip()
        if not note:
            errs.append(f"{where}: {rid}: retract requires a note (the reason for the retraction)")
        raw_target = str(row.get("value", "")).strip() or note
        if not re.fullmatch(r"\d+", raw_target) or int(raw_target) <= 0:
            errs.append(f"{where}: {rid}: retract value must be the positive integer seq to retract")
            continue
        target = int(raw_target)
        target_row = by_seq.get(target)
        if target_row is None:
            errs.append(f"{where}: {rid}: retract target seq {target} does not exist")
            continue
        if target >= seq:
            errs.append(f"{where}: {rid}: retract target seq {target} must name an earlier event")
            continue
        if str(target_row.get("type", "")).strip() == "retract":
            errs.append(f"{where}: {rid}: cannot retract a retract event (seq {target})")
            continue
        if str(target_row.get("id", "")).strip() != rid:
            errs.append(f"{where}: {rid}: retract target seq {target} belongs to a different role")
            continue
        if target in retracted:
            errs.append(f"{where}: {rid}: seq {target} is already retracted")
            continue
        retracted.add(target)
    for row, effective_seq in zip(rows, effective_seqs):
        if effective_seq in retracted:
            continue
        where = f"line {row.get('_line', row.get('seq', '?'))}"
        rid, typ, on = row["id"].strip(), row["type"].strip(), row["date"].strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", rid):
            errs.append(f"{where}: id {rid!r} must be lowercase letters, digits, _ or - (max 128)")
            continue
        if typ not in EVENT_TYPES:
            errs.append(f"{where}: {rid}: unknown event type {typ!r}")
            continue
        if not is_date(on):
            errs.append(f"{where}: {rid}: date must be YYYY-MM-DD")
            continue
        if typ == "retract":
            continue  # pass 1 already applied (or rejected) its effect
        r = roles.get(rid)
        if typ == "found":
            if r is not None:
                errs.append(f"{where}: {rid}: duplicate found")
                continue
            if not (row["company"].strip() and row["role"].strip()):
                errs.append(f"{where}: {rid}: found requires company and role")
                continue
            r = roles[rid] = {"id": rid, "company": row["company"].strip(), "role": row["role"].strip(),
                              "status": "found", "found_on": on, "history": [{"date": on, "status": "found"}],
                              "actions": [], "events": []}
        elif r is None:
            errs.append(f"{where}: {rid}: {typ} before found")
            continue
        if r["events"] and on < r["events"][-1]["date"]:
            errs.append(f"{where}: {rid}: date {on} is earlier than the previous event for this role")
        ev = {k: row[k].strip() for k in ("type", "value", "note", "artifact", "commit")}
        ev["date"] = on
        r["events"].append(ev)
        if typ == "set":
            f, v = row["field"].strip(), row["value"].strip()
            if f not in EDITABLE:
                errs.append(f"{where}: {rid}: {f!r} is not an editable field")
            elif v == "":
                r.pop(f, None)
            else:
                r[f] = int(v) if f in INT_FIELDS and re.fullmatch(r"-?\d+", v) else (v == "true" if f == "referral" else v)
            continue
        if typ == "validated":
            r["validated_on"] = on
        if typ == "role_closed":
            r["closed_on"] = on
        if typ not in ("found", "set"):
            r["actions"].append({"date": on, "type": typ, **({"note": ev["note"]} if ev["note"] else {})})
        status = EVENT_STATUS.get(typ)
        if status and typ != "found":
            cur = r["status"]
            allowed = TRANSITIONS.get(cur, set()) | ({"skipped"} if cur not in FINAL else set())
            if status not in allowed:
                errs.append(f"{where}: {rid}: {typ} not allowed while {cur}")
                continue
            entry = {"date": on, "status": status}
            if ev["note"]:
                entry["note"] = ev["note"]
            r["status"] = status
            r.pop("stage", None)
            if status == "interview" and ev["value"]:
                r["stage"] = ev["value"]
                entry["stage"] = ev["value"]
            if status == "skipped":
                r["skip_reason"] = ev["value"]
            r["history"].append(entry)
    return [roles[k] for k in sorted(roles)], errs


def validate_role(r: dict) -> list:
    rid = r["id"]
    errs = []
    st = r["status"]
    if not r.get("company") or not r.get("role"):
        errs.append(f"{rid}: company and role are required")
    for k, allowed in ENUM_FIELDS.items():
        if r.get(k) is not None and r[k] not in allowed:
            errs.append(f"{rid}: {k} {r[k]!r} not in {allowed}")
    fit = r.get("fit")
    if fit is not None and not (isinstance(fit, int) and 0 <= fit <= 100):
        errs.append(f"{rid}: fit must be an integer 0-100")
    for k in INT_FIELDS - {"fit"}:
        if r.get(k) is not None and not isinstance(r[k], int):
            errs.append(f"{rid}: {k} must be an integer (annual base)")
    if isinstance(r.get("comp_min"), int) and isinstance(r.get("comp_max"), int) and r["comp_min"] > r["comp_max"]:
        errs.append(f"{rid}: comp_min exceeds comp_max")
    if (r.get("comp_min") or r.get("comp_max")) and not r.get("comp_currency"):
        errs.append(f"{rid}: comp_currency required with numeric comp")
    for k in DATE_FIELDS:
        if r.get(k) is not None and not is_date(r[k]):
            errs.append(f"{rid}: {k} must be YYYY-MM-DD")
    if r.get("stage") is not None and r["stage"] not in STAGES:
        errs.append(f"{rid}: stage {r['stage']!r} not in {STAGES}")
    if st == "skipped" and r.get("skip_reason") not in SKIP_REASONS:
        errs.append(f"{rid}: skipped requires a skip reason from {SKIP_REASONS}")
    if st in NEEDS_VALIDATION and not (r.get("validated_on") and (r.get("url") or r.get("referral") is True)):
        errs.append(f"{rid}: {st} requires a validated event and url (employer-page check; referral roles need only validated)")
    return errs


def validate(rows: list) -> list:
    roles, errs = fold(rows)
    for r in roles:
        errs += validate_role(r)
    return errs


def load_roles(path: Path = DEFAULT_EVENTS) -> list:
    if _default_api_mode(path):
        from records.client import RecordsError

        try:
            api_roles = _api_client().list_roles()
        except RecordsError as exc:
            if exc.status != 404:
                raise SystemExit(f"error: {exc}") from exc
            api_roles = []
        if api_roles:
            # The stored projections are the folded role dicts plus head_seq.
            return [{k: v for k, v in role.items() if k != "head_seq"} for role in api_roles if isinstance(role, dict)]
        # Empty projections with events present (or a pre-projection server):
        # folding the validated log yields the same dicts.
    roles, errs = fold(read_events(path))
    if errs:
        raise SystemExit("error: invalid events log\n" + "\n".join(errs))
    return roles


# ---------------------------------------------------------------- derived views

def is_open(r: dict) -> bool:
    return r["status"] not in FINAL


def one_line(value) -> str:
    """Collapse whitespace (including line breaks) to single spaces, for one-line CSV/Markdown fields."""
    return " ".join(str(value or "").split())


def legacy_date(r: dict) -> str:
    """The legacy row date: when the role first reached drafted/applied, else when it was found."""
    return next((h["date"] for h in r.get("history", []) if h.get("status") in ("drafted", "applied")), r.get("found_on", ""))


def legacy_notes(r: dict) -> str:
    """CSV-safe notes for the legacy row: the role's notes, then dated contact-event notes.

    Commas, double quotes and line breaks are removed (the rule the hand-written
    tracker writers follow), so the note can never split or end the row.
    """
    parts = []
    base = one_line(str(r.get("notes", "")).replace(",", "").replace('"', ""))
    if base:
        parts.append(base)
    for ev in r.get("events", []):
        if ev.get("type") in CONTACT_EVENTS and ev.get("note"):
            parts.append(one_line(f"{ev.get('date', '')} {ev['type']}: {str(ev['note']).replace(',', '').replace(chr(34), '')}"))
    return "; ".join(parts)


def legacy_rows(roles: list) -> list:
    """Rows for upstream's job_search_tracker.csv (roles that reached drafted or later)."""
    out = []
    for r in roles:
        if r["status"] in UNSENT:
            continue
        out.append({"date": legacy_date(r), "company": r["company"], "sector": r.get("sector", ""), "role": r["role"],
                    "role_type": r.get("role_type", ""), "channel": LEGACY_CHANNEL.get(r.get("channel"), "other"),
                    "status": r["status"], "contact_person": r.get("contact", ""),
                    "fit_rating": r.get("fit", ""), "notes": legacy_notes(r),
                    "cv_file": r.get("cv_file", ""), "cover_letter_file": r.get("cover_letter_file", ""),
                    "source": r.get("url", ""), "deadline": r.get("deadline", "")})
    return out


def legacy_csv(roles: list) -> str:
    buf = StringIO()
    w = csv.DictWriter(buf, fieldnames=LEGACY_COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(legacy_rows(roles))
    return buf.getvalue()


def sync_csv(roles: list, path: Path = DEFAULT_CSV) -> None:
    write_text_atomic(path, legacy_csv(roles))


def export_md(roles: list) -> str:
    order = ["interview", "offer", "applied", "drafted", "considering", "found"]
    out = ["# Role tracker status", "", "Generated by `python3 tools/tracker.py export-md`. Do not edit by hand.", "",
           f"{len(roles)} roles, {sum(is_open(r) for r in roles)} open.", "", "| Status | Count |", "|---|---|"]
    for st in order + ["skipped"]:
        out.append(f"| {st} | {sum(r['status'] == st for r in roles)} |")
    op = sorted((r for r in roles if is_open(r) and r["status"] in order),
                key=lambda r: (order.index(r["status"]), -(r.get("fit") or 0)))
    out += ["", "## Active roles", "", "| Role | Status | Fit | Notes |", "|---|---|---|---|"]
    for r in op:
        link = f"[{r['role']}]({r['url']})" if r.get("url") else r["role"]
        out.append(f"| {r['company']}: {link} | {r['status']} | {r.get('fit') or '-'} | {r.get('notes', '')} |")
    out += ["", "## Skipped", "", "| Role | Reason |", "|---|---|"]
    out += [f"| {r['company']}: {r['role']} | {r.get('skip_reason')} |" for r in roles if r["status"] == "skipped"]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- appending

def _normalize_item(item: dict) -> dict:
    row = {}
    for column in EVENT_COLUMNS:
        value = item.get(column, "")
        row[column] = "" if value is None else str(value)
    if not row["id"] and item.get("rid") is not None:
        row["id"] = str(item["rid"])
    seq = item.get("seq")
    if isinstance(seq, int) and not isinstance(seq, bool):
        row["seq"] = seq
    return row


def append_events(path: Path, items: list, *, trigger_report: bool = True) -> list:
    """Validate then append items; returns the folded roles.

    In default API mode (RECORDS_URL set and `path` is the default events
    path) the write goes through records.events_store, which re-reads the log,
    re-validates, posts with the head_seq guard, and retries on 409. Raises
    TrackerValidationError (a SystemExit) on any validation error.
    """
    items = list(items)
    if _default_api_mode(path):
        from records.events_store import append_events_api

        result = append_events_api(items, _api_client(), trigger_report=trigger_report)
        if isinstance(result, dict) and isinstance(result.get("roles"), list):
            return result["roles"]
        roles, errs = fold(read_events(path))
        if errs:
            raise TrackerValidationError("error: invalid events log\n" + "\n".join(errs))
        return roles
    rows = read_events(path)
    new_rows = []
    for item in items:
        row = _normalize_item(item)
        row["_line"] = len(rows) + len(new_rows) + 2
        new_rows.append(row)
    merged = rows + new_rows
    errs = validate(merged)
    if errs:
        raise TrackerValidationError("error: " + "\n".join(errs))
    write_events(merged, path)
    return fold(merged)[0]


def append_event(path: Path, rid: str, typ: str, on: str, *, company="", role="", field="", value="",
                 note="", artifact="", commit="") -> list:
    """Validate then append one row; returns the folded roles. Raises SystemExit on any error."""
    return append_events(path, [{"date": on, "id": rid, "type": typ, "company": company, "role": role,
                                  "field": field, "value": value, "note": note, "artifact": artifact,
                                  "commit": commit}])


def find_id(roles: list, rid: str) -> str:
    hits = [r["id"] for r in roles if r["id"] == rid] or [r["id"] for r in roles if r["id"].startswith(rid)]
    if len(hits) != 1:
        raise SystemExit(f"error: {len(hits)} roles match {rid!r}")
    return hits[0]


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    p.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    a = sub.add_parser("add")
    a.add_argument("--company", required=True)
    a.add_argument("--role", required=True)
    a.add_argument("--date")
    for f in ("url", "source", "region", "comp", "notes", "flags"):
        a.add_argument(f"--{f}")
    a.add_argument("--fit", type=int)
    a.add_argument("--priority", choices=PRIORITIES)
    a.add_argument("--location-mode", choices=LOCATION_MODES)
    a.add_argument("--work-auth", choices=WORK_AUTH)
    e = sub.add_parser("event")
    e.add_argument("id")
    e.add_argument("type", choices=[t for t in EVENT_TYPES if t not in ("found", "set")])
    e.add_argument("--date")
    e.add_argument("--value", default="")
    e.add_argument("--note", default="")
    e.add_argument("--artifact", default="")
    e.add_argument("--commit", default="")
    s = sub.add_parser("set")
    s.add_argument("id")
    s.add_argument("pairs", nargs="+")
    s.add_argument("--date")
    ls = sub.add_parser("list")
    ls.add_argument("--status", nargs="*")
    ls.add_argument("--open", action="store_true")
    for name in ("export-json", "export-csv", "export-md", "sync-csv"):
        sub.add_parser(name)
    args = p.parse_args(argv)

    rows = read_events(args.events)
    roles, errs = fold(rows)
    if args.cmd == "validate":
        errs = validate(rows)
        print("\n".join(errs) if errs else f"ok: {len(roles)} roles, {len(rows)} events")
        return 1 if errs else 0
    if errs and args.cmd not in ("add", "event", "set"):
        print("\n".join(errs), file=sys.stderr)
        return 1
    if args.cmd == "list":
        for r in roles:
            if (args.open and not is_open(r)) or (args.status and r["status"] not in args.status):
                continue
            print(f"{r['status']:<12} {str(r.get('fit') or '-'):>3}  {r['company']} | {r['role']}  [{r['id']}]")
        return 0
    if args.cmd == "export-json":
        json.dump({"schema_version": SCHEMA_VERSION, "roles": roles}, sys.stdout, indent=2, ensure_ascii=False, sort_keys=True)
        print()
        return 0
    if args.cmd == "export-csv":
        sys.stdout.write(legacy_csv(roles))
        return 0
    if args.cmd == "export-md":
        sys.stdout.write(export_md(roles))
        return 0
    if args.cmd == "sync-csv":
        sync_csv(roles, args.csv)
        print(f"ok: {args.csv}")
        return 0

    on = getattr(args, "date", None) or today()
    if args.cmd == "add":
        rid = make_key(args.company, args.role)
        if any(r["id"] == rid for r in roles):
            raise SystemExit(f"error: {rid} already tracked")
        roles = append_event(args.events, rid, "found", on, company=args.company, role=args.role)
        fields = {"url": args.url, "source": args.source, "region": args.region, "comp": args.comp,
                  "notes": args.notes, "flags": args.flags, "fit": args.fit, "priority": args.priority,
                  "location_mode": args.location_mode, "work_auth": args.work_auth}
        for k, v in fields.items():
            if v is not None:
                roles = append_event(args.events, rid, "set", on, field=k, value=str(v))
    elif args.cmd == "event":
        rid = find_id(roles, args.id)
        roles = append_event(args.events, rid, args.type, on, value=args.value, note=args.note,
                             artifact=args.artifact, commit=args.commit)
    else:
        rid = find_id(roles, args.id)
        for pair in args.pairs:
            k, _, v = pair.partition("=")
            roles = append_event(args.events, rid, "set", on, field=k, value=v)
    sync_csv(roles, args.csv)
    print(f"ok: {rid} -> {next(r['status'] for r in roles if r['id'] == rid)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
