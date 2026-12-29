"""The state tools write only a .json file inside the repo's job_scraper/.

.claude/settings.json pre-approves rank_state.py and job_key.py with any
arguments, so where `--state` and `--audit --migrate` may write is part of that
permission. Every case runs the real CLI, from a copy inside a temp repo.
"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._state_repo import make_state_repo

TODAY = "2026-09-03"
SCORES = {"technical": 80, "experience": 80, "behavioral": 80, "career": 80}
DRIFTED, CURRENT = "mrsk_sfarende", "maersk_sofarende"


def link_directory(link, target):
    """A directory symlink, or a junction on Windows, which needs no extra rights."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class StateWriteTarget(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        self.root = make_state_repo(self.tmp / "repo")
        self.elsewhere = self.tmp / "elsewhere"
        self.elsewhere.mkdir()
        self.state = self.root / "job_scraper" / "seen_jobs.json"

    def write_jobs(self, path):
        """One job that apply can score, sweep can expire and --migrate can re-key."""
        path.write_text(json.dumps({"seen": {DRIFTED: {
            "company": "Mærsk", "title": "Søfarende", "url": "https://example.com/job",
            "status": "ranked", "deadline": "2026-09-01",
        }}}, ensure_ascii=False), encoding="utf-8")
        return path

    def results(self):
        path = self.tmp / "results.json"
        path.write_text(json.dumps([{"key": DRIFTED, "status": "scored", "scores": SCORES}]), encoding="utf-8")
        return str(path)

    def run_tool(self, name, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(self.root / "tools" / name), *map(str, args)],
            cwd=cwd or self.root, capture_output=True, text=True, encoding="utf-8",
        )

    def writes_to(self, path):
        """Every command that writes to the state file it is given."""
        return {
            "apply": ("rank_state.py", "apply", "--state", path, "--results", self.results(), "--today", TODAY),
            "sweep": ("rank_state.py", "sweep", "--write", "--state", path, "--today", TODAY),
            "migrate": ("job_key.py", "--audit", path, "--migrate"),
        }

    def assert_refused(self, given, target, reason="inside this repo's job_scraper/"):
        """Each writing command given `given` exits 2 and leaves `target` and its folder alone."""
        before, listing = target.read_bytes(), sorted(os.listdir(target.parent))
        for command, argv in self.writes_to(given).items():
            with self.subTest(command=command, path=str(given)):
                target.write_bytes(before)  # each command is judged on its own
                proc = self.run_tool(*argv)
                self.assertEqual(target.read_bytes(), before, "the file must be byte-identical")
                self.assertEqual(sorted(os.listdir(target.parent)), listing, "no backup or temp file")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn(reason, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(proc.stdout, "")

    def test_a_path_outside_job_scraper_is_refused(self):
        outside = self.write_jobs(self.elsewhere / "seen_jobs.json")
        self.assert_refused(outside, outside)
        in_repo = self.write_jobs(self.root / "seen_jobs.json")
        self.assert_refused("seen_jobs.json", in_repo)

    def test_parent_segments_do_not_lead_out(self):
        outside = self.write_jobs(self.elsewhere / "seen_jobs.json")
        self.assert_refused("job_scraper/../../elsewhere/seen_jobs.json", outside)

    def test_a_sibling_folder_with_the_same_prefix_is_refused(self):
        sibling = self.root / "job_scraper_old"
        sibling.mkdir()
        self.assert_refused(sibling / "seen_jobs.json", self.write_jobs(sibling / "seen_jobs.json"))

    def test_another_suffix_is_refused(self):
        notes = self.write_jobs(self.root / "job_scraper" / "notes.txt")
        self.assert_refused(notes, notes, reason="must name a .json file")

    def test_a_symlinked_file_is_refused(self):
        outside = self.write_jobs(self.elsewhere / "seen_jobs.json")
        try:
            self.state.symlink_to(outside)
        except OSError as exc:  # Windows without Developer Mode or admin rights (WinError 1314)
            self.skipTest(f"cannot create symlinks here: {exc}")
        self.assert_refused(self.state, outside, reason="must not be a symlink")
        self.assertTrue(self.state.is_symlink(), "the link itself is not replaced either")

    def test_a_linked_folder_leading_outside_is_refused(self):
        outside = self.write_jobs(self.elsewhere / "seen_jobs.json")
        link_directory(self.root / "job_scraper" / "linked", self.elsewhere)
        self.assert_refused("job_scraper/linked/seen_jobs.json", outside)

    def test_a_link_loop_is_refused_without_a_traceback(self):
        loop = self.root / "job_scraper" / "loop"
        try:
            loop.symlink_to("loop")
        except OSError as exc:  # Windows without Developer Mode or admin rights (WinError 1314)
            self.skipTest(f"cannot create symlinks here: {exc}")
        for command, argv in self.writes_to("job_scraper/loop/seen_jobs.json").items():
            with self.subTest(command=command):
                proc = self.run_tool(*argv)
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("Traceback", proc.stderr)

    def occupy_backup_names(self, occupy):
        """Take every backup name --migrate could pick in the next minute."""
        start = datetime.now()
        for second in range(60):
            stamp = start + timedelta(seconds=second)
            occupy(self.state.with_name(f"{self.state.name}.bak-{stamp:%Y%m%d-%H%M%S}"))

    def assert_migrate_stops_at_the_backup(self):
        before = self.state.read_bytes()
        proc = self.run_tool("job_key.py", "--audit", "--migrate")
        self.assertEqual(self.state.read_bytes(), before, "no rewrite without a backup")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("already exists", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_the_backup_does_not_follow_a_link(self):
        self.write_jobs(self.state)
        outside = self.elsewhere / "absent.txt"
        try:
            self.occupy_backup_names(lambda path: path.is_symlink() or path.symlink_to(outside))
        except OSError as exc:  # Windows without Developer Mode or admin rights (WinError 1314)
            self.skipTest(f"cannot create symlinks here: {exc}")
        self.assert_migrate_stops_at_the_backup()
        self.assertFalse(outside.exists(), "a dangling link is not written through either")

    def test_the_backup_does_not_replace_a_file(self):
        self.write_jobs(self.state)
        names = []
        self.occupy_backup_names(lambda path: (names.append(path), path.write_text("keep", encoding="utf-8")))
        self.assert_migrate_stops_at_the_backup()
        self.assertEqual({name.read_text(encoding="utf-8") for name in names}, {"keep"})

    def test_read_only_use_takes_any_path(self):
        outside = self.write_jobs(self.elsewhere / "seen_jobs.json")
        before = outside.read_bytes()
        for argv in (
            ("rank_state.py", "candidates", "--state", outside),
            ("rank_state.py", "sweep", "--state", outside, "--today", TODAY),
            ("rank_state.py", "apply", "--dry-run", "--state", outside, "--results", self.results()),
            ("job_key.py", "--audit", outside),
        ):
            with self.subTest(argv=argv[:3]):
                proc = self.run_tool(*argv)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(outside.read_bytes(), before)

    def assert_default_path_is_written(self, cwd):
        self.write_jobs(self.state)
        proc = self.run_tool("rank_state.py", "sweep", "--write", "--today", TODAY, cwd=cwd)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.stored()[DRIFTED]["status"], "expired")

        self.write_jobs(self.state)
        proc = self.run_tool("rank_state.py", "apply", "--results", self.results(), "--today", "2026-08-20", cwd=cwd)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.stored()[DRIFTED]["rank_score"], 80)

        proc = self.run_tool("job_key.py", "--audit", "--migrate", cwd=cwd)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(list(self.stored()), [CURRENT])
        self.assertEqual(len(list(self.state.parent.glob("seen_jobs.json.bak-*"))), 1)

    def stored(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["seen"]

    def test_the_default_path_works_from_the_repo_root(self):
        self.assert_default_path_is_written(self.root)

    def test_the_default_path_works_from_another_directory(self):
        self.assert_default_path_is_written(self.elsewhere)

    def test_the_documented_path_can_be_spelled_out(self):
        for command, argv in self.writes_to("job_scraper/seen_jobs.json").items():
            with self.subTest(command=command):
                self.write_jobs(self.state)
                before = self.state.read_bytes()
                proc = self.run_tool(*argv)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotEqual(self.state.read_bytes(), before)

    def test_a_job_scraper_folder_kept_elsewhere_still_works(self):
        # Someone who keeps the history in a synced folder links job_scraper/ itself.
        shutil.rmtree(self.root / "job_scraper")
        link_directory(self.root / "job_scraper", self.elsewhere)
        self.assert_default_path_is_written(self.root)


if __name__ == "__main__":
    unittest.main()
