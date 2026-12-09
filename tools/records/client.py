"""A small stdlib HTTP client for the records Worker's /api/files endpoints."""
from __future__ import annotations

import hashlib
import json
from typing import Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import OpenerDirector, Request, build_opener

from .config import RecordsConfig, auth_headers, redact_secrets


class RecordsError(RuntimeError):
    """A failed records API call, with the HTTP details kept for callers."""

    def __init__(self, message: str, *, status: Optional[int] = None, error: Optional[str] = None, payload=None):
        super().__init__(message)
        self.status = status
        self.error = error
        self.payload = payload


def _parse_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _file_path(r2_key: str) -> str:
    # Every segment is quoted; `/` stays a separator.
    return "/api/files/" + quote(r2_key, safe="/")


class RecordsClient:
    """Calls the records API with Access headers attached to every request.

    `opener` is injectable so tests can use a ThreadingHTTPServer or a fake
    OpenerDirector without touching the network.
    """

    def __init__(self, config: RecordsConfig, opener: Optional[OpenerDirector] = None):
        self.config = config
        self.opener = opener or build_opener()

    def _url(self, path: str, params: Optional[Mapping[str, Optional[str]]] = None) -> str:
        if not path.startswith("/"):
            path = "/" + path
        url = self.config.url + path
        if params:
            pairs = [(key, value) for key, value in params.items() if value is not None]
            if pairs:
                url += "?" + urlencode(pairs)
        return url

    def request_bytes(
        self,
        method: str,
        path: str,
        *,
        body: Optional[bytes] = None,
        params: Optional[Mapping[str, Optional[str]]] = None,
        headers: Optional[Mapping[str, str]] = None,
    ):
        """Send one request. Returns (status, headers, body_bytes).

        A 304 Not Modified is returned like any other response (empty body),
        so conditional downloads are not treated as an error.
        """
        url = self._url(path, params)
        merged = auth_headers(self.config)
        if headers:
            merged.update({key: value for key, value in headers.items() if value is not None})
        request = Request(url, data=bytes(body) if body is not None else None, headers=merged, method=method)
        try:
            with self.opener.open(request, timeout=self.config.timeout) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            raw = exc.read()
            headers = exc.headers
            exc.close()
            if exc.code == 304:
                return 304, headers, b""
            payload = _parse_json(raw)
            error = payload.get("error") if isinstance(payload, dict) else None
            message = payload.get("message") if isinstance(payload, dict) else None
            detail = message or error or f"HTTP {exc.code} {exc.reason}"
            text = redact_secrets(f"{method} {url}: {detail}", self.config)
            raise RecordsError(text, status=exc.code, error=error, payload=payload) from None
        except (URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            text = redact_secrets(
                f"Could not reach the records API at {self.config.url} ({reason}). "
                "Check RECORDS_URL, the network, and the Access credentials.",
                self.config,
            )
            raise RecordsError(text) from None

    def request_json(
        self,
        method: str,
        path: str,
        *,
        body=None,
        params: Optional[Mapping[str, Optional[str]]] = None,
        headers: Optional[Mapping[str, str]] = None,
    ):
        """Like request_bytes, but sends JSON (for a dict body) and decodes the reply."""
        if body is not None and not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json", **(headers or {})}
        status, _, raw = self.request_bytes(method, path, body=body, params=params, headers=headers)
        if not raw:
            return None
        payload = _parse_json(raw)
        if payload is None and raw:
            raise RecordsError(f"{method} {path}: the server returned a non-JSON response", status=status)
        return payload

    def health(self):
        return self.request_json("GET", "/api/health")

    def backup_status(self):
        return self.request_json("GET", "/api/backup-status")

    def list_files(self, owner_kind: Optional[str] = None, owner_id: Optional[str] = None):
        data = self.request_json("GET", "/api/files", params={"owner_kind": owner_kind, "owner_id": owner_id})
        return data.get("files", []) if isinstance(data, dict) else []

    def put_file(
        self,
        r2_key: str,
        data: bytes,
        content_type: str,
        *,
        sha256: Optional[str] = None,
        source_sha256: str = "",
        git_path: str = "",
        owner_kind: Optional[str] = None,
        owner_id: Optional[str] = None,
        doc: Optional[str] = None,
        kind: Optional[str] = None,
    ):
        headers = {
            "Content-Type": content_type,
            "x-content-sha256": sha256 or hashlib.sha256(data).hexdigest(),
            "x-source-sha256": source_sha256,
            "x-git-path": git_path,
            "x-owner-kind": owner_kind,
            "x-owner-id": owner_id,
            "x-doc": doc,
            "x-kind": kind,
        }
        return self.request_json("PUT", _file_path(r2_key), body=data, headers=headers)

    def get_file(self, r2_key: str, *, if_none_match: Optional[str] = None):
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        return self.request_bytes("GET", _file_path(r2_key), headers=headers)

    def delete_file(self, r2_key: str):
        return self.request_json("DELETE", _file_path(r2_key))
