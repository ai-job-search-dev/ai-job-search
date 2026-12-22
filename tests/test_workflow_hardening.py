"""Pin the workflow settings zizmor checks, without needing zizmor or PyYAML.

- Every `actions/checkout` sets `persist-credentials: false`. Otherwise the job
  token stays in `.git/config` for every later step, including the CLI code a
  pull request brings (`artipacked`).
- A value a pull request controls never appears expanded inside a `run:`
  script (`template-injection`): `matrix.tool`, which `cli-checks` discovers
  from directory names, and the PR title, which `pr-title` checks.
- The portal CLI matrix waits for the security guard and installs without
  running lifecycle scripts.
- Every job sets `timeout-minutes`; GitHub's default lets a hung one run for 6 hours.
"""
import re
import unittest
from pathlib import Path

UNTRUSTED = ("${{ matrix.tool }}", "${{ github.event.pull_request.title }}")
WORKFLOW_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"
WORKFLOWS = sorted(WORKFLOW_DIR.glob("*.yml"))


def indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def key_indent(line: str) -> int:
    """Column of a step's keys: two past the dash on a `- key:` line."""
    return indent(line) + (2 if line.lstrip().startswith("- ") else 0)


class WorkflowHardeningTests(unittest.TestCase):
    def test_workflows_found(self):
        self.assertTrue(WORKFLOWS)

    def test_every_checkout_drops_its_credentials(self):
        for path in WORKFLOWS:
            lines = path.read_text(encoding="utf-8").splitlines()
            for i, line in enumerate(lines):
                if "uses: actions/checkout@" not in line:
                    continue
                keys = key_indent(line)
                block = []
                for following in lines[i + 1 :]:
                    if following.strip() and indent(following) < keys:
                        break
                    block.append(following.strip())
                with self.subTest(workflow=path.name, line=i + 1):
                    self.assertIn("persist-credentials: false", block)

    def test_every_job_sets_a_timeout(self):
        for path in WORKFLOWS:
            _, _, jobs = path.read_text(encoding="utf-8").partition("\njobs:\n")
            blocks = re.split(r"^  (?=[\w-]+:$)", jobs, flags=re.MULTILINE)[1:]
            self.assertTrue(blocks, f"no jobs found in {path.name}")
            for block in blocks:
                with self.subTest(workflow=path.name, job=block.partition(":")[0]):
                    self.assertRegex(block, r"(?m)^    timeout-minutes: \d+$")

    def test_pull_request_values_stay_out_of_run_scripts(self):
        for path in WORKFLOWS:
            lines = path.read_text(encoding="utf-8").splitlines()
            run_keys = None  # indent of the active `run:` key, None outside one
            for i, line in enumerate(lines, 1):
                if run_keys is not None and line.strip() and indent(line) <= run_keys:
                    run_keys = None
                stripped = line.strip()
                if run_keys is None and stripped.startswith(("run:", "- run:")):
                    run_keys = key_indent(line)
                    script = stripped.split("run:", 1)[1]
                else:
                    script = line if run_keys is not None else ""
                for value in UNTRUSTED:
                    with self.subTest(workflow=path.name, line=i, value=value):
                        self.assertNotIn(value, script)

    def test_cli_install_waits_for_guards_and_disables_lifecycle_scripts(self):
        workflow = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")
        _, header, remainder = workflow.partition("\n  cli-checks:\n")
        self.assertTrue(header, "cli-checks job is missing")
        job = []
        for line in remainder.splitlines():
            if line.strip() and indent(line) <= 2:
                break
            job.append(line)

        with self.subTest(requirement="security guard dependency"):
            self.assertIn("    needs: [discover-clis, lint, security-guards]", job)
        with self.subTest(requirement="lifecycle scripts disabled"):
            self.assertIn("      - run: bun install --ignore-scripts", job)

    def test_workflow_actions_are_covered_by_lockfile(self):
        lockfile = WORKFLOW_DIR / "actions.lock"
        file = lockfile.read_text(encoding="utf-8")
        lines = file.splitlines()
        workflows, dependencies = {}, {}
        section = current = None
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if line == "workflows:":
                section, current = "workflows", None
                continue
            if line == "dependencies:":
                section, current = "dependencies", None
                continue
            if section == "workflows":
                if indent(line) == 4:
                    current = stripped.rstrip(":").strip("'")
                    workflows[current] = []
                elif indent(line) == 8 and stripped.startswith("- "):
                    workflows[current].append(stripped[2:].strip("'"))
            elif section == "dependencies" and indent(line) == 4:
                current = stripped.rstrip(":").strip("'")
                dependencies[current] = {}
            elif section == "dependencies" and indent(line) == 8 and current:
                key, _, value = stripped.partition(":")
                dependencies[current][key] = value.strip().strip("'")

        repo_root = WORKFLOW_DIR.parent.parent
        for path in WORKFLOWS:
            rel = path.relative_to(repo_root).as_posix()
            with self.subTest(workflow=rel, requirement="listed in workflows"):
                self.assertIn(rel, workflows)
            refs = workflows.get(rel, [])
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith(("- uses:", "uses:")):
                    ref = stripped.split("uses:", 1)[1].split()[0]
                    with self.subTest(workflow=rel, ref=ref):
                        self.assertIn(ref, refs)

        for refs in workflows.values():
            for ref in refs:
                with self.subTest(ref=ref, requirement="locked commit"):
                    commit = dependencies.get(ref, {}).get("commit", "")
                    self.assertRegex(commit, r"^sha1-[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
