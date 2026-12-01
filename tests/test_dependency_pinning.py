"""Dependency declarations have one owner: this fork or the upstream template.

Guards the invariants that dependency drift broke here: the mise binary version was pinned in two workflows
while session setup read a third file that never contained it, and Renovate tracked commitizen in a workflow
the upstream template owns.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

UPSTREAM_OWNED = (
    ".github/workflows/ci.yml",
    ".github/workflows/pr-title.yml",
    ".github/workflows/release.yml",
    ".github/workflows/upstream-watch.yml",
    ".cz.toml",
)

MISE_CONSUMERS = (
    ".github/workflows/dashboard-ci.yml",
    ".github/actions/dashboard/action.yml",
    "scripts/session-setup.sh",
)


def _text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class SingleSourceOfTruthTests(unittest.TestCase):
    def test_mise_version_is_declared_once(self):
        lines = [line for line in _text(".mise-version").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, ".mise-version must hold a single version line")
        self.assertRegex(lines[0], r"^\d{4}\.\d+\.\d+$")

    def test_every_mise_consumer_reads_the_version_file(self):
        for rel in MISE_CONSUMERS:
            with self.subTest(rel=rel):
                self.assertIn(".mise-version", _text(rel))

        # A version in a workflow or the composite action is a second declaration, not a reference.
        for rel in MISE_CONSUMERS[:2]:
            with self.subTest(rel=rel):
                self.assertNotRegex(
                    _text(rel),
                    r"(?m)^\s*version:\s*\d{4}\.\d+\.\d+\s*$",
                    "the mise binary version must not be duplicated in a workflow",
                )

        self.assertNotIn(
            "deploy-dashboard.yml",
            _text("scripts/session-setup.sh"),
            "session setup must not dig the version out of a workflow",
        )

    def test_python_version_is_read_from_its_version_file(self):
        self.assertIn("python-version-file: .python-version", _text(".github/workflows/pages.yml"))

    def test_renovate_only_owns_fork_files(self):
        cfg = json.loads(_text("renovate.json"))
        self.assertTrue(set(UPSTREAM_OWNED).issubset(set(cfg["ignorePaths"])))

        managers = cfg["customManagers"]
        self.assertFalse(
            any("commitizen" in json.dumps(manager) for manager in managers),
            "commitizen lives in upstream-owned workflows; Renovate must not track it",
        )
        mise_managers = [m for m in managers if ".mise-version" in json.dumps(m)]
        self.assertEqual(len(mise_managers), 1)
        self.assertIn("jdx/mise", json.dumps(mise_managers[0]))


class PinConsistencyTests(unittest.TestCase):
    def test_compiled_pins_match_direct_declarations(self):
        for kind in ("ci", "uv"):
            direct = dict(
                re.findall(r"(?m)^([A-Za-z0-9_.-]+)==(\S+)$", _text(f"requirements-{kind}.in"))
            )
            compiled = dict(
                re.findall(r"(?m)^([A-Za-z0-9_.-]+)==(\S+)", _text(f"requirements-{kind}.txt"))
            )
            self.assertTrue(direct)
            for package, version in direct.items():
                with self.subTest(kind=kind, package=package):
                    self.assertEqual(compiled.get(package), version)

    def test_wrangler_pin_matches_lockfile(self):
        package = json.loads(_text("app/package.json"))
        lock = json.loads(_text("app/package-lock.json"))
        self.assertEqual(
            lock["packages"][""]["devDependencies"]["wrangler"],
            package["devDependencies"]["wrangler"],
        )


if __name__ == "__main__":
    unittest.main()
