"""Guard railway release validation against Actions cache poisoning.

``Validate Railway Release`` checks out a workflow_dispatch ``ref``. Enabling
a dependency cache (setup-python ``cache:`` or ``actions/cache``) lets that
ref's install write a shared cache a later trusted run can restore.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
RAILWAY_DEPLOY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "railway-deploy.yml"


def _workflow_steps(workflow: dict) -> list[dict]:
    steps: list[dict] = []
    for job in workflow.get("jobs", {}).values():
        steps.extend(job.get("steps") or [])
    return steps


def _uses_action(step: dict, action_prefix: str) -> bool:
    uses = step.get("uses") or ""
    return uses == action_prefix or uses.startswith(f"{action_prefix}@")


def test_railway_deploy_workflow_disables_dependency_caches() -> None:
    """No setup-python cache input and no actions/cache step in this workflow."""
    workflow = yaml.safe_load(RAILWAY_DEPLOY_WORKFLOW.read_text(encoding="utf-8"))
    assert workflow is not None

    for step in _workflow_steps(workflow):
        if _uses_action(step, "actions/setup-python"):
            with_block = step.get("with") or {}
            assert "cache" not in with_block, (
                "railway-deploy.yml must not enable actions/setup-python cache; "
                "checkout uses workflow_dispatch inputs.ref"
            )
        assert not _uses_action(step, "actions/cache"), (
            "railway-deploy.yml must not use actions/cache; "
            "checkout uses workflow_dispatch inputs.ref"
        )
