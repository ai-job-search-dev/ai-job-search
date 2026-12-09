"""Records configuration, read once from the environment.

The records API is optional. RECORDS_URL alone turns it on; the Access service
token headers are added when CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET are
both set. Nothing here ever shells out to `op`: the values are exported into
the environment once per session (or injected by a proxy).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Mapping, Optional


class ConfigError(RuntimeError):
    """The records environment is set, but not in a usable way."""


@dataclass
class RecordsConfig:
    url: str
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    single_header: bool = False
    timeout: float = 30.0


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def is_api_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """True when RECORDS_URL is set to something other than whitespace."""
    return bool(_env(env).get("RECORDS_URL", "").strip())


def load_config(env: Optional[Mapping[str, str]] = None) -> Optional[RecordsConfig]:
    """The records configuration, or None when the API is not enabled."""
    source = _env(env)
    url = source.get("RECORDS_URL", "").strip()
    if not url:
        return None
    if not url.lower().startswith(("http://", "https://")):
        raise ConfigError("RECORDS_URL must start with http:// or https://")
    url = url.rstrip("/")

    client_id = source.get("CF_ACCESS_CLIENT_ID", "").strip() or None
    client_secret = source.get("CF_ACCESS_CLIENT_SECRET", "").strip() or None
    if (client_id is None) != (client_secret is None):
        missing = "CF_ACCESS_CLIENT_SECRET" if client_secret is None else "CF_ACCESS_CLIENT_ID"
        # Only the variable name: never echo either value.
        raise ConfigError(f"{missing} is missing (set both CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET, or neither)")

    single_header = source.get("RECORDS_SINGLE_HEADER", "").strip().lower() in ("1", "true", "yes")
    return RecordsConfig(
        url=url,
        client_id=client_id,
        client_secret=client_secret,
        single_header=single_header,
    )


def auth_headers(config: RecordsConfig) -> dict[str, str]:
    """The Access headers for one request: none, two headers, or one JSON header."""
    if not config.client_id or not config.client_secret:
        return {}
    if config.single_header:
        value = json.dumps(
            {"cf-access-client-id": config.client_id, "cf-access-client-secret": config.client_secret},
            separators=(",", ":"),
        )
        return {"Authorization": value}
    return {
        "CF-Access-Client-Id": config.client_id,
        "CF-Access-Client-Secret": config.client_secret,
    }


def redact_secrets(text: str, config: Optional[RecordsConfig]) -> str:
    """Remove any credential value from text before it is printed or raised."""
    if config is None:
        return text
    for secret in (config.client_id, config.client_secret):
        if secret:
            text = text.replace(secret, "[redacted]")
    return text
