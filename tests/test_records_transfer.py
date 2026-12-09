"""tools/records transfer: export/verify/import, backup status, and --compare."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from records.client import RecordsClient  # noqa: E402
from records.config import load_config  # noqa: E402
from records.transfer import (  # noqa: E402
    TransferError,
    compare_environments,
    export_archive,
    import_archive,
    verify_manifest,
)

RECORDS_CLI = ROOT / "tools" / "records.py"
SHA_A = "a" * 64
SHA_B = "b" * 64


def clean_env(extra=None):
    env = dict(os.environ)
    for name in ("RECORDS_URL", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "RECORDS_SINGLE_HEADER"):
        env.pop(name, None)
    env.update(extra or {})
    return env


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class MockHandler(BaseHTTPRequestHandler):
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

    def do_GET(self):
        mock = self.server.mock
        path = urlparse(self.path).path
        if getattr(mock, "minimal", False) and path in ("/api/events", "/api/jobs", "/api/roles", "/api/kv", "/api/backup-status"):
            return self._json(404, {"error": "not_found", "message": "not built yet"})
        if path == "/api/health":
            return self._json(200, {"ok": True, "schema_version": mock.schema_version})
        if path == "/api/backup-status":
            if mock.backup is None:
                return self._json(404, {"error": "not_found", "message": "no backup-status route"})
            return self._json(200, mock.backup)
        if path == "/api/files":
            return self._json(200, {"files": list(mock.files.values())})
        if path == "/api/events":
            return self._json(200, {"events": mock.events})
        if path == "/api/jobs":
            return self._json(200, {"jobs": mock.jobs})
        if path == "/api/roles":
            return self._json(200, {"roles": mock.roles})
        if path == "/api/kv":
            return self._json(200, {"kv": mock.kv})
        return self._json(404, {"error": "not_found", "message": f"no route for {path}"})


class MockRecordsServer:
    """A ThreadingHTTPServer speaking health/files/backup-status/collections."""

    def __init__(self, *, schema_version=1, files=None, events=None, jobs=None, roles=None, kv=None, backup="fresh"):
        self.schema_version = schema_version
        self.files = files or {}
        self.events = events or []
        self.jobs = jobs or []
        self.roles = roles or []
        self.kv = kv or []
        if backup == "fresh":
            completed = datetime.now(timezone.utc) - timedelta(hours=1)
            self.backup = {
                "last_backup": {"key": "backups/x.sql", "completed_at": completed.strftime("%Y-%m-%dT%H:%M:%SZ")},
                "stale": False,
                "age_hours": 1.0,
            }
        elif backup == "stale":
            completed = datetime.now(timezone.utc) - timedelta(hours=72)
            self.backup = {
                "last_backup": {"key": "backups/x.sql", "completed_at": completed.strftime("%Y-%m-%dT%H:%M:%SZ")},
                "stale": True,
                "age_hours": 72.0,
            }
        else:
            self.backup = backup  # None means the route 404s (older server)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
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

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def file_row(key, sha):
    return {"r2_key": key, "sha256": sha, "size": 3, "content_type": "application/pdf"}


class FileExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        (self.root / "tracker").mkdir()
        (self.root / "tracker" / "events.csv").write_text(
            "date,id,type,company\n2026-12-01,job-1,applied,Acme\n2026-12-02,job-1,interview,Acme\n",
            encoding="utf-8",
        )
        (self.root / "job_scraper").mkdir()
        (self.root / "job_scraper" / "seen_jobs.json").write_text(
            json.dumps({"jobs": {"acme_dev": {"title": "Dev", "company": "Acme"}}}),
            encoding="utf-8",
        )
        (self.root / "company_research").mkdir()
        (self.root / "company_research" / "acme.json").write_text(
            json.dumps({"name": "Acme", "notes": "hi"}), encoding="utf-8"
        )
        pack = self.root / "documents" / "applications" / "acme"
        pack.mkdir(parents=True)
        (pack / "cv.pdf").write_bytes(b"%PDF-bytes")
        self.out = Path(self.tmp.name) / "archive"

    def test_export_file_backend_writes_jsonl_and_manifest(self):
        manifest = export_archive(self.root, self.out)
        self.assertEqual(manifest["format_version"], 1)
        self.assertEqual(manifest["source"], "file")
        self.assertIn("exported_at", manifest)
        self.assertEqual(manifest["counts"], {"events": 2, "jobs": 1, "roles": 0, "kv": 1, "files": 1})

        events = read_jsonl(self.out / "events.jsonl")
        self.assertEqual(events[0]["company"], "Acme")
        self.assertEqual(events[1]["type"], "interview")

        jobs = read_jsonl(self.out / "jobs.jsonl")
        self.assertEqual(jobs[0]["title"], "Dev")
        self.assertEqual(jobs[0]["key"], "acme_dev")

        kv = read_jsonl(self.out / "kv.jsonl")
        self.assertEqual(kv, [{"key": "acme", "ns": "company_research", "value": {"name": "Acme", "notes": "hi"}}])

        files = read_jsonl(self.out / "files.jsonl")
        self.assertEqual(files[0]["r2_key"], "roles/acme/cv.pdf")
        self.assertEqual(files[0]["sha256"], sha256_hex(b"%PDF-bytes"))
        self.assertEqual(files[0]["git_path"], "documents/applications/acme/cv.pdf")

        on_disk = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk, manifest)
        for name in ("events", "jobs", "roles", "kv", "files"):
            filename = f"{name}.jsonl"
            self.assertEqual(manifest["sha256"][filename], sha256_hex((self.out / filename).read_bytes()), filename)

    def test_verify_and_import_valid_archive(self):
        manifest = export_archive(self.root, self.out)
        self.assertEqual(verify_manifest(self.out)["counts"], manifest["counts"])
        summary = import_archive(self.out, dry_run=True)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["counts"]["events"], 2)
        self.assertEqual(summary["counts"]["files"], 1)

    def test_tampered_jsonl_fails_verification_and_cli_import(self):
        export_archive(self.root, self.out)
        path = self.out / "events.jsonl"
        path.write_text(path.read_text(encoding="utf-8") + '{"tampered": true}\n', encoding="utf-8")
        with self.assertRaises(TransferError):
            verify_manifest(self.out)
        with self.assertRaises(TransferError):
            import_archive(self.out, dry_run=True)

        result = subprocess.run(
            [sys.executable, str(RECORDS_CLI), "import", "--from", str(self.out), "--dry-run"],
            cwd=str(ROOT),
            env=clean_env(),
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("sha256 mismatch", result.stderr)


class ApiExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "archive"

    def test_export_api_backend_writes_jsonl_and_manifest(self):
        server = MockRecordsServer(
            files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_A)},
            events=[{"seq": 1, "type": "applied"}],
            jobs=[{"key": "j1", "title": "Dev"}],
            roles=[{"id": "r1"}],
            kv=[{"ns": "company_research", "key": "acme", "value": {}}],
        )
        self.addCleanup(server.close)
        root = Path(self.tmp.name) / "empty-root"
        root.mkdir()
        manifest = export_archive(root, self.out, client=server.client())
        self.assertEqual(manifest["source"], "api")
        self.assertFalse(manifest["partial"])
        self.assertEqual(manifest["counts"], {"events": 1, "jobs": 1, "roles": 1, "kv": 1, "files": 1})
        self.assertEqual(read_jsonl(self.out / "files.jsonl")[0]["r2_key"], "roles/acme/cv.pdf")
        self.assertEqual(verify_manifest(self.out)["counts"], manifest["counts"])

    def test_export_api_treats_404_collections_as_empty_and_partial(self):
        server = MockRecordsServer(files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_A)}, backup=None)
        server.minimal = True  # collections and backup-status 404 like a pre-Phase-3 server
        self.addCleanup(server.close)

        manifest = export_archive(Path(self.tmp.name), self.out, client=server.client())
        self.assertTrue(manifest["partial"])
        self.assertFalse(manifest["available"]["events"])
        self.assertEqual(manifest["counts"]["events"], 0)
        self.assertEqual(manifest["counts"]["files"], 1)


class StatusCliTests(unittest.TestCase):
    def run_cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(RECORDS_CLI), *args],
            cwd=str(ROOT),
            env=clean_env(env),
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_status_fresh_backup_has_no_warning(self):
        server = MockRecordsServer(backup="fresh")
        self.addCleanup(server.close)
        result = self.run_cli("status", env={"RECORDS_URL": server.url})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("backup:", result.stdout)
        self.assertNotIn("WARNING", result.stdout + result.stderr)

        as_json = self.run_cli("status", "--json", env={"RECORDS_URL": server.url})
        data = json.loads(as_json.stdout)
        self.assertFalse(data["backup"]["stale"])

    def test_status_stale_backup_prints_warning(self):
        server = MockRecordsServer(backup="stale")
        self.addCleanup(server.close)
        result = self.run_cli("status", env={"RECORDS_URL": server.url})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARNING", result.stdout + result.stderr)
        self.assertIn("stale", result.stdout + result.stderr)

    def test_status_without_backup_route_is_clean(self):
        server = MockRecordsServer(backup=None)
        self.addCleanup(server.close)
        result = self.run_cli("status", "--json", env={"RECORDS_URL": server.url})
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertNotIn("backup", data)

    def test_status_compare_matching_exits_zero(self):
        primary = MockRecordsServer(files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_A)}, events=[{"seq": 1}])
        other = MockRecordsServer(files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_A)}, events=[{"seq": 1}])
        self.addCleanup(primary.close)
        self.addCleanup(other.close)
        result = self.run_cli("status", "--compare", other.url, env={"RECORDS_URL": primary.url})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("match", result.stdout)

        as_json = self.run_cli("status", "--compare", other.url, "--json", env={"RECORDS_URL": primary.url})
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        self.assertTrue(json.loads(as_json.stdout)["compare"]["match"])

    def test_status_compare_mismatched_digest_exits_one(self):
        primary = MockRecordsServer(files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_A)})
        other = MockRecordsServer(files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_B)})
        self.addCleanup(primary.close)
        self.addCleanup(other.close)
        result = self.run_cli("status", "--compare", other.url, env={"RECORDS_URL": primary.url})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("mismatch", result.stdout)

    def test_status_compare_mismatched_count_exits_one(self):
        primary = MockRecordsServer(files={"roles/acme/cv.pdf": file_row("roles/acme/cv.pdf", SHA_A)})
        other = MockRecordsServer(files={})
        self.addCleanup(primary.close)
        self.addCleanup(other.close)
        comparison = compare_environments(primary.client(), other.client())
        self.assertFalse(comparison["match"])
        self.assertTrue(any("files" in diff for diff in comparison["diffs"]))

    def test_status_compare_requires_records_url(self):
        server = MockRecordsServer()
        self.addCleanup(server.close)
        result = self.run_cli("status", "--compare", server.url)
        self.assertEqual(result.returncode, 1)
        self.assertIn("RECORDS_URL", result.stderr)


class CliExportImportTests(unittest.TestCase):
    def test_import_dry_run_json_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            (root / "tracker").mkdir(parents=True)
            (root / "tracker" / "events.csv").write_text("date,id\n2026-12-01,j1\n", encoding="utf-8")
            archive = Path(tmp) / "archive"
            export_archive(root, archive)
            result = subprocess.run(
                [sys.executable, str(RECORDS_CLI), "import", "--from", str(archive), "--dry-run", "--json"],
                cwd=str(ROOT),
                env=clean_env(),
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["counts"]["events"], 1)


if __name__ == "__main__":
    unittest.main()
