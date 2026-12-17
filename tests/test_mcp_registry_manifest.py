"""SEL-851: root MCP registry manifest and submission doc stay honest.

The canonical registry entry is published from agentmiddleware/agent-middleware
(`io.github.agentmiddleware/agent-middleware`). This API repo must not keep a
stale PetrefiedThunder `server.json`, and the submission doc must not claim
that production `/mcp` is off while https://api.agentmiddleware.dev/mcp is live.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_JSON = REPO_ROOT / "server.json"
SUBMISSION_DOC = REPO_ROOT / "docs" / "mcp-registry-submission.md"

CANONICAL_NAME = "io.github.agentmiddleware/agent-middleware"
CANONICAL_REMOTE_URL = "https://api.agentmiddleware.dev/mcp"

# Exact phrases from the pre-SEL-851 doc that claimed production /mcp is off.
_FORBIDDEN_OFF_IN_PRODUCTION_PHRASES = (
    "ships **disabled**",
    "will not serve `/mcp`",
    "No first-party deployment serves `/mcp`",
    "standard endpoint disabled",
    "production SOP keeps it that way",
)


def test_root_server_json_retired_or_matches_canonical() -> None:
    """Root server.json is gone, or matches the canonical registry identity."""

    if not SERVER_JSON.exists():
        return

    raw = SERVER_JSON.read_text(encoding="utf-8")
    assert "PetrefiedThunder" not in raw

    manifest = json.loads(raw)
    assert manifest["name"] == CANONICAL_NAME

    remotes = manifest.get("remotes")
    assert isinstance(remotes, list)
    assert remotes, "canonical remotes entry required when server.json exists"

    remote_urls = [
        remote["url"]
        for remote in remotes
        if isinstance(remote, dict) and "url" in remote
    ]
    assert any(url == CANONICAL_REMOTE_URL for url in remote_urls), (
        f"expected remotes url {CANONICAL_REMOTE_URL!r}, got {remote_urls!r}"
    )


def test_mcp_registry_submission_doc_matches_live_registry() -> None:
    """Submission doc names the canonical package and does not say /mcp is off."""

    text = SUBMISSION_DOC.read_text(encoding="utf-8")
    assert "PetrefiedThunder" not in text
    assert CANONICAL_NAME in text

    for phrase in _FORBIDDEN_OFF_IN_PRODUCTION_PHRASES:
        assert phrase not in text, (
            f"stale production-off claim still present: {phrase!r}"
        )
