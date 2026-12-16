"""Pin the workflow settings zizmor checks, without needing zizmor or PyYAML.

- Every `actions/checkout` sets `persist-credentials: false`. Otherwise the job
  token stays in `.git/config` for every later step, including the CLI code a
  pull request brings (`artipacked`).
- A value a pull request controls never appears expanded inside a `run:`
  script (`template-injection`): `matrix.tool`, which `cli-checks` discovers
  from directory names, and the PR title, which `pr-title` checks.
- The portal CLI matrix waits for the security guard and installs without
  running lifecycle scripts.
"""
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
            self.assertIn("    needs: [discover-clis, lint, security-guards, actions-lock]", job)
        with self.subTest(requirement="lifecycle scripts disabled"):
            self.assertIn("      - run: bun install --ignore-scripts", job)

    def test_cli_result_gate_waits_for_actions_lock(self):
        workflow = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")
        _, header, remainder = workflow.partition("\n  cli-checks-result:\n")
        self.assertTrue(header, "cli-checks-result job is missing")
        job = []
        for line in remainder.splitlines():
            if line.strip() and indent(line) <= 2:
                break
            job.append(line)

        self.assertIn("    needs: [discover-clis, cli-checks, actions-lock]", job)
        self.assertIn("          LOCK: ${{ needs.actions-lock.result }}", job)
        self.assertIn('[ "$LOCK" = success ]', "\n".join(job))


if __name__ == "__main__":
    unittest.main()
