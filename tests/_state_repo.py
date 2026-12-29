"""A throwaway repo layout for tests that let the state tools write.

rank_state.py and job_key.py write only inside the job_scraper/ folder of the
repo they are part of, which they find from their own location. A test that
exercises a write therefore runs a copy of the tools inside a temp repo, the
same code with a different root, rather than pointing the real ones elsewhere.
"""
from pathlib import Path
import shutil

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def make_state_repo(root):
    """Copy the state tools into root/tools, create root/job_scraper, return root."""
    root = Path(root)
    (root / "tools").mkdir(parents=True)
    (root / "job_scraper").mkdir()
    for name in ("rank_state.py", "job_key.py", "scrape_state.py"):
        shutil.copy(TOOLS / name, root / "tools" / name)
    return root
