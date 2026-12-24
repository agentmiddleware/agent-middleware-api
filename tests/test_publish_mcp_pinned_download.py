"""Publish-mcp in this API repo is fail-closed (SEL-851).

Canonical MCP Registry publishing lives in agentmiddleware/agent-middleware.
This workflow must refuse to download or run mcp-publisher here so a second
manifest cannot ship under the wrong package name. If a future change restores
a binary download, reintroduce pinned version + checksum assertions.
"""

from __future__ import annotations

import re

WORKFLOW_PATH = ".github/workflows/publish-mcp.yml"
CANONICAL_PACKAGE = "io.github.agentmiddleware/agent-middleware"


def _workflow() -> str:
    with open(WORKFLOW_PATH, encoding="utf-8") as handle:
        return handle.read()


def test_no_latest_download_url() -> None:
    """The binary must not be fetched from a floating latest release."""
    assert "releases/latest/download" not in _workflow()


def test_workflow_does_not_download_mcp_publisher() -> None:
    """Fail-closed path must not fetch mcp-publisher (no pin needed)."""
    workflow = _workflow()
    assert "releases/download/" not in workflow
    assert "MCP_PUBLISHER_VERSION" not in workflow
    assert "mcp-publisher publish" not in workflow
    assert "Install mcp-publisher" not in workflow


def test_workflow_refuses_publish_from_this_repository() -> None:
    """Tags / workflow_dispatch here must exit non-zero with the canonical name."""
    workflow = _workflow()
    assert "Refuse publish from this repository" in workflow
    assert "exit 1" in workflow
    assert CANONICAL_PACKAGE in workflow
    assert "agentmiddleware/agent-middleware/server.json" in workflow


def test_no_floating_action_refs() -> None:
    """No step may track a floating branch or major-version action ref."""
    for line in _workflow().splitlines():
        stripped = line.strip()
        if stripped.startswith("uses:"):
            ref = stripped.split("uses:", 1)[1].strip()
            assert not ref.endswith("@main")
            assert not ref.endswith("@master")
            assert re.search(r"@[0-9a-f]{40}(\s|#|$)", ref), ref
