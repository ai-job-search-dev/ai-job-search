"""Phase 3: jobs snapshot sync, three-way merge, kv, CLI and transfer.

The mock server is a stateful ThreadingHTTPServer speaking the Phase-3
/api/jobs + /api/kv + /api/health contract with the same optimistic
concurrency semantics as the Worker (atomic batch guards, soft deletes).
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from records.client import RecordsClient, RecordsError  # noqa: E402
from records.config import load_config  # noqa: E402
from records.jobs_sync import (  # noqa: E402
    SyncConflictError,
    base_path_for,
    compute_diff,
    import_seen_jobs,
    load_seen_doc,
    pull_jobs,
    push_jobs,
    three_way_merge,
)
from records.kv_store import import_research_dir, kv_delete, kv_get, kv_list, kv_put  # noqa: E402
from records.transfer import export_archive, import_archive  # noqa: E402

RECORDS_CLI = ROOT / "tools" / "records.py"
EPOCH = datetime(2026, 12, 9, tzinfo=timezone.utc)


def clean_env(extra=None):
    env = dict(os.environ)
    for name in ("RECORDS_URL", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "RECORDS_SINGLE_HEADER"):
        env.pop(name, None)
    env.update(extra or {})
    return env


def derive_remote(entry):
    if entry.get("remote_status") is not None:
        return str(entry["remote_status"])
    if entry.get("workplace") is not None:
        return str(entry["workplace"])
    remote = entry.get("remote")
    if isinstance(remote, str):
        return remote
    if remote is True:
        return "remote"
    return ""


def derive_row(key, entry, updated_at):
    rank = entry.get("rank_score")
    return {
        "key": key,
        "entry": copy.deepcopy(entry),
        "status": entry.get("status") if isinstance(entry.get("status"), str) else "",
        "rank_score": round(rank) if isinstance(rank, (int, float)) and not isinstance(rank, bool) else None,
        "remote_status": derive_remote(entry),
        "company": entry.get("company") if isinstance(entry.get("company"), str) else "",
        "title": entry.get("title") if isinstance(entry.get("title"), str) else "",
        "first_seen": entry.get("first_seen") if isinstance(entry.get("first_seen"), str) else "",
        "updated_at": updated_at,
        "deleted_at": None,
    }


class JobsKvHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _reply(self, status, payload=None, body=None):
        data = body if body is not None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _body_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw.decode("utf-8")) if raw else None

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def _dispatch(self):
        mock = self.server.mock
        parsed = urlparse(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        method = self.command
        with mock.lock:
            if path == "/api/health":
                return self._reply(200, {"ok": True, "schema_version": 1})
            if path == "/api/files":
                return self._reply(200, {"files": []})
            if path == "/api/jobs" and method == "GET":
                return self._jobs_list(mock, query)
            if path == "/api/jobs/batch" and method == "POST":
                return self._jobs_batch(mock)
            if path.startswith("/api/jobs/") and method == "GET":
                return self._job_get(mock, unquote(path[len("/api/jobs/"):]), query)
            if path.startswith("/api/kv/"):
                return self._kv(mock, path, query, method)
            return self._reply(404, {"error": "not_found", "message": f"no route for {path}"})

    def _jobs_list(self, mock, query):
        include_deleted = query.get("include_deleted") in ("1", "true")
        try:
            limit = int(query.get("limit", "100"))
        except ValueError:
            return self._reply(400, {"error": "invalid_query", "message": "limit must be an integer"})
        if not 1 <= limit <= 500:
            return self._reply(400, {"error": "invalid_query", "message": "limit out of range"})
        rows = []
        for key in sorted(mock.jobs):
            row = mock.jobs[key]
            if row["deleted_at"] is not None and not include_deleted:
                continue
            if "after" in query and not key > query["after"]:
                continue
            if "status" in query and row["status"] != query["status"]:
                continue
            if "remote_status" in query and row["remote_status"] != query["remote_status"]:
                continue
            if "changed_since" in query and not row["updated_at"] > query["changed_since"]:
                continue
            if "min_score" in query:
                try:
                    minimum = int(query["min_score"])
                except ValueError:
                    return self._reply(400, {"error": "invalid_query", "message": "min_score must be an integer"})
                if not (row["rank_score"] is not None and row["rank_score"] >= minimum):
                    continue
            rows.append(copy.deepcopy(row))
        page = rows[:limit]
        nxt = page[-1]["key"] if len(rows) > limit and page else None
        return self._reply(200, {"jobs": page, "next": nxt})

    def _job_get(self, mock, key, query):
        include_deleted = query.get("include_deleted") in ("1", "true")
        row = mock.jobs.get(key)
        if row is None or (row["deleted_at"] is not None and not include_deleted):
            return self._reply(404, {"error": "not_found", "message": f"No job for {key}."})
        return self._reply(200, copy.deepcopy(row))

    def _jobs_batch(self, mock):
        body = self._body_json() or {}
        ops = body.get("ops") or []
        conflicts = []
        for op in ops:
            if "expect_updated_at" not in op:
                continue
            row = mock.jobs.get(op["key"])
            actual = row["updated_at"] if row is not None and row["deleted_at"] is None else None
            if actual != op["expect_updated_at"]:
                conflicts.append(
                    {
                        "key": op["key"],
                        "expected_updated_at": op["expect_updated_at"],
                        "actual_updated_at": actual,
                        "deleted_at": row["deleted_at"] if row else None,
                        "entry": copy.deepcopy(row["entry"]) if row else None,
                    }
                )
        if conflicts:
            return self._reply(409, {"error": "conflict", "message": "One or more jobs changed concurrently.", "conflicts": conflicts})
        stamp = mock.next_stamp()
        results = []
        for op in ops:
            if op["op"] == "upsert":
                mock.jobs[op["key"]] = derive_row(op["key"], op["entry"], stamp)
            else:
                row = mock.jobs.get(op["key"])
                if row is not None and row["deleted_at"] is None:
                    row["deleted_at"] = stamp
                    row["updated_at"] = stamp
            results.append({"key": op["key"], "op": op["op"], "updated_at": stamp})
        return self._reply(200, {"ok": True, "updated_at": stamp, "applied": len(ops), "results": results})

    def _kv(self, mock, path, query, method):
        parts = [unquote(p) for p in path[len("/api/kv/"):].split("/")]
        if len(parts) == 1:
            ns = parts[0]
            if method != "GET":
                return self._reply(405, {"error": "method_not_allowed", "message": "Use GET"})
            items = [
                {"key": key, "value": copy.deepcopy(row["value"]), "updated_at": row["updated_at"]}
                for (row_ns, key), row in sorted(mock.kv.items())
                if row_ns == ns
            ]
            return self._reply(200, {"ns": ns, "items": items})
        ns, key = parts[0], parts[1]
        if method == "GET":
            row = mock.kv.get((ns, key))
            if row is None:
                return self._reply(404, {"error": "not_found", "message": "no kv entry"})
            return self._reply(200, {"ns": ns, "key": key, "value": copy.deepcopy(row["value"]), "updated_at": row["updated_at"]})
        if method == "DELETE":
            existed = mock.kv.pop((ns, key), None) is not None
            return self._reply(200, {"ok": True, "deleted": existed, "ns": ns, "key": key})
        if method == "PUT":
            body = self._body_json() or {}
            if "value" not in body:
                return self._reply(400, {"error": "invalid_body", "message": "value required"})
            row = mock.kv.get((ns, key))
            if "expect_updated_at" in body:
                actual = row["updated_at"] if row is not None else None
                if body["expect_updated_at"] != actual:
                    current = (
                        {"ns": ns, "key": key, "value": copy.deepcopy(row["value"]), "updated_at": row["updated_at"]}
                        if row is not None
                        else None
                    )
                    return self._reply(409, {"error": "conflict", "message": "KV entry changed concurrently.", "current": current})
            stamp = mock.next_stamp()
            mock.kv[(ns, key)] = {"value": copy.deepcopy(body["value"]), "updated_at": stamp}
            return self._reply(200, {"ok": True, "ns": ns, "key": key, "value": copy.deepcopy(body["value"]), "updated_at": stamp})
        return self._reply(405, {"error": "method_not_allowed", "message": "method not allowed"})


class MockRecordsServer:
    def __init__(self):
        self.jobs = {}
        self.kv = {}
        self.lock = threading.Lock()
        self.counter = 0
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), JobsKvHandler)
        self.httpd.daemon_threads = True
        self.httpd.mock = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def next_stamp(self):
        self.counter += 1
        return (EPOCH + timedelta(seconds=self.counter)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def client(self):
        return RecordsClient(load_config({"RECORDS_URL": self.url}))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def entry(**overrides):
    base = {
        "title": "Security Analyst",
        "company": "Acme",
        "url": "https://example.com/jobs/1",
        "status": "new",
        "location": "Copenhagen",
        "first_seen": "2026-12-01",
    }
    base.update(overrides)
    return base


def write_seen(path: Path, seen: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"seen": seen}, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_seen(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))["seen"]


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.server = MockRecordsServer()
        self.addCleanup(self.server.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def client(self):
        return self.server.client()

    def worktree(self, name):
        path = self.dir / name / "seen_jobs.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def seed(self, mapping):
        ops = [{"op": "upsert", "key": key, "entry": value} for key, value in mapping.items()]
        return self.client().batch_jobs(ops)


class MergeUnitTests(unittest.TestCase):
    def test_three_way_merge_disjoint_and_conflicting_fields(self):
        base = {"a": 1, "b": 2, "c": 3, "gone": "x"}
        local = {"a": 10, "b": 2, "c": 3}
        remote = {"a": 1, "b": 20, "c": 3, "gone": "x", "new": True}
        merged, conflicts = three_way_merge(base, local, remote)
        self.assertEqual(conflicts, [])
        self.assertEqual(merged, {"a": 10, "b": 20, "c": 3, "new": True})

        merged, conflicts = three_way_merge(base, {"a": 10}, {"a": 99})
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["field"], "a")
        self.assertEqual(conflicts[0]["base"], 1)
        self.assertEqual(conflicts[0]["local"], 10)
        self.assertEqual(conflicts[0]["remote"], 99)

        merged, conflicts = three_way_merge({"arr": [1]}, {"arr": [1, 2]}, {"arr": [1, 3]})
        self.assertEqual([c["field"] for c in conflicts], ["arr"])

    def test_compute_diff_sorted_with_deletes_and_inserts(self):
        ops = compute_diff(
            {"b": {"v": 2}, "c": {"v": 3}},
            {"a": {"v": 1}, "b": {"v": 1}},
            {"a": "t-a", "b": "t-b"},
        )
        self.assertEqual(
            ops,
            [
                {"op": "delete", "key": "a", "expect_updated_at": "t-a"},
                {"op": "upsert", "key": "b", "entry": {"v": 2}, "expect_updated_at": "t-b"},
                {"op": "upsert", "key": "c", "entry": {"v": 3}, "expect_updated_at": None},
            ],
        )

    def test_base_path_and_load_seen_doc_shapes(self):
        self.assertEqual(base_path_for(Path("x/seen_jobs.json")), Path("x/seen_jobs.base.json"))
        with tempfile.TemporaryDirectory() as tmp:
            flat = Path(tmp) / "flat.json"
            flat.write_text(json.dumps({"k": {"title": "T"}}), encoding="utf-8")
            doc, seen = load_seen_doc(flat)
            self.assertEqual(seen, {"k": {"title": "T"}})
            missing_doc, missing_seen = load_seen_doc(Path(tmp) / "nope.json")
            self.assertEqual((missing_doc, missing_seen), ({"seen": {}}, {}))
            bad = Path(tmp) / "bad.json"
            bad.write_text("{nope", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_seen_doc(bad)

    def test_sync_conflict_message_lists_key_fields_and_values(self):
        err = SyncConflictError(
            [{"key": "job-1", "fields": [{"field": "rank_score", "base": 1, "local": 2, "remote": 3}]}]
        )
        text = str(err)
        self.assertIn("job-1", text)
        self.assertIn("rank_score", text)
        self.assertIn("base=1", text)
        self.assertIn("local=2", text)
        self.assertIn("remote=3", text)
        self.assertEqual(err.conflicts[0]["key"], "job-1")


class PullPushTests(ServerTestCase):
    def test_pull_push_round_trip_and_idempotent_second_push(self):
        self.seed({"job-1": entry(), "job-2": entry(title="Other")})
        state = self.worktree("a")
        summary = pull_jobs(state, self.client())
        self.assertEqual(summary["count"], 2)
        self.assertEqual(set(read_seen(state)), {"job-1", "job-2"})
        base = json.loads(base_path_for(state).read_text(encoding="utf-8"))
        self.assertEqual(set(base["updated_at"]), {"job-1", "job-2"})

        seen = read_seen(state)
        seen["job-3"] = entry(title="New")
        seen["job-1"] = {**seen["job-1"], "status": "ranked"}
        write_seen(state, seen)
        result = push_jobs(state, self.client())
        self.assertEqual(result["uploaded"], 2)
        self.assertEqual(result["deleted"], 0)

        again = push_jobs(state, self.client())
        self.assertEqual(again, {"uploaded": 0, "deleted": 0, "merged": 0, "retries": 0})
        self.assertEqual(self.client().get_job("job-3")["entry"]["title"], "New")

    def test_concurrent_scrape_and_rank_merge_disjoint_fields_without_loss(self):
        self.seed({"job-1": entry(location="Copenhagen")})
        state_a = self.worktree("a-scrape")
        state_b = self.worktree("b-rank")
        pull_jobs(state_a, self.client())
        pull_jobs(state_b, self.client())

        # Worktree A (/scrape): adds jobs and changes job-1.location.
        seen_a = read_seen(state_a)
        seen_a["job-1"] = {**seen_a["job-1"], "location": "Remote (EU)"}
        seen_a["job-2"] = entry(title="Scraped Two", url="https://example.com/jobs/2")
        seen_a["job-3"] = entry(title="Scraped Three", url="https://example.com/jobs/3")
        write_seen(state_a, seen_a)
        result_a = push_jobs(state_a, self.client())
        self.assertEqual(result_a["retries"], 0)

        # Worktree B (/rank): scores the same job-1 on disjoint fields.
        seen_b = read_seen(state_b)
        seen_b["job-1"] = {
            **seen_b["job-1"],
            "status": "ranked",
            "rank_score": 82,
            "rank_verdict": "Strong Fit",
            "strengths": ["python"],
        }
        write_seen(state_b, seen_b)
        result_b = push_jobs(state_b, self.client())
        self.assertGreaterEqual(result_b["retries"], 1)
        self.assertGreaterEqual(result_b["merged"], 1)

        merged_local = read_seen(state_b)["job-1"]
        self.assertEqual(merged_local["location"], "Remote (EU)")
        self.assertEqual(merged_local["rank_score"], 82)

        remote_state = self.worktree("c-verify")
        pull_jobs(remote_state, self.client())
        remote = read_seen(remote_state)
        self.assertEqual(set(remote), {"job-1", "job-2", "job-3"}, "zero lost entries")
        self.assertEqual(remote["job-1"]["location"], "Remote (EU)", "A's field survives")
        self.assertEqual(remote["job-1"]["rank_score"], 82, "B's field survives")
        self.assertEqual(remote["job-1"]["status"], "ranked")
        self.assertEqual(remote["job-2"]["title"], "Scraped Two")

    def test_forced_same_field_conflict_raises_without_overwriting_either_side(self):
        self.seed({"job-1": entry(rank_score=10, notes="base")})
        state_a = self.worktree("a")
        state_b = self.worktree("b")
        pull_jobs(state_a, self.client())
        pull_jobs(state_b, self.client())

        seen_a = read_seen(state_a)
        seen_a["job-1"] = {**seen_a["job-1"], "rank_score": 50}
        write_seen(state_a, seen_a)
        push_jobs(state_a, self.client())

        seen_b = read_seen(state_b)
        seen_b["job-1"] = {**seen_b["job-1"], "rank_score": 99}
        write_seen(state_b, seen_b)
        before = state_b.read_text(encoding="utf-8")

        with self.assertRaises(SyncConflictError) as raised:
            push_jobs(state_b, self.client())
        text = str(raised.exception)
        self.assertIn("job-1", text)
        self.assertIn("rank_score", text)
        self.assertEqual(raised.exception.conflicts[0]["key"], "job-1")
        self.assertEqual(raised.exception.conflicts[0]["fields"][0]["field"], "rank_score")

        self.assertEqual(state_b.read_text(encoding="utf-8"), before, "local file untouched")
        self.assertEqual(self.client().get_job("job-1")["entry"]["rank_score"], 50, "remote untouched")

    def test_key_migration_pushes_delete_of_old_and_upsert_of_new(self):
        self.seed({"old-key": entry(title="Migrated")})
        state = self.worktree("a")
        pull_jobs(state, self.client())
        seen = read_seen(state)
        seen["new-key"] = seen.pop("old-key")
        write_seen(state, seen)
        result = push_jobs(state, self.client())
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["uploaded"], 1)
        with self.assertRaises(RecordsError) as raised:
            self.client().get_job("old-key")
        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(self.client().get_job("new-key")["entry"]["title"], "Migrated")
        deleted = self.client().get_job("old-key", include_deleted=True)
        self.assertIsNotNone(deleted["deleted_at"])

    def test_delete_vs_modify_is_unresolvable(self):
        self.seed({"job-1": entry()})
        state_a = self.worktree("a")
        state_b = self.worktree("b")
        pull_jobs(state_a, self.client())
        pull_jobs(state_b, self.client())
        seen_a = read_seen(state_a)
        seen_a["job-1"] = {**seen_a["job-1"], "rank_score": 77}
        write_seen(state_a, seen_a)
        push_jobs(state_a, self.client())

        seen_b = read_seen(state_b)
        del seen_b["job-1"]
        write_seen(state_b, seen_b)
        with self.assertRaises(SyncConflictError) as raised:
            push_jobs(state_b, self.client())
        self.assertIn("job-1", str(raised.exception))
        self.assertIsNotNone(self.client().get_job("job-1")["entry"].get("rank_score"))

    def test_import_seen_jobs_dry_run_then_real(self):
        seen_path = self.dir / "incoming" / "seen_jobs.json"
        write_seen(seen_path, {"imp-1": entry(), "imp-2": entry(title="Two")})
        dry = import_seen_jobs(seen_path, self.client(), dry_run=True)
        self.assertEqual(dry, {"count": 2, "batches": 1, "dry_run": True})
        with self.assertRaises(RecordsError):
            self.client().get_job("imp-1")

        done = import_seen_jobs(seen_path, self.client())
        self.assertEqual(done["count"], 2)
        self.assertEqual(self.client().get_job("imp-2")["entry"]["title"], "Two")
        base_doc, base_seen = load_seen_doc(base_path_for(seen_path))
        self.assertEqual(set(base_seen), {"imp-1", "imp-2"})
        self.assertEqual(set(base_doc["updated_at"]), {"imp-1", "imp-2"})


class KvTests(ServerTestCase):
    def test_kv_api_round_trip_and_expect_conflict(self):
        client = self.client()
        put = client.put_kv("system", "cursor", {"at": 1})
        self.assertEqual(put["updated_at"], client.get_kv("system", "cursor")["updated_at"])
        self.assertEqual([row["key"] for row in client.list_kv("system")], ["cursor"])

        with self.assertRaises(RecordsError) as raised:
            client.put_kv("system", "cursor", {"at": 2}, expect_updated_at=None)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.payload["current"]["value"], {"at": 1})

        with self.assertRaises(RecordsError) as raised:
            client.put_kv("system", "cursor", {"at": 2}, expect_updated_at="1970-01-01T00:00:00.000Z")
        self.assertEqual(raised.exception.status, 409)

        client.put_kv("system", "cursor", {"at": 3}, expect_updated_at=put["updated_at"])
        self.assertEqual(client.get_kv("system", "cursor")["value"], {"at": 3})

        self.assertTrue(client.delete_kv("system", "cursor")["deleted"])
        self.assertFalse(client.delete_kv("system", "cursor")["deleted"])
        with self.assertRaises(RecordsError):
            client.get_kv("system", "cursor")

    def test_kv_store_file_backend_mappings(self):
        root = self.dir / "repo"
        kv_put(root, "company_research", "acme", {"name": "Acme"})
        self.assertTrue((root / "company_research" / "acme.json").is_file())
        kv_put(root, "gmail_sync", "cursor", {"at": 1})
        self.assertTrue((root / "gmail_sync" / "cursor.json").is_file())
        kv_put(root, "job_scraper", "state", {"x": 2})
        self.assertTrue((root / "job_scraper" / "state.json").is_file())
        kv_put(root, "system", "flag", True)
        self.assertTrue((root / "system" / "flag.json").is_file())
        kv_put(root, "custom_ns", "thing", [1, 2])
        self.assertTrue((root / ".records_kv" / "custom_ns" / "thing.json").is_file())

        self.assertEqual(kv_get(root, "company_research", "acme")["value"], {"name": "Acme"})
        self.assertEqual([r["key"] for r in kv_list(root, "company_research")], ["acme"])
        self.assertEqual(kv_list(root, "missing_ns"), [])
        first = kv_get(root, "gmail_sync", "cursor")
        kv_put(root, "gmail_sync", "cursor", {"at": 2}, expect_updated_at=first["updated_at"])
        with self.assertRaises(RecordsError) as raised:
            kv_put(root, "gmail_sync", "cursor", {"at": 3}, expect_updated_at=first["updated_at"])
        self.assertEqual(raised.exception.status, 409)
        self.assertTrue(kv_delete(root, "company_research", "acme")["deleted"])
        with self.assertRaises(RecordsError):
            kv_get(root, "company_research", "acme")
        with self.assertRaises(ValueError):
            kv_get(root, "company_research", "../escape")

    def test_kv_store_file_backend_rapid_updates_advance_timestamp(self):
        root = self.dir / "repo"
        prev = kv_put(root, "gmail_sync", "cursor", {"step": 0})
        for step in range(1, 11):
            curr = kv_put(root, "gmail_sync", "cursor", {"step": step}, expect_updated_at=prev["updated_at"])
            self.assertNotEqual(curr["updated_at"], prev["updated_at"])
            self.assertGreater(curr["updated_at"], prev["updated_at"])
            with self.assertRaises(RecordsError) as raised:
                kv_put(root, "gmail_sync", "cursor", {"step": -1}, expect_updated_at=prev["updated_at"])
            self.assertEqual(raised.exception.status, 409)
            prev = curr

    def test_kv_store_file_backend_coarse_clock_regression(self):
        root = self.dir / "repo"
        kv_put(root, "gmail_sync", "cursor", {"step": 0})
        path = root / "gmail_sync" / "cursor.json"
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        prev = kv_get(root, "gmail_sync", "cursor")
        curr = kv_put(root, "gmail_sync", "cursor", {"step": 1}, expect_updated_at=prev["updated_at"])
        self.assertGreater(curr["updated_at"], prev["updated_at"])
        with self.assertRaises(RecordsError) as raised:
            kv_put(root, "gmail_sync", "cursor", {"step": 2}, expect_updated_at=prev["updated_at"])
        self.assertEqual(raised.exception.status, 409)

    def test_import_research_dir(self):
        research = self.dir / "research"
        research.mkdir()
        (research / "acme.json").write_text(json.dumps({"name": "Acme"}), encoding="utf-8")
        (research / "globex.json").write_text(json.dumps({"name": "Globex"}), encoding="utf-8")
        dry = import_research_dir(research, self.client(), dry_run=True)
        self.assertEqual(dry["count"], 2)
        self.assertEqual(self.client().list_kv("company_research"), [])
        done = import_research_dir(research, self.client())
        self.assertEqual(done["imported"], 2)
        self.assertEqual(
            [r["key"] for r in self.client().list_kv("company_research")], ["acme", "globex"]
        )


class UpstreamHookTests(ServerTestCase):
    def make_worktree(self, name):
        """A fresh temp copy of the upstream state tools + records package."""
        root = self.dir / name
        tools = root / "tools"
        tools.mkdir(parents=True)
        for filename in ("rank_state.py", "scrape_state.py", "job_key.py"):
            shutil.copy2(ROOT / "tools" / filename, tools / filename)
        shutil.copytree(
            ROOT / "tools" / "records",
            tools / "records",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        return root, tools

    def run_tool(self, root, tools, script, *args, env=None):
        return subprocess.run(
            [sys.executable, str(tools / script), *args],
            cwd=str(root),
            env=clean_env(env),
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_scrape_and_rank_hooks_pull_and_push_with_records_url(self):
        self.seed({"seeded-job": entry(status="new")})
        root, tools = self.make_worktree("hook-a")
        state = root / "job_scraper" / "seen_jobs.json"
        self.assertFalse(state.exists())
        env = {"RECORDS_URL": self.server.url}

        hits = root / "hits.json"
        hits.write_text(
            json.dumps([entry(title="Brand New", url="https://example.com/jobs/9", company="NewCo")]),
            encoding="utf-8",
        )
        candidates = self.run_tool(root, tools, "scrape_state.py", "candidates", "--results", str(hits), env=env)
        self.assertEqual(candidates.returncode, 0, candidates.stderr)
        selected = json.loads(candidates.stdout)["selected"]
        self.assertEqual(len(selected), 1, candidates.stdout)
        self.assertTrue(state.is_file(), "load pulled the remote state into the fresh worktree")

        enriched = {
            **entry(title="Brand New", url="https://example.com/jobs/9", company="NewCo"),
            "first_seen": "2026-12-09",
            "posted_date": "2026-12-08",
            "deadline": None,
            "fit": "high",
            "status": "new",
            "portal": "example",
            "source": "cli",
        }
        store_hits = root / "store.json"
        store_hits.write_text(json.dumps([enriched]), encoding="utf-8")
        stored = self.run_tool(root, tools, "scrape_state.py", "store", "--results", str(store_hits), env=env)
        self.assertEqual(stored.returncode, 0, stored.stderr)
        new_key = json.loads(stored.stdout)["added"][0]
        self.assertEqual(self.client().get_job(new_key)["entry"]["title"], "Brand New")

        ranked_candidates = self.run_tool(root, tools, "rank_state.py", "candidates", env=env)
        self.assertEqual(ranked_candidates.returncode, 0, ranked_candidates.stderr)
        keys = [row["key"] for row in json.loads(ranked_candidates.stdout)["selected"]]
        self.assertIn("seeded-job", keys)
        self.assertIn(new_key, keys)

        results = root / "results.json"
        results.write_text(
            json.dumps(
                {
                    "results": [
                        {
                            "key": "seeded-job",
                            "scores": {"technical": 80, "experience": 80, "behavioral": 80, "career": 80},
                            "location_verdict": "PASS",
                            "language_gate": "PASS",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        applied = self.run_tool(root, tools, "rank_state.py", "apply", "--results", str(results), env=env)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(self.client().get_job("seeded-job")["entry"]["rank_score"], 80)

    def test_hooks_without_records_url_are_file_only(self):
        root, tools = self.make_worktree("hook-b")
        state = root / "job_scraper" / "seen_jobs.json"

        ranked = self.run_tool(root, tools, "rank_state.py", "candidates")
        self.assertNotEqual(ranked.returncode, 0)
        self.assertIn("not found", ranked.stderr)
        self.assertFalse(state.exists())

        hits = root / "hits.json"
        hits.write_text(
            json.dumps([entry(title="Local Only", url="https://example.com/jobs/local")]),
            encoding="utf-8",
        )
        candidates = self.run_tool(root, tools, "scrape_state.py", "candidates", "--results", str(hits))
        self.assertEqual(candidates.returncode, 0, candidates.stderr)
        self.assertEqual(len(json.loads(candidates.stdout)["selected"]), 1)
        self.assertFalse(state.exists(), "candidates without RECORDS_URL stays file-only")


class CliTests(ServerTestCase):
    def run_cli(self, *args, env=None, input_text=None):
        return subprocess.run(
            [sys.executable, str(RECORDS_CLI), *args],
            cwd=str(ROOT),
            env=clean_env(env),
            input=input_text,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_jobs_and_kv_cli_against_api(self):
        env = {"RECORDS_URL": self.server.url}
        self.seed({"job-1": entry(rank_score=55)})

        listed = self.run_cli("jobs", "list", "--json", env=env)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        data = json.loads(listed.stdout)
        self.assertEqual([r["key"] for r in data["jobs"]], ["job-1"])

        filtered = self.run_cli("jobs", "list", "--min-score", "50", "--json", env=env)
        self.assertEqual(len(json.loads(filtered.stdout)["jobs"]), 1)
        filtered_out = self.run_cli("jobs", "list", "--min-score", "99", "--json", env=env)
        self.assertEqual(json.loads(filtered_out.stdout)["jobs"], [])

        got = self.run_cli("jobs", "get", "job-1", "--json", env=env)
        self.assertEqual(json.loads(got.stdout)["entry"]["rank_score"], 55)
        missing = self.run_cli("jobs", "get", "nope", "--json", env=env)
        self.assertNotEqual(missing.returncode, 0)

        put = self.run_cli("kv", "put", "system", "cursor", "--value", '{"at": 1}', "--json", env=env)
        self.assertEqual(put.returncode, 0, put.stderr)
        stamp = json.loads(put.stdout)["updated_at"]

        got_kv = self.run_cli("kv", "get", "system", "cursor", "--json", env=env)
        self.assertEqual(json.loads(got_kv.stdout)["value"], {"at": 1})

        listed_kv = self.run_cli("kv", "list", "system", "--json", env=env)
        self.assertEqual([r["key"] for r in json.loads(listed_kv.stdout)["items"]], ["cursor"])

        stale = self.run_cli(
            "kv", "put", "system", "cursor", "--value", '{"at": 2}',
            "--expect-updated-at", "1970-01-01T00:00:00.000Z", "--json", env=env,
        )
        self.assertNotEqual(stale.returncode, 0)
        self.assertIn("concurrently", stale.stderr)

        guarded = self.run_cli(
            "kv", "put", "system", "cursor", "--value", '{"at": 2}',
            "--expect-updated-at", stamp, "--json", env=env,
        )
        self.assertEqual(guarded.returncode, 0, guarded.stderr)

        value_file = self.dir / "value.json"
        value_file.write_text(json.dumps({"from": "file"}), encoding="utf-8")
        self.run_cli("kv", "put", "system", "byfile", "--file", str(value_file), env=env)
        self.assertEqual(self.client().get_kv("system", "byfile")["value"], {"from": "file"})

        self.run_cli("kv", "put", "system", "bystdin", "--stdin", env=env, input_text='{"from": "stdin"}')
        self.assertEqual(self.client().get_kv("system", "bystdin")["value"], {"from": "stdin"})

        deleted = self.run_cli("kv", "delete", "system", "cursor", "--json", env=env)
        self.assertTrue(json.loads(deleted.stdout)["deleted"])

    def test_pull_push_cli_and_import_variants(self):
        env = {"RECORDS_URL": self.server.url}
        self.seed({"job-1": entry()})
        state = self.dir / "cli" / "seen_jobs.json"

        pulled = self.run_cli("pull", "--state", str(state), "--json", env=env)
        self.assertEqual(pulled.returncode, 0, pulled.stderr)
        self.assertEqual(json.loads(pulled.stdout)["count"], 1)

        seen = read_seen(state)
        seen["job-2"] = entry(title="Via CLI")
        write_seen(state, seen)
        pushed = self.run_cli("push", "--state", str(state), "--json", env=env)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertEqual(json.loads(pushed.stdout)["uploaded"], 1)

        incoming = self.dir / "incoming.json"
        write_seen(incoming, {"imp-1": entry(title="Imported")})
        dry = self.run_cli("import", "--seen-jobs", str(incoming), "--dry-run", "--json", env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertTrue(json.loads(dry.stdout)["dry_run"])
        with self.assertRaises(RecordsError):
            self.client().get_job("imp-1")
        done = self.run_cli("import", "--seen-jobs", str(incoming), "--json", env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.client().get_job("imp-1")["entry"]["title"], "Imported")

        research = self.dir / "research"
        research.mkdir()
        (research / "acme.json").write_text(json.dumps({"name": "Acme"}), encoding="utf-8")
        imported = self.run_cli("import", "--research-dir", str(research), "--json", env=env)
        self.assertEqual(imported.returncode, 0, imported.stderr)
        self.assertEqual(self.client().get_kv("company_research", "acme")["value"], {"name": "Acme"})

    def test_jobs_cli_file_backend(self):
        state = ROOT / "job_scraper" / "seen_jobs.json"
        existed = state.exists()
        original = state.read_bytes() if existed else None

        def restore():
            if original is None:
                state.unlink(missing_ok=True)
                base_path_for(state).unlink(missing_ok=True)
            else:
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_bytes(original)

        self.addCleanup(restore)
        write_seen(state, {"file-job": entry(title="File Job", rank_score=61, status="ranked")})

        listed = self.run_cli("jobs", "list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        rows = json.loads(listed.stdout)["jobs"]
        self.assertEqual([r["key"] for r in rows], ["file-job"])
        self.assertEqual(rows[0]["entry"]["title"], "File Job")

        got = self.run_cli("jobs", "get", "file-job", "--json")
        self.assertEqual(json.loads(got.stdout)["rank_score"], 61)
        missing = self.run_cli("jobs", "get", "nope", "--json")
        self.assertNotEqual(missing.returncode, 0)

    def test_kv_cli_file_backend(self):
        target = ROOT / "company_research" / "phase3-test-kv.json"
        existed = target.exists()
        original = target.read_bytes() if existed else None

        def restore():
            if original is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(original)

        self.addCleanup(restore)
        put = self.run_cli("kv", "put", "company_research", "phase3-test-kv", "--value", '{"name": "FileCo"}', "--json")
        self.assertEqual(put.returncode, 0, put.stderr)
        got = self.run_cli("kv", "get", "company_research", "phase3-test-kv", "--json")
        self.assertEqual(json.loads(got.stdout)["value"], {"name": "FileCo"})
        listed = self.run_cli("kv", "list", "company_research", "--json")
        self.assertIn("phase3-test-kv", [r["key"] for r in json.loads(listed.stdout)["items"]])
        deleted = self.run_cli("kv", "delete", "company_research", "phase3-test-kv", "--json")
        self.assertTrue(json.loads(deleted.stdout)["deleted"])


class TransferRoundTripTests(ServerTestCase):
    def test_export_import_round_trip_migrates_more_than_100_jobs(self):
        root = self.dir / "repo"
        seen = {f"job-{i:03d}": entry(title=f"Job {i}", rank_score=i % 100) for i in range(150)}
        write_seen(root / "job_scraper" / "seen_jobs.json", seen)
        (root / "tracker").mkdir(parents=True, exist_ok=True)
        (root / "tracker" / "events.csv").write_text("date,id\n2026-12-01,job-000\n", encoding="utf-8")
        research = root / "company_research"
        research.mkdir(parents=True, exist_ok=True)
        (research / "acme.json").write_text(json.dumps({"name": "Acme"}), encoding="utf-8")

        archive1 = self.dir / "archive1"
        manifest = export_archive(root, archive1)
        self.assertEqual(manifest["counts"]["jobs"], 150)
        self.assertEqual(manifest["counts"]["kv"], 1)

        summary = import_archive(archive1, client=self.client())
        self.assertTrue(summary["applied"])
        self.assertEqual(summary["jobs_imported"], 150)
        self.assertEqual(summary["kv_imported"], 1)
        self.assertEqual(len(list(self.client().iter_all_jobs())), 150)
        self.assertEqual(self.client().get_kv("company_research", "acme")["value"], {"name": "Acme"})

        dry = import_archive(archive1, client=self.client(), dry_run=True)
        self.assertFalse(dry["applied"])

        archive2 = self.dir / "archive2"
        manifest2 = export_archive(self.dir / "empty", archive2, client=self.client())
        self.assertEqual(manifest2["counts"]["jobs"], 150, "API export paginates all jobs")

        other = MockRecordsServer()
        self.addCleanup(other.close)
        summary2 = import_archive(archive2, client=other.client())
        self.assertEqual(summary2["jobs_imported"], 150)
        rows = {row["key"]: row for row in other.client().iter_all_jobs()}
        self.assertEqual(len(rows), 150)
        self.assertEqual(rows["job-042"]["entry"]["title"], "Job 42")
        self.assertEqual(rows["job-042"]["entry"]["rank_score"], 42)


if __name__ == "__main__":
    unittest.main()
