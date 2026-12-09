"""tools/records: config, file mapping, the HTTP client, publish, watch and the CLI."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from records.client import RecordsClient, RecordsError  # noqa: E402
from records.config import (  # noqa: E402
    ConfigError,
    auth_headers,
    is_api_enabled,
    load_config,
    redact_secrets,
)
from records.files_sync import (  # noqa: E402
    classify_repo_path,
    publish_all,
    publish_changed,
    publish_paths,
    resolve_source_sha256,
    sha256_bytes,
    sha256_file,
)
from records.watch import watch_docs  # noqa: E402

RECORDS_CLI = ROOT / "tools" / "records.py"


def clean_env(extra=None):
    env = dict(os.environ)
    for name in ("RECORDS_URL", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "RECORDS_SINGLE_HEADER"):
        env.pop(name, None)
    env.update(extra or {})
    return env


class ConfigTests(unittest.TestCase):
    def test_missing_url_is_disabled(self):
        self.assertFalse(is_api_enabled({}))
        self.assertIsNone(load_config({}))
        self.assertIsNone(load_config({"RECORDS_URL": "   "}))

    def test_invalid_scheme_is_an_error(self):
        with self.assertRaises(ConfigError):
            load_config({"RECORDS_URL": "ftp://records.example.com"})

    def test_url_is_stripped_of_trailing_slash(self):
        config = load_config({"RECORDS_URL": "https://records.example.com/"})
        self.assertEqual(config.url, "https://records.example.com")

    def test_partial_credentials_name_only_the_missing_variable(self):
        with self.assertRaises(ConfigError) as raised:
            load_config({"RECORDS_URL": "https://x.example", "CF_ACCESS_CLIENT_ID": "super-secret-id"})
        message = str(raised.exception)
        self.assertIn("CF_ACCESS_CLIENT_SECRET", message)
        self.assertNotIn("super-secret-id", message)

        with self.assertRaises(ConfigError) as raised:
            load_config({"RECORDS_URL": "https://x.example", "CF_ACCESS_CLIENT_SECRET": "super-secret-value"})
        message = str(raised.exception)
        self.assertIn("CF_ACCESS_CLIENT_ID", message)
        self.assertNotIn("super-secret-value", message)

    def test_two_header_auth(self):
        config = load_config(
            {"RECORDS_URL": "https://x.example", "CF_ACCESS_CLIENT_ID": "id-1", "CF_ACCESS_CLIENT_SECRET": "sec-1"}
        )
        self.assertEqual(
            auth_headers(config), {"CF-Access-Client-Id": "id-1", "CF-Access-Client-Secret": "sec-1"}
        )

    def test_single_header_auth_is_compact_lowercase_json(self):
        config = load_config(
            {
                "RECORDS_URL": "https://x.example",
                "CF_ACCESS_CLIENT_ID": "id-1",
                "CF_ACCESS_CLIENT_SECRET": "sec-1",
                "RECORDS_SINGLE_HEADER": "YES",
            }
        )
        self.assertTrue(config.single_header)
        self.assertEqual(
            auth_headers(config),
            {"Authorization": '{"cf-access-client-id":"id-1","cf-access-client-secret":"sec-1"}'},
        )

    def test_no_credentials_is_proxy_mode(self):
        config = load_config({"RECORDS_URL": "https://x.example"})
        self.assertEqual(auth_headers(config), {})
        self.assertIsNone(config.client_id)

    def test_redact_secrets(self):
        config = load_config(
            {"RECORDS_URL": "https://x.example", "CF_ACCESS_CLIENT_ID": "id-1", "CF_ACCESS_CLIENT_SECRET": "sec-1"}
        )
        text = redact_secrets("id-1 and sec-1", config)
        self.assertNotIn("id-1", text)
        self.assertNotIn("sec-1", text)


class FilesSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pack = self.root / "documents" / "applications" / "acme"
        self.pack.mkdir(parents=True)

    def write(self, rel, data=b"x"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_pack_files_map_to_role_keys(self):
        pdf = self.write("documents/applications/acme/cv.pdf", b"%PDF")
        spec = classify_repo_path(self.root, pdf)
        self.assertEqual(spec.r2_key, "roles/acme/cv.pdf")
        self.assertEqual(spec.owner_kind, "role")
        self.assertEqual(spec.owner_id, "acme")
        self.assertEqual(spec.doc, "cv.pdf")
        self.assertEqual(spec.content_type, "application/pdf")
        self.assertEqual(spec.git_path, "documents/applications/acme/cv.pdf")
        self.assertNotIn("\\", spec.git_path)

    def test_latex_junk_and_sources_are_excluded(self):
        for name in ("cv.tex", "cv.aux", "cv.log", "cv.out", "cv.synctex.gz", "cv.fls", "cv.toc"):
            path = self.write(f"documents/applications/acme/{name}")
            self.assertIsNone(classify_repo_path(self.root, path), name)

    def test_upskill_reports_map_to_global(self):
        notes = self.write("upskill/notes-2026.md", b"# notes")
        self.assertIsNone(classify_repo_path(self.root, notes), "plain upskill notes stay local")
        report = self.write("upskill/report-2026-01.md", b"# report")
        spec = classify_repo_path(self.root, report)
        self.assertEqual(spec.r2_key, "global/reports/report-2026-01.md")
        self.assertEqual(spec.owner_kind, "global")
        self.assertEqual(spec.owner_id, "reports")
        self.assertEqual(spec.doc, "reports/report-2026-01.md")
        self.assertEqual(spec.kind, "report")

    def test_source_sha256_matches_the_sibling_tex(self):
        tex = self.write("documents/applications/acme/cv.tex", b"\\documentclass{article}")
        pdf = self.write("documents/applications/acme/cv.pdf", b"%PDF")
        spec = classify_repo_path(self.root, pdf)
        self.assertEqual(resolve_source_sha256(self.root, spec, "content"), sha256_file(tex))

    def test_source_sha256_strips_page_and_preview_suffixes(self):
        tex = self.write("documents/applications/acme/cv.tex", b"source")
        for name in ("cv_page1.png", "cv_preview.html"):
            path = self.write(f"documents/applications/acme/{name}", b"render")
            spec = classify_repo_path(self.root, path)
            self.assertEqual(resolve_source_sha256(self.root, spec, "content"), sha256_bytes(b"source"), name)

    def test_source_sha256_heuristics_and_single_tex(self):
        cv_tex = self.write("documents/applications/acme/cv.tex", b"cv source")
        cover_tex = self.write("documents/applications/acme/cover_letter.tex", b"cover source")
        image = self.write("documents/applications/acme/Jane_cv_variant.png", b"png")
        cover = self.write("documents/applications/acme/cover_letter_preview.html", b"html")
        self.assertEqual(resolve_source_sha256(self.root, classify_repo_path(self.root, image), "c"), sha256_file(cv_tex))
        self.assertEqual(resolve_source_sha256(self.root, classify_repo_path(self.root, cover), "c"), sha256_file(cover_tex))

        lonely = self.root / "documents" / "applications" / "other"
        lonely.mkdir(parents=True)
        (lonely / "only.tex").write_bytes(b"only")
        resume = lonely / "resume.pdf"
        resume.write_bytes(b"%PDF")
        self.assertEqual(
            resolve_source_sha256(self.root, classify_repo_path(self.root, resume), "c"),
            sha256_bytes(b"only"),
        )

    def test_no_source_tex_returns_the_content_hash(self):
        pdf = self.write("documents/applications/acme/cv.pdf", b"%PDF")
        self.assertEqual(
            resolve_source_sha256(self.root, classify_repo_path(self.root, pdf), "content-hash"),
            "content-hash",
        )


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the test output quiet
        return

    def _reply(self, status, body=b"", headers=None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _dispatch(self):
        mock = self.server.mock
        parsed = urlparse(self.path)
        mock.requests.append((self.command, self.path, dict(self.headers)))
        if mock.fail is not None:
            status, payload = mock.fail
            return self._reply(status, payload.encode("utf-8"), {"Content-Type": "application/json"})
        path = parsed.path
        if path == "/api/health":
            return self._reply(200, json.dumps({"ok": True}).encode(), {"Content-Type": "application/json"})
        if path == "/api/files":
            rows = list(mock.files.values())
            return self._reply(200, json.dumps({"files": rows}).encode(), {"Content-Type": "application/json"})
        if path.startswith("/api/files/"):
            key = unquote(path[len("/api/files/"):])
            if self.command == "PUT":
                body = self._read_body()
                row = {
                    "r2_key": key,
                    "sha256": self.headers.get("x-content-sha256", ""),
                    "source_sha256": self.headers.get("x-source-sha256", ""),
                    "git_path": self.headers.get("x-git-path", ""),
                    "content_type": self.headers.get("Content-Type", ""),
                    "size": len(body),
                }
                mock.files[key] = row
                mock.contents[key] = body
                mock.puts.append((key, body, row))
                return self._reply(
                    200,
                    json.dumps({"ok": True, "skipped": False, "r2_key": key}).encode(),
                    {"Content-Type": "application/json"},
                )
            if self.command == "GET":
                row = mock.files.get(key)
                if row is None:
                    return self._reply(404, b'{"error":"not_found"}', {"Content-Type": "application/json"})
                etag = f'"{row["sha256"]}"'
                if self.headers.get("If-None-Match") == etag:
                    return self._reply(304, b"", {"ETag": etag})
                return self._reply(
                    200, mock.contents.get(key, b""), {"ETag": etag, "Content-Type": row["content_type"]}
                )
            if self.command == "DELETE":
                existed = mock.files.pop(key, None) is not None
                mock.contents.pop(key, None)
                return self._reply(
                    200,
                    json.dumps({"ok": True, "deleted": existed, "r2_key": key}).encode(),
                    {"Content-Type": "application/json"},
                )
        return self._reply(404, b'{"error":"not_found"}', {"Content-Type": "application/json"})

    do_GET = _dispatch
    do_PUT = _dispatch
    do_DELETE = _dispatch


class MockRecordsServer:
    """A real ThreadingHTTPServer that speaks just enough of /api/files."""

    def __init__(self):
        self.files = {}
        self.contents = {}
        self.puts = []
        self.requests = []
        self.fail = None
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.mock = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class ClientIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.server = MockRecordsServer()
        self.addCleanup(self.server.close)

    def client(self, **extra):
        env = {"RECORDS_URL": self.server.url}
        env.update(extra)
        return RecordsClient(load_config(env))

    def test_health(self):
        self.assertEqual(self.client().health(), {"ok": True})

    def test_put_list_get_and_delete_round_trip(self):
        client = self.client()
        data = bytes([0x25, 0x50, 0x44, 0x46, 0x00, 0xFF])
        response = client.put_file(
            "roles/acme/cv.pdf",
            data,
            "application/pdf",
            source_sha256="a" * 64,
            git_path="documents/applications/acme/cv.pdf",
        )
        self.assertTrue(response["ok"])
        self.assertEqual(self.server.contents["roles/acme/cv.pdf"], data)

        rows = client.list_files()
        self.assertEqual([row["r2_key"] for row in rows], ["roles/acme/cv.pdf"])
        rows = client.list_files(owner_kind="role", owner_id="acme")
        self.assertEqual(len(rows), 1)
        self.assertIn("owner_kind=role", self.server.requests[-1][1])

        status, headers, body = client.get_file("roles/acme/cv.pdf")
        self.assertEqual(status, 200)
        self.assertEqual(body, data)
        etag = headers.get("ETag")

        status, _, body = client.get_file("roles/acme/cv.pdf", if_none_match=etag)
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")

        deleted = client.delete_file("roles/acme/cv.pdf")
        self.assertTrue(deleted["deleted"])
        self.assertNotIn("roles/acme/cv.pdf", self.server.files)

    def test_error_payload_is_redacted_and_kept(self):
        client = self.client(CF_ACCESS_CLIENT_ID="client-secret-id", CF_ACCESS_CLIENT_SECRET="client-secret-value")
        self.server.fail = (
            500,
            json.dumps(
                {"error": "boom", "message": "failed for client-secret-id / client-secret-value"}
            ),
        )
        with self.assertRaises(RecordsError) as raised:
            client.health()
        error = raised.exception
        self.assertEqual(error.status, 500)
        self.assertEqual(error.error, "boom")
        self.assertEqual(error.payload["error"], "boom")
        self.assertNotIn("client-secret-id", str(error))
        self.assertNotIn("client-secret-value", str(error))

    def test_unreachable_server_is_a_clear_records_error(self):
        config = load_config({"RECORDS_URL": "http://127.0.0.1:1"})
        with self.assertRaises(RecordsError) as raised:
            RecordsClient(config).health()
        self.assertIn("Could not reach the records API", str(raised.exception))


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.server = MockRecordsServer()
        self.addCleanup(self.server.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.client = RecordsClient(load_config({"RECORDS_URL": self.server.url}))

    def write(self, rel, data=b"x"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_publish_all_skips_an_unchanged_hash_without_a_put(self):
        self.write("documents/applications/acme/cv.pdf", b"%PDF same")
        spec = classify_repo_path(self.root, self.root / "documents/applications/acme/cv.pdf")
        content_sha = sha256_file(spec.path)
        self.server.files[spec.r2_key] = {
            "r2_key": spec.r2_key,
            "sha256": content_sha,
            "source_sha256": content_sha,
            "git_path": spec.git_path,
            "content_type": spec.content_type,
        }

        summary = publish_all(self.root, self.client)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["uploaded"], 0)
        self.assertEqual(self.server.puts, [])
        # list_files ran once, up front.
        self.assertEqual(sum(1 for method, path, _ in self.server.requests if path == "/api/files"), 1)

    def test_publish_changed_reads_the_commit(self):
        env = dict(os.environ)
        self.write("documents/applications/acme/notes.md", b"# notes")
        run = lambda *args: subprocess.run(args, cwd=self.root, check=True, capture_output=True, env=env)
        run("git", "init", "-q")
        run("git", "add", "-A")
        run("git", "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-q", "-m", "init")

        summary = publish_changed(self.root, self.client, rev="HEAD")
        self.assertEqual(summary["uploaded"], 1)
        self.assertEqual([key for key, _, _ in self.server.puts], ["roles/acme/notes.md"])

    def test_publish_paths_expands_directories(self):
        self.write("documents/applications/acme/cv.pdf", b"%PDF dir")
        self.write("documents/applications/acme/cv.tex", b"source")
        self.write("documents/applications/acme/notes.md", b"# notes")
        summary = publish_paths(self.root, ["documents/applications/acme"], self.client)
        self.assertEqual(summary["uploaded"], 2)
        self.assertEqual(summary["ignored"], 1)
        self.assertEqual(
            [key for key, _, _ in self.server.puts],
            ["roles/acme/cv.pdf", "roles/acme/notes.md"],
        )


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.server = MockRecordsServer()
        self.addCleanup(self.server.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pack = self.root / "documents" / "applications" / "acme"
        self.pack.mkdir(parents=True)

    def test_once_builds_changed_tex_and_publishes_the_result(self):
        tex = self.pack / "cv.tex"
        tex.write_text("\\documentclass{article}", encoding="utf-8")
        pdf = self.pack / "cv.pdf"
        pdf.write_bytes(b"%PDF old")
        built = []

        def build(tex_paths):
            built.extend(tex_paths)
            pdf.write_bytes(b"%PDF rebuilt and longer")

        client = RecordsClient(load_config({"RECORDS_URL": self.server.url}))
        logs = []
        watch_docs(self.root, client=client, once=True, build_fn=build, log=logs.append, sleep_fn=lambda _: None)

        self.assertEqual(built, [tex])
        self.assertEqual([key for key, _, _ in self.server.puts], ["roles/acme/cv.pdf"])
        self.assertEqual(self.server.contents["roles/acme/cv.pdf"], b"%PDF rebuilt and longer")

    def test_default_build_logs_when_build_pdf_is_absent(self):
        (self.pack / "cv.tex").write_text("x", encoding="utf-8")
        logs = []
        watch_docs(self.root, once=True, log=logs.append, sleep_fn=lambda _: None)
        self.assertTrue(any("build_pdf.py" in line for line in logs), logs)

    def test_keyboard_interrupt_stops_cleanly(self):
        (self.pack / "cv.tex").write_text("x", encoding="utf-8")
        logs = []

        def interrupt(_seconds):
            raise KeyboardInterrupt

        watch_docs(
            self.root,
            once=False,
            build_fn=lambda _tex: None,
            log=logs.append,
            sleep_fn=interrupt,
        )
        self.assertIn("watch stopped", logs)


class CliTests(unittest.TestCase):
    def run_cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(RECORDS_CLI), *args],
            cwd=str(ROOT),
            env=env or clean_env(),
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_status_file_backend(self):
        result = self.run_cli("status", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["backend"], "file")
        self.assertIn("tracker_events_exists", data)
        self.assertIn("seen_jobs_exists", data)

    def test_publish_without_url_is_a_no_op(self):
        result = self.run_cli("publish", "--changed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RECORDS_URL not set", result.stdout)

    def test_publish_require_api_fails_without_url(self):
        result = self.run_cli("publish", "--changed", "--require-api")
        self.assertNotEqual(result.returncode, 0)

    def test_status_api_backend(self):
        server = MockRecordsServer()
        self.addCleanup(server.close)
        result = self.run_cli("status", "--json", env=clean_env({"RECORDS_URL": server.url}))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["backend"], "api")
        self.assertEqual(data["files_count"], 0)
        self.assertEqual(data["health"], {"ok": True})


class PostCommitHookTests(unittest.TestCase):
    def setUp(self):
        self.hook = ROOT / ".githooks" / "post-commit"

    def test_hook_exists_with_lf_endings(self):
        self.assertTrue(self.hook.is_file())
        raw = self.hook.read_bytes()
        self.assertNotIn(b"\r\n", raw, "git hooks must keep LF line endings")
        text = raw.decode("utf-8")
        self.assertTrue(text.startswith("#!/bin/sh"))
        self.assertIn("RECORDS_URL", text)
        self.assertIn("publish --changed", text)
        self.assertTrue(text.rstrip().endswith("exit 0"), "the hook must never block a commit")

    def test_hook_syntax(self):
        sys.path.insert(0, str(ROOT))
        from tests._bash import find_bash

        bash = find_bash()
        if not bash:
            self.skipTest("no usable bash on this machine")
        result = subprocess.run([bash, "-n", str(self.hook)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hook_exits_zero_without_records_url(self):
        sys.path.insert(0, str(ROOT))
        from tests._bash import find_bash

        bash = find_bash()
        if not bash:
            self.skipTest("no usable bash on this machine")
        result = subprocess.run(
            [bash, str(self.hook)],
            cwd=str(ROOT),
            env=clean_env(),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
