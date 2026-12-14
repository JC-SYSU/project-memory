"""An extractor profile is loaded as one unit, never mixed with another endpoint."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

NAMES = tuple(
    "PROJECT_MEMORY_" + k for k in ("BASE_URL", "API_KEY", "MODEL", "REASONING_EFFORT")
)
SERVICE = "project-memory/extractor"
ACCOUNT = "default"


def marker():
    return Path.home() / ".memory-palace-runtime/data/keyring-enabled"


def backend():
    # Only use a platform credential store, never a third-party file fallback.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif os.name == "nt":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def valid(values):
    if not isinstance(values, dict) or any(
        not isinstance(values.get(k), str) or not values[k].strip() for k in NAMES
    ):
        return False
    url = urlsplit(values[NAMES[0]])
    return bool(
        url.scheme == "https"
        and url.hostname
        and not url.username
        and not url.password
        and not url.query
        and not url.fragment
        and not url.path.rstrip("/").endswith(
            ("/chat/completions", "/responses", "/messages")
        )
    )


def profile():
    """Explicit local setup wins. A missing or locked entry must not select another service."""
    if not marker().is_file():
        return {name: os.environ.get(name, "") for name in NAMES}
    try:
        values = json.loads(backend().get_password(SERVICE, ACCOUNT) or "{}")
        if valid(values):
            return {name: values[name] for name in NAMES}
    except Exception:
        # A locked vault and an absent profile both disable paid extraction.
        pass
    return {}
