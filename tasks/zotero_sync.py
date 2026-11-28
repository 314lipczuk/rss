"""Pull the Zotero library into the local mirror."""

from __future__ import annotations

import zotero


def run() -> dict:
    if not zotero.is_available():
        # is_available() pings the local HTTP API, so this means Zotero is not
        # running — not that anything is misconfigured.
        return {"synced": 0, "skipped": "zotero not running at localhost:23119"}
    return {"synced": zotero.sync()}
