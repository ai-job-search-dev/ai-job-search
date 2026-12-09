"""Stdlib client and file sync for the records API (see tools/records.py)."""
from __future__ import annotations

from .client import RecordsClient, RecordsError
from .config import (
    ConfigError,
    RecordsConfig,
    auth_headers,
    is_api_enabled,
    load_config,
    redact_secrets,
)
from .transfer import (
    TransferError,
    compare_environments,
    export_archive,
    import_archive,
    verify_manifest,
)
from .files_sync import (
    FileSpec,
    changed_paths_for_commit,
    classify_repo_path,
    discover_publishable_paths,
    publish_all,
    publish_changed,
    publish_paths,
    resolve_source_sha256,
    sha256_bytes,
    sha256_file,
)

__all__ = [
    "ConfigError",
    "TransferError",
    "compare_environments",
    "export_archive",
    "import_archive",
    "verify_manifest",
    "FileSpec",
    "RecordsClient",
    "RecordsConfig",
    "RecordsError",
    "auth_headers",
    "changed_paths_for_commit",
    "classify_repo_path",
    "discover_publishable_paths",
    "is_api_enabled",
    "load_config",
    "publish_all",
    "publish_changed",
    "publish_paths",
    "redact_secrets",
    "resolve_source_sha256",
    "sha256_bytes",
    "sha256_file",
]
