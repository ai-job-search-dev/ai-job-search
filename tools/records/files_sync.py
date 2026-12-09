"""Map repository files to records R2 keys, and publish them.

Two tracked trees are publishable:
- documents/applications/<pack>/<rel>  ->  roles/<pack>/<rel>
- upskill/report-*.md                  ->  global/reports/<name>

Everything else, including LaTeX build products and .tex sources, is ignored.
"""
from __future__ import annotations

import fnmatch
import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .client import RecordsClient

APPLICATIONS_DIR = "documents/applications"
UPSKILL_DIR = "upskill"

CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".html": "text/html",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".json": "application/json",
}

KINDS = {
    ".pdf": "pdf",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".html": "html",
    ".md": "markdown",
    ".txt": "text",
    ".json": "json",
}

# LaTeX build products (and editor leftovers) that sit beside the sources.
IGNORED_SUFFIXES = (
    ".aux", ".log", ".out", ".fls", ".fdb_latexmk", ".synctex.gz", ".toc",
    ".nav", ".snm", ".tex", ".bak", ".tmp", ".bbl", ".blg", ".vrb", ".xdv",
)
IGNORED_DIRS = {"__pycache__"}

RENDERED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".html"}
_PAGE_OR_PREVIEW = re.compile(r"_(?:page\d+|preview)$", re.IGNORECASE)


@dataclass
class FileSpec:
    path: Path
    git_path: str
    r2_key: str
    owner_kind: str
    owner_id: str
    doc: str
    kind: str
    content_type: str


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_ignored(rel: Path) -> bool:
    if any(part in IGNORED_DIRS for part in rel.parts):
        return True
    name = rel.name.lower()
    return name.endswith(IGNORED_SUFFIXES)


def classify_repo_path(root: Path, path: Path | str) -> Optional[FileSpec]:
    """The publishable spec for a repo path, or None when it is not eligible."""
    root = Path(root).resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        rel = candidate.resolve().relative_to(root)
    except (ValueError, OSError):
        return None
    if not candidate.is_file():
        return None
    if _is_ignored(rel):
        return None

    suffix = rel.suffix.lower()
    content_type = CONTENT_TYPES.get(suffix)
    if content_type is None:
        return None

    parts = rel.parts
    if parts[0] == "documents" and len(parts) > 3 and parts[1] == "applications":
        pack = parts[2]
        rest = Path(*parts[3:]).as_posix()
        return FileSpec(
            path=candidate,
            git_path=rel.as_posix(),
            r2_key=f"roles/{pack}/{rest}",
            owner_kind="role",
            owner_id=pack,
            doc=rest,
            kind=KINDS.get(suffix, "file"),
            content_type=content_type,
        )

    if parts[0] == UPSKILL_DIR and len(parts) > 1:
        name = Path(*parts[1:]).as_posix()
        if fnmatch.fnmatch(Path(name).name, "report-*.md"):
            return FileSpec(
                path=candidate,
                git_path=rel.as_posix(),
                r2_key=f"global/reports/{name}",
                owner_kind="global",
                owner_id="reports",
                doc=f"reports/{name}",
                kind="report",
                content_type=content_type,
            )

    return None


def resolve_source_sha256(root: Path, spec: FileSpec, content_sha256: str) -> str:
    """The .tex source's hash for a rendered artifact, or the artifact's own hash.

    A pack's cv.pdf, cv_page1.png and cv_preview.html all point back at cv.tex,
    so the API can tell which source produced a stored artifact.
    """
    if spec.path.suffix.lower() not in RENDERED_SUFFIXES or spec.owner_kind != "role":
        return content_sha256

    pack_dir = Path(root) / APPLICATIONS_DIR / spec.owner_id
    if not pack_dir.is_dir():
        return content_sha256

    stem = _PAGE_OR_PREVIEW.sub("", spec.path.stem)
    candidates: list[Path] = [pack_dir / f"{stem}.tex"]
    lowered = stem.lower()
    if "_cv_" in lowered or "_resume_" in lowered:
        candidates.append(pack_dir / "cv.tex")
    if "_cover" in lowered:
        candidates.extend([pack_dir / "cover_letter.tex", pack_dir / "cover.tex"])

    for candidate in candidates:
        if candidate.is_file():
            return sha256_file(candidate)

    tex_files = sorted(pack_dir.glob("*.tex"))
    if len(tex_files) == 1:
        return sha256_file(tex_files[0])
    return content_sha256


def publish_paths(
    root: Path,
    paths: Iterable[Path | str],
    client: Optional[RecordsClient],
    *,
    existing: Optional[dict[str, dict]] = None,
    dry_run: bool = False,
) -> dict:
    """Classify and upload paths, skipping ones the server already has.

    `existing` maps r2_key -> a /api/files row. A path whose sha256,
    source_sha256, git_path and content_type all match is skipped without a
    PUT, so re-publishing an unchanged tree costs no uploads.
    """
    if client is None and not dry_run:
        raise ValueError("a RecordsClient is required to publish")

    root = Path(root)
    expanded: list[Path] = []
    for raw in paths:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_dir():
            expanded.extend(sorted((p for p in candidate.rglob("*") if p.is_file()), key=lambda p: p.as_posix()))
        else:
            expanded.append(candidate)

    known = existing or {}
    summary = {"uploaded": 0, "skipped": 0, "ignored": 0, "items": [], "dry_run": dry_run}

    for path in expanded:
        spec = classify_repo_path(root, path)
        if spec is None or not spec.path.is_file():
            summary["ignored"] += 1
            continue
        content_sha = sha256_file(spec.path)
        source_sha = resolve_source_sha256(root, spec, content_sha)
        item = {
            "r2_key": spec.r2_key,
            "git_path": spec.git_path,
            "sha256": content_sha,
            "source_sha256": source_sha,
        }

        row = known.get(spec.r2_key)
        if (
            row
            and row.get("sha256") == content_sha
            and row.get("source_sha256") == source_sha
            and row.get("git_path") == spec.git_path
            and row.get("content_type") == spec.content_type
        ):
            summary["skipped"] += 1
            summary["items"].append({**item, "status": "skipped"})
            continue

        if dry_run:
            summary["uploaded"] += 1
            summary["items"].append({**item, "status": "planned"})
            continue

        response = client.put_file(
            spec.r2_key,
            spec.path.read_bytes(),
            spec.content_type,
            sha256=content_sha,
            source_sha256=source_sha,
            git_path=spec.git_path,
            owner_kind=spec.owner_kind,
            owner_id=spec.owner_id,
            doc=spec.doc,
            kind=spec.kind,
        )
        if isinstance(response, dict) and response.get("skipped"):
            summary["skipped"] += 1
            summary["items"].append({**item, "status": "skipped"})
        else:
            summary["uploaded"] += 1
            summary["items"].append({**item, "status": "uploaded"})

    return summary


def changed_paths_for_commit(root: Path, rev: str = "HEAD") -> list[Path]:
    """Files changed by one commit, from a NUL-delimited diff (any filename)."""
    root = Path(root)
    proc = subprocess.run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "-z", rev],
        cwd=str(root),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    names = proc.stdout.decode("utf-8", "surrogateescape").split("\0")
    found = []
    for name in names:
        if not name:
            continue
        candidate = (root / name).resolve()
        if candidate.is_file():
            found.append(candidate)
    return found


def discover_publishable_paths(root: Path) -> list[Path]:
    """Every file under the publishable trees, in a stable order."""
    root = Path(root)
    found: list[Path] = []
    for base in (APPLICATIONS_DIR, UPSKILL_DIR):
        directory = root / base
        if not directory.is_dir():
            continue
        found.extend(sorted((p for p in directory.rglob("*") if p.is_file()), key=lambda p: p.as_posix()))
    return found


def publish_changed(
    root: Path,
    client: RecordsClient,
    *,
    rev: str = "HEAD",
    existing: Optional[dict[str, dict]] = None,
    dry_run: bool = False,
) -> dict:
    return publish_paths(
        root, changed_paths_for_commit(root, rev), client, existing=existing, dry_run=dry_run
    )


def publish_all(root: Path, client: RecordsClient, *, dry_run: bool = False) -> dict:
    """Publish every eligible file, listing the server's files once first."""
    existing: dict[str, dict] = {}
    if client is not None and not dry_run:
        existing = {row.get("r2_key"): row for row in client.list_files() if isinstance(row, dict)}
    return publish_paths(root, discover_publishable_paths(root), client, existing=existing, dry_run=dry_run)
