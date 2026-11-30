"""Shared access to Replit's private App Storage bucket.

Generic bucket/credential plumbing only — callers own their own object keys,
prefixes and size/type limits (see esp32_storage.py for an example).
"""
from __future__ import annotations

import os

from google.auth import identity_pool
from google.auth.transport.requests import AuthorizedSession


class PrivateObjectStorageError(Exception):
    pass


def _root() -> tuple[str, str]:
    root = os.environ.get("PRIVATE_OBJECT_DIR", "").strip("/")
    bucket, _, prefix = root.partition("/")
    if not bucket or not prefix:
        raise PrivateObjectStorageError("App Storage is not configured")
    return bucket, prefix


def _session() -> AuthorizedSession:
    # Replit's sidecar issues short-lived credentials; never use an unrelated
    # service-account secret or persist/log access tokens.
    credentials = identity_pool.Credentials.from_info({
        "type": "external_account",
        "audience": "replit",
        "subject_token_type": "access_token",
        "token_url": "http://127.0.0.1:1106/token",
        "credential_source": {
            "url": "http://127.0.0.1:1106/credential",
            "format": {"type": "json", "subject_token_field_name": "access_token"},
        },
    }, scopes=["https://www.googleapis.com/auth/devstorage.read_write"])
    return AuthorizedSession(credentials)
