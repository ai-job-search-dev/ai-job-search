"""The weekly release workflow can't run offline, so pin its safety properties.

The version itself comes from commitizen (`cz bump --get-next`, pyproject.toml).
"""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "release.yml"


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_release_runs_only_on_upstream(self):
        self.assertIn("if: github.repository == 'ai-job-search-dev/ai-job-search'", self.text)

    def test_write_access_is_granted_to_the_job_not_the_workflow(self):
        top_level = self.text.split("\njobs:", 1)[0]
        self.assertIn("permissions:\n  contents: read", top_level)
        self.assertIn("contents: write", self.text.split("\njobs:", 1)[1])


if __name__ == "__main__":
    unittest.main()
