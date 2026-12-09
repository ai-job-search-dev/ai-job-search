"""Phase 4 records: retract folding, events API client/store, import, report generation, seed-demo.

A ThreadingHTTPServer mock speaks the /api/events, /api/roles, /api/jobs and
/api/files subsets the Phase 4 code uses, with the same head_seq optimistic
guard the Worker enforces.
"""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import report_data  # noqa: E402
import tracker as t  # noqa: E402
import tracker_submit as ts  # noqa: E402
from records import cli as records_cli  # noqa: E402
from records.client import RecordsClient, RecordsError  # noqa: E402
from records.config import load_config  # noqa: E402
from records.events_store import append_events_api, import_events_csv, retract_event, seed_demo_data  # noqa: E402
from records.report_gen import build_report_payload, generate_and_publish_report  # noqa: E402

SAMPLE = ROOT / "tracker" / "examples" / "events.csv"
RID = t.make_key("Acme", "Security Architect")


def ev(date, rid, typ, **kw):
    row = {c: "" for c in t.EVENT_COLUMNS}
    row.update(date=date, id=rid, type=typ, _line=0, **kw)
    return row


def found_rows(rid=RID, date="2026-11-01", url="https://example.com/jobs/acme"):
    return [
        ev(date, rid, "found", company="Acme", role="Security Architect"),
        ev(date, rid, "set", field="url", value=url),
        ev(date, rid, "validated"),
    ]


def clean_env(extra=None):
    env = dict(os.environ)
    for name in ("RECORDS_URL", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "RECORDS_SINGLE_HEADER"):
        env.pop(name, None)
    env.update(extra or {})
    return env


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _reply(self, status, body=b"", headers=None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status, payload):
        self._reply(status, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json"})

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _json_body(self):
        return json.loads(self._body().decode("utf-8"))

    def _dispatch(self):
        mock = self.server.mock
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        method = self.command
        try:
            if path == "/api/health":
                return self._json(200, {"ok": True, "schema_version": 1})
            if path == "/api/events" and method == "GET":
                return self._get_events(mock, qs)
            if path == "/api/events" and method == "POST":
                return self._post_events(mock)
            if path == "/api/roles" and method == "GET":
                with mock.lock:
                    roles = [dict(r["role"], head_seq=r["head_seq"]) for r in sorted(mock.roles.values(), key=lambda r: r["role"]["id"])]
                if "status" in qs:
                    roles = [r for r in roles if r.get("status") == qs["status"][0]]
                if "job_key" in qs:
                    roles = [r for r in roles if r.get("job_key", "") == qs["job_key"][0]]
                return self._json(200, {"roles": roles})
            if path == "/api/roles/rebuild" and method == "PUT":
                return self._rebuild(mock)
            if path.startswith("/api/roles/") and method == "GET":
                rid = unquote(path[len("/api/roles/"):])
                with mock.lock:
                    entry = mock.roles.get(rid)
                if entry is None:
                    return self._json(404, {"error": "not_found", "message": f"No role for {rid}."})
                return self._json(200, dict(entry["role"], head_seq=entry["head_seq"]))
            if path == "/api/jobs" and method == "GET":
                return self._get_jobs(mock, qs)
            if path == "/api/jobs/batch" and method == "POST":
                return self._batch_jobs(mock)
            if path == "/api/files" and method == "GET":
                with mock.lock:
                    rows = [dict(r["row"]) for r in mock.files.values()]
                if "owner_kind" in qs:
                    rows = [r for r in rows if r.get("owner_kind") == qs["owner_kind"][0]]
                if "owner_id" in qs:
                    rows = [r for r in rows if r.get("owner_id") == qs["owner_id"][0]]
                return self._json(200, {"files": sorted(rows, key=lambda r: r["r2_key"])})
            if path.startswith("/api/files/"):
                return self._files(mock, path)
            return self._json(404, {"error": "not_found", "message": f"no route for {path}"})
        except BrokenPipeError:
            return

    do_GET = _dispatch
    do_POST = _dispatch
    do_PUT = _dispatch
    do_DELETE = _dispatch

    def _get_events(self, mock, qs):
        with mock.lock:
            rows = [dict(r) for r in mock.events]
        head = max((r["seq"] for r in rows), default=0)
        if "id" in qs:
            rows = [r for r in rows if r["id"] == qs["id"][0]]
        if "since_seq" in qs:
            since = int(qs["since_seq"][0])
            rows = [r for r in rows if r["seq"] > since]
        rows.sort(key=lambda r: (r["date"], r["seq"]))
        limit = int(qs.get("limit", ["500"])[0])
        page = rows[:limit]
        return self._json(200, {"head_seq": head, "events": page, "has_more": len(rows) > limit})

    def _post_events(self, mock):
        body = self._json_body()
        with mock.lock:
            mock.post_attempts += 1
            head = max((r["seq"] for r in mock.events), default=0)
            if mock.always_conflict or mock.fail_next_posts > 0:
                if mock.fail_next_posts > 0:
                    mock.fail_next_posts -= 1
                return self._json(409, {"error": "conflict", "message": "Events log changed concurrently.", "head_seq": head})
            if body.get("expect_head_seq") != head:
                return self._json(409, {"error": "conflict", "message": "Events log changed concurrently.", "head_seq": head})
            seqs = []
            for row in body.get("rows", []):
                seq = head + len(seqs) + 1
                stored = dict(row)
                stored.update(seq=seq, writer="mock-writer", created_at="2026-11-01T00:00:00.000Z")
                mock.events.append(stored)
                seqs.append(seq)
            new_head = head + len(seqs)
            for role in body.get("roles") or []:
                mock.roles[role["id"]] = {"role": dict(role), "head_seq": new_head}
            return self._json(200, {"ok": True, "head_seq": new_head, "inserted": len(seqs), "seqs": seqs})

    def _rebuild(self, mock):
        body = self._json_body()
        with mock.lock:
            head = max((r["seq"] for r in mock.events), default=0)
            if "expect_head_seq" in body and body["expect_head_seq"] != head:
                return self._json(409, {"error": "conflict", "message": "Events log changed concurrently.", "head_seq": head})
            mock.roles = {}
            for role in body.get("roles", []):
                explicit = role.get("head_seq")
                mock.roles[role["id"]] = {
                    "role": dict(role),
                    "head_seq": explicit if isinstance(explicit, int) and explicit > 0 else head,
                }
            return self._json(200, {"ok": True, "count": len(body.get("roles", [])), "head_seq": head})

    def _job_row(self, job):
        entry = job["entry"]
        return {
            "key": job["key"],
            "entry": dict(entry),
            "status": entry.get("status", "") if isinstance(entry.get("status"), str) else "",
            "rank_score": entry.get("rank_score") if isinstance(entry.get("rank_score"), (int, float)) else None,
            "remote_status": entry.get("remote_status", "") if isinstance(entry.get("remote_status"), str) else "",
            "company": entry.get("company", "") if isinstance(entry.get("company"), str) else "",
            "title": entry.get("title", "") if isinstance(entry.get("title"), str) else "",
            "first_seen": entry.get("first_seen", "") if isinstance(entry.get("first_seen"), str) else "",
            "updated_at": job["updated_at"],
            "deleted_at": job["deleted_at"],
        }

    def _get_jobs(self, mock, qs):
        with mock.lock:
            jobs = sorted(mock.jobs.values(), key=lambda j: j["key"])
        rows = [self._job_row(j) for j in jobs]
        if qs.get("include_deleted", [""])[0] not in ("1", "true"):
            rows = [r for r in rows if r["deleted_at"] is None]
        if "status" in qs:
            rows = [r for r in rows if r["status"] == qs["status"][0]]
        if "min_score" in qs:
            rows = [r for r in rows if isinstance(r["rank_score"], (int, float)) and r["rank_score"] >= float(qs["min_score"][0])]
        if "remote_status" in qs:
            rows = [r for r in rows if r["remote_status"] == qs["remote_status"][0]]
        if "changed_since" in qs:
            rows = [r for r in rows if r["updated_at"] and r["updated_at"] > qs["changed_since"][0]]
        if "after" in qs:
            rows = [r for r in rows if r["key"] > qs["after"][0]]
        limit = int(qs.get("limit", ["100"])[0])
        page = rows[:limit]
        nxt = page[-1]["key"] if len(rows) > limit and page else None
        return self._json(200, {"jobs": page, "next": nxt})

    def _batch_jobs(self, mock):
        body = self._json_body()
        stamp = []

        def next_stamp():
            with mock.lock:
                mock.tick += 1
                moment = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=mock.tick)
                return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

        with mock.lock:
            conflicts = []
            for op in body.get("ops", []):
                if "expect_updated_at" in op:
                    current = mock.jobs.get(op["key"])
                    actual = current["updated_at"] if current and current["deleted_at"] is None else None
                    if actual != op["expect_updated_at"]:
                        conflicts.append({
                            "key": op["key"],
                            "expected_updated_at": op["expect_updated_at"],
                            "actual_updated_at": actual,
                            "deleted_at": current["deleted_at"] if current else None,
                            "entry": dict(current["entry"]) if current else None,
                        })
            if conflicts:
                return self._json(409, {"error": "conflict", "message": "One or more jobs changed concurrently.", "conflicts": conflicts})
            results = []
            for op in body.get("ops", []):
                now = next_stamp()
                stamp.append(now)
                if op["op"] == "delete":
                    job = mock.jobs.get(op["key"])
                    if job and job["deleted_at"] is None:
                        job["deleted_at"] = now
                        job["updated_at"] = now
                else:
                    mock.jobs[op["key"]] = {"key": op["key"], "entry": dict(op.get("entry", {})), "updated_at": now, "deleted_at": None}
                results.append({"key": op["key"], "op": op["op"], "updated_at": now})
            return self._json(200, {"ok": True, "updated_at": stamp[-1] if stamp else None, "applied": len(results), "results": results})

    def _files(self, mock, path):
        key = unquote(path[len("/api/files/"):])
        if self.command == "PUT":
            body = self._body()
            row = {
                "r2_key": key,
                "owner_kind": self.headers.get("x-owner-kind") or "",
                "owner_id": self.headers.get("x-owner-id") or "",
                "doc": self.headers.get("x-doc") or "",
                "kind": self.headers.get("x-kind") or "",
                "git_path": self.headers.get("x-git-path") or "",
                "sha256": self.headers.get("x-content-sha256") or hashlib.sha256(body).hexdigest(),
                "source_sha256": self.headers.get("x-source-sha256") or "",
                "size": len(body),
                "content_type": (self.headers.get("Content-Type") or "").split(";")[0].strip(),
                "updated_at": "2026-11-01T00:00:00.000Z",
            }
            with mock.lock:
                existing = mock.files.get(key)
                if existing and existing["row"]["sha256"] == row["sha256"] and existing["row"]["content_type"] == row["content_type"]:
                    return self._json(200, {"ok": True, "skipped": True, "r2_key": key, "sha256": row["sha256"], "updated_at": existing["row"]["updated_at"]})
                mock.files[key] = {"row": row, "body": body}
            return self._json(200, {"ok": True, "skipped": False, "r2_key": key, "sha256": row["sha256"], "size": len(body)})
        with mock.lock:
            entry = mock.files.get(key)
        if entry is None:
            if self.command == "DELETE":
                return self._json(200, {"ok": True, "deleted": False, "r2_key": key})
            return self._json(404, {"error": "not_found", "message": "No stored object."})
        if self.command == "DELETE":
            with mock.lock:
                mock.files.pop(key, None)
            return self._json(200, {"ok": True, "deleted": True, "r2_key": key})
        etag = f'"{entry["row"]["sha256"]}"'
        if self.headers.get("If-None-Match") == etag:
            return self._reply(304, b"", {"ETag": etag})
        return self._reply(200, entry["body"], {"Content-Type": entry["row"]["content_type"], "ETag": etag})


class MockRecords:
    def __init__(self):
        self.events = []
        self.roles = {}
        self.jobs = {}
        self.files = {}
        self.tick = 0
        self.lock = threading.RLock()
        self.post_attempts = 0
        self.fail_next_posts = 0
        self.always_conflict = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.mock = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def client(self):
        return RecordsClient(load_config({"RECORDS_URL": self.url}))

    def head_seq(self):
        return max((r["seq"] for r in self.events), default=0)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class RetractFoldingTests(unittest.TestCase):
    def applied_rows(self):
        return found_rows() + [
            ev("2026-11-02", RID, "drafted"),
            ev("2026-11-03", RID, "applied"),
        ]

    def test_retract_removes_the_target_event(self):
        rows = self.applied_rows() + [ev("2026-11-04", RID, "retract", value="5", note="recorded in error")]
        self.assertEqual(t.validate(rows), [])
        role = t.fold(rows)[0][0]
        self.assertEqual(role["status"], "drafted")
        self.assertNotIn("applied", [a["type"] for a in role["actions"]])
        self.assertNotIn("retract", [a["type"] for a in role["actions"]])

    def test_retract_requires_a_reason_note(self):
        rows = self.applied_rows() + [ev("2026-11-04", RID, "retract", value="5")]
        self.assertTrue(any("retract requires a note" in e for e in t.validate(rows)), t.validate(rows))

    def test_retract_target_must_be_a_positive_existing_earlier_seq(self):
        bad_text = self.applied_rows() + [ev("2026-11-04", RID, "retract", value="soon", note="wrong")]
        self.assertTrue(any("positive integer" in e for e in t.validate(bad_text)))
        missing = self.applied_rows() + [ev("2026-11-04", RID, "retract", value="99", note="wrong")]
        self.assertTrue(any("does not exist" in e for e in t.validate(missing)))
        itself = self.applied_rows() + [ev("2026-11-04", RID, "retract", value="6", note="wrong")]
        self.assertTrue(any("earlier event" in e for e in t.validate(itself)))

    def test_cannot_retract_a_retract_or_another_roles_event(self):
        chained = self.applied_rows() + [
            ev("2026-11-04", RID, "retract", value="5", note="wrong record"),
            ev("2026-11-05", RID, "retract", value="6", note="undo the undo"),
        ]
        self.assertTrue(any("cannot retract a retract" in e for e in t.validate(chained)), t.validate(chained))

        other = RID
        rows = found_rows(other) + found_rows("beta_analyst", date="2026-11-01", url="https://example.com/jobs/beta") + [
            ev("2026-11-04", other, "retract", value="4", note="not mine")
        ]
        # found_rows forces Acme titles; fix the beta found row to its own company/role
        rows[3].update(company="Beta", role="Analyst")
        self.assertTrue(any("different role" in e for e in t.validate(rows)), t.validate(rows))

    def test_retract_target_may_come_from_the_note(self):
        rows = self.applied_rows() + [ev("2026-11-04", RID, "retract", note="5")]
        role = t.fold(rows)[0][0]
        self.assertEqual(role["status"], "drafted")

    def test_file_mode_retract_appends_and_folds(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "events.csv"
            t.write_events(self.applied_rows(), log)
            role = retract_event(log, RID, 5, "recorded in error", on="2026-11-04")
            self.assertEqual(role["status"], "drafted")
            types = [r["type"] for r in t.read_events(log)]
            self.assertEqual(types[-1], "retract")
            with self.assertRaises(ValueError):
                retract_event(log, RID, 5, "  ", on="2026-11-04")
            with self.assertRaises(ValueError):
                retract_event(log, RID, 0, "wrong", on="2026-11-04")


class EventsApiTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockRecords()
        self.addCleanup(self.mock.close)
        self.client = self.mock.client()

    def seed_found(self, client=None):
        items = [
            {"date": "2026-11-01", "id": RID, "type": "found", "company": "Acme", "role": "Security Architect"},
            {"date": "2026-11-01", "id": RID, "type": "set", "field": "url", "value": "https://example.com/jobs/acme"},
            {"date": "2026-11-01", "id": RID, "type": "validated"},
        ]
        return append_events_api(items, client or self.client, trigger_report=False)

    def test_append_and_read_round_trip_through_client(self):
        result = self.seed_found()
        self.assertEqual(result["head_seq"], 3)
        self.assertEqual(result["seqs"], [1, 2, 3])
        head, rows = self.client.iter_all_events()
        self.assertEqual(head, 3)
        self.assertEqual([r["seq"] for r in rows], [1, 2, 3])
        roles = self.client.list_roles()
        self.assertEqual([r["id"] for r in roles], [RID])
        self.assertEqual(self.client.get_role(RID)["status"], "found")

    def test_concurrent_double_applied_fails_cleanly_without_a_second_row(self):
        self.seed_found()
        writer1 = self.mock.client()
        append_events_api(
            [
                {"date": "2026-11-02", "id": RID, "type": "decided_to_apply"},
                {"date": "2026-11-03", "id": RID, "type": "applied"},
            ],
            writer1,
            trigger_report=False,
        )
        head_before = self.mock.head_seq()
        writer2 = self.mock.client()
        with self.assertRaises(RecordsError) as raised:
            append_events_api([{"date": "2026-11-03", "id": RID, "type": "applied"}], writer2, trigger_report=False)
        self.assertEqual(raised.exception.status, 400)
        self.assertIn("not allowed while applied", str(raised.exception))
        self.assertEqual(self.mock.head_seq(), head_before)
        applied_rows = [r for r in self.mock.events if r["type"] == "applied"]
        self.assertEqual(len(applied_rows), 1)

    def test_a_single_409_is_retried_and_then_succeeds(self):
        self.seed_found()
        self.mock.fail_next_posts = 1
        result = append_events_api(
            [{"date": "2026-11-02", "id": RID, "type": "set", "field": "notes", "value": "called them"}],
            self.client,
            trigger_report=False,
        )
        self.assertEqual(result["attempts"], 2)
        notes = [r for r in self.mock.events if r["field"] == "notes"]
        self.assertEqual(len(notes), 1)

    def test_persistent_conflicts_exhaust_retries_after_three_posts(self):
        self.seed_found()
        self.mock.post_attempts = 0
        self.mock.always_conflict = True
        with self.assertRaises(RecordsError) as raised:
            append_events_api(
                [{"date": "2026-11-02", "id": RID, "type": "set", "field": "notes", "value": "x"}],
                self.client,
                trigger_report=False,
            )
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.mock.post_attempts, 3)
        self.assertEqual(self.mock.head_seq(), 3)

    def test_tracker_api_seam_only_for_the_default_path(self):
        with mock.patch.dict(os.environ, {"RECORDS_URL": self.mock.url}):
            self.assertTrue(t._default_api_mode())
            with tempfile.TemporaryDirectory() as d:
                self.assertFalse(t._default_api_mode(Path(d) / "events.csv"))
                self.assertEqual(t.read_events(Path(d) / "events.csv"), [])
            t.append_events(
                t.DEFAULT_EVENTS,
                [{"date": "2026-11-01", "id": RID, "type": "found", "company": "Acme", "role": "Security Architect"}],
            )
            rows = t.read_events()
            self.assertEqual(rows[0]["seq"], 1)
            self.assertEqual(rows[0]["type"], "found")
            roles = t.load_roles()
            self.assertEqual(roles[0]["id"], RID)
            self.assertNotIn("head_seq", roles[0])


class ImportEventsTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockRecords()
        self.addCleanup(self.mock.close)
        self.client = self.mock.client()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        beta = "beta_analyst"
        rows = [
            ev("2026-11-01", RID, "found", company="Acme", role="Security Architect"),
            ev("2026-11-01", RID, "set", field="url", value="https://Example.com/jobs/acme/"),
            ev("2026-11-01", RID, "validated"),
            ev("2026-11-01", beta, "found", company="Beta", role="Analyst"),
            ev("2026-11-01", beta, "set", field="url", value="https://example.com/jobs/beta"),
            ev("2026-11-01", beta, "validated"),
        ]
        self.log = self.root / "events.csv"
        t.write_events(rows, self.log)
        self.client.batch_jobs([
            {"op": "upsert", "key": "job-acme", "entry": {"title": "Security Architect", "company": "Acme", "url": "https://example.com/jobs/acme", "status": "ranked", "rank_score": 80, "first_seen": "2026-11-01"}}
        ])

    def test_job_key_backfill_by_normalized_url_and_unmatched_report(self):
        summary = import_events_csv(self.log, self.client, root=self.root)
        self.assertEqual(summary["unmatched_roles"], ["beta_analyst"])
        self.assertEqual(summary["job_keys"], {RID: "job-acme"})
        self.assertEqual(summary["events"], 7)  # 6 CSV rows + 1 synthetic set
        role = self.client.get_role(RID)
        self.assertEqual(role["job_key"], "job-acme")
        self.assertEqual(self.mock.head_seq(), 7)

    def test_dry_run_uploads_nothing(self):
        summary = import_events_csv(self.log, self.client, root=self.root, dry_run=True)
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["job_keys"], {RID: "job-acme"})
        self.assertEqual(summary["unmatched_roles"], ["beta_analyst"])
        self.assertEqual(self.mock.head_seq(), 0)
        self.assertEqual(self.mock.post_attempts, 0)


class ReportGenTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockRecords()
        self.addCleanup(self.mock.close)
        self.client = self.mock.client()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        append_events_api(
            [
                {"date": "2026-11-01", "id": RID, "type": "found", "company": "Acme", "role": "Security Architect"},
                {"date": "2026-11-01", "id": RID, "type": "set", "field": "url", "value": "https://example.com/jobs/acme"},
                {"date": "2026-11-01", "id": RID, "type": "set", "field": "sector", "value": "Tech"},
                {"date": "2026-11-01", "id": RID, "type": "validated"},
                {"date": "2026-11-02", "id": RID, "type": "drafted"},
                {"date": "2026-11-03", "id": RID, "type": "applied"},
            ],
            self.client,
            trigger_report=False,
        )
        pack = self.root / "documents" / "applications" / "acme_security_architect"
        pack.mkdir(parents=True)
        (pack / "outcome.md").write_text("## Interview stages reached\n- [x] Phone screen\n", encoding="utf-8")

    def test_payload_matches_direct_report_data(self):
        data, html = build_report_payload(self.root, self.client)
        # Direct reference: same derived CSV + outcome in a fresh temp tree.
        with tempfile.TemporaryDirectory() as d:
            direct_root = Path(d)
            roles = [{k: v for k, v in r.items() if k != "head_seq"} for r in self.client.list_roles()]
            (direct_root / "job_search_tracker.csv").write_text(t.legacy_csv(roles), encoding="utf-8", newline="")
            dest = direct_root / "documents" / "applications" / "acme_security_architect"
            dest.mkdir(parents=True)
            (dest / "outcome.md").write_text("## Interview stages reached\n- [x] Phone screen\n", encoding="utf-8")
            direct = report_data.load(str(direct_root))
        self.assertEqual(data["counts"], dict(direct["counts"]))
        self.assertEqual(data["funnel"], [list(item) for item in direct["funnel"]])
        self.assertEqual(data["timeline"][0], direct["timeline"][0])
        self.assertEqual(
            data["timeline"][1],
            [[when.isoformat(), count] for when, count in direct["timeline"][1]],
        )
        self.assertEqual(len(data["rows"]), len(direct["rows"]))
        self.assertEqual(data["rows"][0]["status"], "applied")
        self.assertEqual(data["sent"], data["rows"])
        json.dumps(data)  # fully JSON-safe
        self.assertIn("Acme", html)

    def test_generate_and_publish_uploads_global_report_files(self):
        out = self.root / "out"
        summary = generate_and_publish_report(self.root, self.client, out_dir=out)
        self.assertTrue((out / "report.json").is_file())
        self.assertTrue((out / "report.html").is_file())
        self.assertIn("global/report.json", self.mock.files)
        self.assertIn("global/report.html", self.mock.files)
        status, _headers, body = self.client.get_file("global/report.json")
        self.assertEqual(status, 200)
        published = json.loads(body.decode("utf-8"))
        self.assertEqual(published["counts"], summary["data"]["counts"])


class AutoReportTriggerTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockRecords()
        self.addCleanup(self.mock.close)
        self.client = self.mock.client()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        append_events_api(
            [
                {"date": "2026-11-01", "id": RID, "type": "found", "company": "Acme", "role": "Security Architect"},
                {"date": "2026-11-01", "id": RID, "type": "set", "field": "url", "value": "https://example.com/jobs/acme"},
                {"date": "2026-11-01", "id": RID, "type": "validated"},
                {"date": "2026-11-02", "id": RID, "type": "drafted"},
            ],
            self.client,
            trigger_report=False,
        )

    def test_event_write_triggers_report_regeneration(self):
        self.assertNotIn("global/report.json", self.mock.files)
        append_events_api(
            [{"date": "2026-11-03", "id": RID, "type": "decided_to_apply"}],
            self.client,
            root=self.root,
            trigger_report=True,
        )
        self.assertIn("global/report.json", self.mock.files)
        self.assertIn("global/report.html", self.mock.files)

    def test_outcome_publish_triggers_report_regeneration(self):
        pack = self.root / "documents" / "applications" / "acme_security_architect"
        pack.mkdir(parents=True)
        outcome = pack / "outcome.md"
        outcome.write_text("## Interview stages reached\n- [x] Phone screen\n", encoding="utf-8")
        args = __import__("argparse").Namespace(
            all=False, changed=False, paths=[str(outcome)], dry_run=False,
            require_api=False, json=True, rev="HEAD",
        )
        env = clean_env({"RECORDS_URL": self.mock.url})
        with mock.patch.object(records_cli, "ROOT", self.root), \
                mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(records_cli.cmd_publish(args), 0)
        self.assertIn("roles/acme_security_architect/outcome.md", self.mock.files)
        self.assertIn("global/report.json", self.mock.files)
        self.assertIn("global/report.html", self.mock.files)


class SeedDemoTests(unittest.TestCase):
    def test_seed_demo_end_to_end_and_idempotent(self):
        mock = MockRecords()
        self.addCleanup(mock.close)
        client = mock.client()
        expected_roles = len(t.load_roles(SAMPLE))
        summary = seed_demo_data(ROOT, client)
        self.assertTrue(summary["seeded_events"])
        self.assertEqual(summary["roles"], expected_roles)
        self.assertEqual(len(mock.jobs), expected_roles)
        self.assertGreater(mock.head_seq(), 0)
        roles = client.list_roles()
        self.assertEqual(len(roles), expected_roles)
        self.assertTrue(all(r.get("job_key", "").startswith("demo-") for r in roles), [r.get("job_key") for r in roles])
        self.assertIn("global/report.json", mock.files)

        head = mock.head_seq()
        again = seed_demo_data(ROOT, client)
        self.assertFalse(again["seeded_events"])
        self.assertEqual(mock.head_seq(), head)

    def test_seed_demo_dry_run_touches_nothing(self):
        mock = MockRecords()
        self.addCleanup(mock.close)
        summary = seed_demo_data(ROOT, mock.client(), dry_run=True)
        self.assertTrue(summary["dry_run"])
        self.assertEqual(len(mock.jobs), 0)
        self.assertEqual(mock.head_seq(), 0)
        self.assertEqual(len(mock.files), 0)


class TrackerSubmitRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.log, self.csv = d / "events.csv", d / "job_search_tracker.csv"
        t.main(["--events", str(self.log), "--csv", str(self.csv), "add", "--company", "Acme",
                "--role", "Security Architect", "--url", "https://example.com/j", "--date", "2026-11-01"])
        self.rid = t.fold(t.read_events(self.log))[0][0]["id"]
        t.main(["--events", str(self.log), "--csv", str(self.csv), "event", self.rid, "validated", "--date", "2026-11-01"])

    def test_api_write_failure_prints_the_exact_retry_command(self):
        stderr = io.StringIO()
        with mock.patch.object(t, "append_event", side_effect=RecordsError("boom", status=500)), \
                mock.patch.dict(os.environ, {"RECORDS_URL": "https://records.example.com"}), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(RecordsError):
                ts.submit(self.log, self.csv, self.rid, "2026-11-03", note="went fine",
                          artifact="documents/applications/a/cv.pdf", commit="abc1234")
        expected = (
            f"retry: python3 tools/records.py submit {self.rid} --date 2026-11-03 "
            "--note went fine --artifact documents/applications/a/cv.pdf --commit abc1234"
        )
        self.assertIn(expected, stderr.getvalue())

    def test_no_retry_command_without_records_url(self):
        stderr = io.StringIO()
        with mock.patch.object(t, "append_event", side_effect=RecordsError("boom", status=500)), \
                mock.patch.dict(os.environ, {"RECORDS_URL": ""}), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(RecordsError):
                ts.submit(self.log, self.csv, self.rid, "2026-11-03")
        self.assertNotIn("retry:", stderr.getvalue())

    def test_check_packs_uses_the_api_seam(self):
        mock_server = MockRecords()
        self.addCleanup(mock_server.close)
        client = mock_server.client()
        append_events_api(
            [
                {"date": "2026-11-01", "id": RID, "type": "found", "company": "Acme", "role": "Security Architect"},
                {"date": "2026-11-01", "id": RID, "type": "set", "field": "url", "value": "https://example.com/jobs/acme"},
                {"date": "2026-11-01", "id": RID, "type": "validated"},
                {"date": "2026-11-02", "id": RID, "type": "decided_to_apply"},
                {"date": "2026-11-03", "id": RID, "type": "applied"},
            ],
            client,
            trigger_report=False,
        )
        packs = Path(self.tmp.name) / "packs"
        (packs / "acme").mkdir(parents=True)
        (packs / "acme" / "tracker.csv").write_text(
            "date,company,role,status\n2026-11-03,Acme,Security Architect,applied\n", encoding="utf-8"
        )
        with mock.patch.dict(os.environ, {"RECORDS_URL": mock_server.url}):
            roles = t.load_roles()
            self.assertEqual(ts.check_packs(packs, roles), [])


class RecordsCliEventsTests(unittest.TestCase):
    """The records.py event/submit/roles/report commands against the mock API (subprocess)."""

    def setUp(self):
        self.mock = MockRecords()
        self.addCleanup(self.mock.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_cli(self, *args, env_extra=None):
        import subprocess

        env = clean_env({"RECORDS_URL": self.mock.url, "TRACKER_CSV": str(Path(self.tmp.name) / "job_search_tracker.csv"), **(env_extra or {})})
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "records.py"), *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
        )

    def test_event_submit_roles_report_and_retract(self):
        add = self.run_cli(
            "event", "add", "--company", "Acme", "--role", "Security Architect",
            "--url", "https://example.com/jobs/acme", "--fit", "80", "--job-key", "job-acme",
            "--date", "2026-11-01", "--json",
        )
        self.assertEqual(add.returncode, 0, add.stderr)
        role = json.loads(add.stdout)
        rid = role["id"]
        self.assertEqual(rid, RID)
        self.assertTrue(role.get("job_key") == "job-acme")

        validated = self.run_cli("event", "record", rid, "validated", "--date", "2026-11-01", "--json")
        self.assertEqual(validated.returncode, 0, validated.stderr)

        listed = self.run_cli("roles", "list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual([r["id"] for r in json.loads(listed.stdout)["roles"]], [rid])

        submitted = self.run_cli("submit", rid, "--date", "2026-11-03", "--json")
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        self.assertEqual(json.loads(submitted.stdout)["status"], "applied")

        # Retract the applied event (seq from the log) -> back to considering.
        _head, rows = self.mock.client().iter_all_events()
        applied_seq = next(r["seq"] for r in rows if r["type"] == "applied")
        retracted = self.run_cli("event", "retract", rid, str(applied_seq), "--note", "wrong record", "--date", "2026-11-04", "--json")
        self.assertEqual(retracted.returncode, 0, retracted.stderr)
        got = self.run_cli("roles", "get", rid, "--json")
        self.assertEqual(json.loads(got.stdout)["status"], "considering")

        rebuilt = self.run_cli("rebuild-roles", "--json")
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr)
        self.assertEqual(json.loads(rebuilt.stdout)["count"], 1)

        report = self.run_cli("report", "--json")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("global/report.json", self.mock.files)

    def test_cli_import_events_with_backfill(self):
        self.mock.client().batch_jobs([
            {"op": "upsert", "key": "job-acme", "entry": {"title": "Security Architect", "company": "Acme", "url": "https://example.com/jobs/acme", "status": "ranked"}}
        ])
        log = Path(self.tmp.name) / "events.csv"
        t.write_events(found_rows(), log)
        result = self.run_cli("import", "--events", str(log), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["job_keys"], {RID: "job-acme"})
        self.assertEqual(summary["unmatched_roles"], [])


class TransferEventsRoundTripTests(unittest.TestCase):
    def test_archive_round_trip_carries_events_and_roles(self):
        from records.transfer import export_archive, import_archive

        src = MockRecords()
        self.addCleanup(src.close)
        append_events_api(
            [
                {"date": "2026-11-01", "id": RID, "type": "found", "company": "Acme", "role": "Security Architect"},
                {"date": "2026-11-01", "id": RID, "type": "set", "field": "url", "value": "https://example.com/jobs/acme"},
                {"date": "2026-11-01", "id": RID, "type": "validated"},
            ],
            src.client(),
            trigger_report=False,
        )
        with tempfile.TemporaryDirectory() as d:
            archive = Path(d) / "archive"
            manifest = export_archive(Path(d) / "empty", archive, client=src.client())
            self.assertEqual(manifest["counts"]["events"], 3)
            self.assertEqual(manifest["counts"]["roles"], 1)

            dst = MockRecords()
            self.addCleanup(dst.close)
            summary = import_archive(archive, client=dst.client())
            self.assertEqual(summary["events_imported"], 3)
            self.assertEqual(summary["roles_imported"], 1)
            self.assertEqual(dst.head_seq(), 3)
            self.assertEqual(dst.client().list_roles()[0]["id"], RID)


if __name__ == "__main__":
    unittest.main()
