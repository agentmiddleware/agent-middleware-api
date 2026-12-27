"""Rule 4 privacy pin (PR #886 review): a stored hook that fails to
parse must leave a trace in the operator log WITHOUT the stored content.

The parse handlers in ``_row_to_pipeline`` / ``_row_to_campaign`` log the
failure's exception TYPE only. A Pydantic ``ValidationError``'s text
embeds the input it failed on — here the stored hook's transcript
snippet — so ``exc_info`` or ``str(exc)`` in the log would copy stored
content into operator logs.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.db.models import ContentCampaignModel, ContentPipelineModel
from app.services.content_factory import _row_to_campaign, _row_to_pipeline

_SECRET = "transcript-marker-5e27-do-not-log"


def _unparseable_hook() -> dict[str, object]:
    """A hook whose transcript_snippet has the wrong type.

    Validation fails on transcript_snippet itself, so Pydantic's error
    text carries the offending value — the leak these tests pin shut.
    """
    return {
        "title": "A hook",
        "hook_type": "reaction",
        "start_seconds": 0.0,
        "end_seconds": 1.5,
        "transcript_snippet": {"stored": _SECRET},
    }


def test_pipeline_hook_parse_failure_logs_type_not_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = ContentPipelineModel(
        pipeline_id="pipe-log-privacy",
        title="Pipeline",
        hook_json=json.dumps(_unparseable_hook()),
    )
    with caplog.at_level(logging.WARNING, logger="app.services.content_factory"):
        pipeline = _row_to_pipeline(row, [])
    assert pipeline.hook is None
    assert _SECRET not in caplog.text
    assert "ValidationError" in caplog.text


def test_campaign_hook_parse_failure_logs_type_not_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = ContentCampaignModel(
        campaign_id="camp-log-privacy",
        campaign_title="Campaign",
        source_url="https://example.com/clip",
        hooks_json=json.dumps([_unparseable_hook()]),
    )
    with caplog.at_level(logging.WARNING, logger="app.services.content_factory"):
        campaign = _row_to_campaign(row)
    assert campaign.hooks == []
    assert _SECRET not in caplog.text
    assert "ValidationError" in caplog.text
