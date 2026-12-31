"""CI service/container images must not pull postgres from Docker Hub.

Unauthenticated pulls of bare ``postgres:...`` (or ``docker.io/...``) from
shared GitHub runners hit Docker Hub rate limits and fail the job before any
test runs (SEL-849). Require an explicit non-docker.io registry mirror.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

# Registries that do not require Docker Hub credentials on shared runners.
ALLOWED_REGISTRY_PREFIXES = (
    "public.ecr.aws/",
    "ghcr.io/",
)


def _postgres_image_refs(workflow: dict) -> list[tuple[str, str]]:
    """Return (job_path, image) for every services/container postgres image."""
    refs: list[tuple[str, str]] = []
    jobs = workflow.get("jobs") or {}
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        services = job.get("services") or {}
        if isinstance(services, dict):
            for svc_name, svc in services.items():
                if not isinstance(svc, dict):
                    continue
                image = svc.get("image")
                if isinstance(image, str) and "postgres" in image.lower():
                    refs.append((f"jobs.{job_name}.services.{svc_name}.image", image))
        container = job.get("container")
        if isinstance(container, str) and "postgres" in container.lower():
            refs.append((f"jobs.{job_name}.container", container))
        elif isinstance(container, dict):
            image = container.get("image")
            if isinstance(image, str) and "postgres" in image.lower():
                refs.append((f"jobs.{job_name}.container.image", image))
    return refs


def _is_allowed_mirror(image: str) -> bool:
    # Image refs are ``[registry/]name:tag``. Bare names (no slash) resolve
    # to Docker Hub; reject known Hub registry hosts by exact hostname match.
    name = image.split(":", 1)[0]
    if "/" not in name:
        return False
    host, _, _remainder = name.partition("/")
    if host in {"docker.io", "registry-1.docker.io", "index.docker.io"}:
        return False
    return image.startswith(ALLOWED_REGISTRY_PREFIXES)


def test_ci_postgres_service_images_use_non_dockerhub_mirror() -> None:
    workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(
        WORKFLOWS_DIR.glob("*.yaml")
    )
    assert workflow_files, f"no workflow files under {WORKFLOWS_DIR}"

    violations: list[str] = []
    found: list[tuple[str, str, str]] = []
    for path in workflow_files:
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(workflow, dict):
            continue
        for job_path, image in _postgres_image_refs(workflow):
            found.append((path.name, job_path, image))
            if not _is_allowed_mirror(image):
                violations.append(f"{path.name}:{job_path} -> {image!r}")

    assert found, (
        "expected at least one postgres services/container image in "
        f"{WORKFLOWS_DIR}; none found"
    )
    assert not violations, (
        "postgres CI images must use an explicit non-docker.io registry "
        "(e.g. public.ecr.aws/ or ghcr.io/), not bare postgres:... or "
        "docker.io/...; violations:\n  " + "\n  ".join(violations)
    )
