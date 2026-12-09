"""Watch the document trees, rebuild changed LaTeX, and publish the results."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

from .client import RecordsClient
from .files_sync import APPLICATIONS_DIR, UPSKILL_DIR, classify_repo_path, publish_paths

WATCH_DIRS = (APPLICATIONS_DIR, UPSKILL_DIR)


def scan_watchable(root: Path) -> dict[str, tuple[int, int]]:
    """Relative POSIX path -> (mtime_ns, size) for sources and eligible files."""
    root = Path(root)
    snapshot: dict[str, tuple[int, int]] = {}
    for base in WATCH_DIRS:
        directory = root / base
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*"), key=lambda p: p.as_posix()):
            if not path.is_file():
                continue
            if path.suffix.lower() != ".tex" and classify_repo_path(root, path) is None:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            snapshot[path.relative_to(root).as_posix()] = (stat.st_mtime_ns, stat.st_size)
    return snapshot


def find_affected_packs(changed_rel_paths: Iterable[str]) -> list[Path]:
    """Pack directories (relative to the repo root) whose .tex source changed."""
    packs: set[Path] = set()
    for rel in changed_rel_paths:
        path = Path(rel)
        if path.suffix.lower() != ".tex":
            continue
        parts = path.parts
        if len(parts) > 3 and parts[0] == "documents" and parts[1] == "applications":
            packs.add(Path(*parts[:3]))
    return sorted(packs, key=lambda p: p.as_posix())


def _default_build(root: Path, tex_paths: list[Path], log: Callable[[str], None]) -> None:
    script = root / "tools" / "build_pdf.py"
    if not script.is_file():
        log(f"build_pdf.py is absent at {script.as_posix()}; skipping the build (fork mode)")
        return
    for tex in tex_paths:
        log(f"building {tex.as_posix()}")
        subprocess.run([sys.executable, str(script), str(tex)], cwd=str(root), check=False)


def watch_docs(
    root: Path,
    *,
    client: Optional[RecordsClient] = None,
    interval: float = 1.0,
    once: bool = False,
    build_fn: Optional[Callable[[list[Path]], None]] = None,
    log: Callable[[str], None] = print,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Poll the document trees until interrupted.

    The first cycle compares against an empty snapshot, so a fresh watch (and
    `once=True`) processes every existing source once. Later cycles only act on
    files whose mtime or size changed.
    """
    root = Path(root)
    if build_fn is None:
        def _build(tex_paths: list[Path]) -> None:
            _default_build(root, tex_paths, log)

        build_fn = _build

    previous: dict[str, tuple[int, int]] = {}
    try:
        while True:
            current = scan_watchable(root)
            changed = sorted(rel for rel, state in current.items() if previous.get(rel) != state)

            changed_tex = [root / rel for rel in changed if rel.lower().endswith(".tex")]
            if changed_tex:
                packs = find_affected_packs(path.relative_to(root).as_posix() for path in changed_tex)
                log(f"changed LaTeX in {', '.join(p.as_posix() for p in packs) or 'the document tree'}")
                build_fn(changed_tex)
                # A build writes new artifacts: rescan so they are published too.
                current = scan_watchable(root)
                changed = sorted(rel for rel, state in current.items() if previous.get(rel) != state)

            publishable = [
                root / rel
                for rel in changed
                if not rel.lower().endswith(".tex") and classify_repo_path(root, root / rel) is not None
            ]
            if publishable:
                if client is None:
                    log(f"{len(publishable)} file(s) changed; RECORDS_URL is not set, so nothing was published")
                else:
                    summary = publish_paths(root, publishable, client)
                    log(
                        f"published: {summary['uploaded']} uploaded, "
                        f"{summary['skipped']} skipped, {summary['ignored']} ignored"
                    )

            previous = current
            if once:
                return
            sleep_fn(interval)
    except KeyboardInterrupt:
        log("watch stopped")
