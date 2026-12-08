"""Test alignment between the container build and ECS task definition."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize(
    "path", sorted((ROOT / ".github").rglob("*.yml")) + sorted((ROOT / ".github").rglob("*.yaml"))
)
def test_external_actions_are_pinned_to_commit_shas(path: Path) -> None:
    def check(value: Any) -> None:
        if isinstance(value, dict):
            if "uses" in value:
                action = value["uses"]
                if not action.startswith("./"):
                    assert re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", action), (
                        f"{path}: {action} must use a full commit SHA"
                    )
            for item in value.values():
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)

    check(yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader))


def test_runtime_dependencies_preserve_free_threading_after_application_import() -> None:
    project = (ROOT / "pyproject.toml").read_text()
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()

    assert '"pandas>=3,<4"' in project
    assert "import asgi, sys, sysconfig;" in workflow


def test_ecs_task_uses_arm64_fargate() -> None:
    task = json.loads((ROOT / "deploy" / "ecs-task-definition.json").read_text())

    assert task["requiresCompatibilities"] == ["FARGATE"]
    assert task["runtimePlatform"] == {"cpuArchitecture": "ARM64", "operatingSystemFamily": "LINUX"}


def test_monitor_receives_sanitized_exchange_configuration() -> None:
    task = json.loads((ROOT / "deploy" / "ecs-task-definition.json").read_text())
    environment = {
        item["name"]: item["value"] for item in task["containerDefinitions"][0]["environment"]
    }

    assert environment["DEMO_MONITOR_TASK_CPU_LIMIT"] == "1"
    assert environment["DEMO_MONITOR_TASK_MEMORY_LIMIT_MIB"] == "2048"
    assert environment["DEMO_MONITOR_TABLE"] == "demo-bokeh-org-monitor"
    assert task["taskRoleArn"].endswith(":role/demo-bokeh-org-task")


def test_deployment_builds_the_matching_arm64_image() -> None:
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()

    assert "runs-on: ubuntu-24.04-arm" in workflow
    assert "docker/setup-qemu-action@" not in workflow
    assert "docker/setup-buildx-action@" in workflow
    assert "docker buildx build \\" in workflow
    assert "--platform linux/arm64" in workflow
    assert (
        "compression=zstd,compression-level=3,force-compression=true,oci-mediatypes=true"
        in workflow
    )
    assert '--cache-from "type=registry,ref=$cache_ref"' in workflow
    assert "mode=max,compression=zstd,oci-mediatypes=true,image-manifest=true" in workflow


def test_container_builds_native_free_threaded_dependencies_off_image() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    python_stages = re.findall(r"^FROM (python:\S+)(?: AS (\w+))?$", dockerfile, re.MULTILINE)
    assert len(python_stages) == 2
    assert python_stages[0][1] == "build"
    assert python_stages[1] == (python_stages[0][0], "")
    assert "UV_PYTHON=3.14t" in dockerfile
    assert "apt-get install --yes --no-install-recommends build-essential" in dockerfile
    assert "COPY --from=build /opt/python /opt/python" in dockerfile
    assert "COPY --from=build /app/.venv /app/.venv" in dockerfile
    assert "NUMBA_CACHE_DIR=/dev/shm/numba-cache" in dockerfile


def test_arm_container_starts_with_the_production_filesystem_constraint() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()

    assert "runs-on: ubuntu-24.04-arm" in workflow
    assert "docker run --detach --read-only" in workflow
    assert "curl --fail --silent http://127.0.0.1:5006/healthz" in workflow
    assert "if: failure()\n        run: docker logs bokeh-demo" in workflow


def test_deployment_smoke_checks_the_catalog_and_websocket() -> None:
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
    smoke = (ROOT / "scripts" / "smoke_production.py").read_text()

    assert "python scripts/smoke_production.py --attempts 1" in workflow
    assert "for observation in {1..6}" in workflow
    assert 'route = "/airport-access"' in smoke
    assert 'biomass_route = "/biomass-change"' in smoke
    assert '"/biomass-tiles/2000/2025/0/0/0.webp"' in smoke
    assert "Sec-WebSocket-Protocol: bokeh" in smoke
    assert 'urljoin(base_url, "/sitemap.xml")' in smoke


def test_deployment_can_report_ecs_failures_without_mutating_the_service() -> None:
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()

    assert "diagnose:" in workflow
    assert "aws ecs describe-services" in workflow
    assert "if: ${{ inputs.diagnose }}" in workflow
    assert "if: ${{ failure() && !inputs.diagnose }}" in workflow
    assert "aws ecs list-tasks" in workflow
    assert "aws ecs describe-tasks" in workflow
    mutating_steps = (
        "Log in to Amazon ECR",
        "Set up Docker Buildx",
        "Build or reuse immutable image",
        "Render ECS task definition",
        "Deploy to ECS",
        "Smoke test production",
    )
    for name in mutating_steps:
        assert f"- name: {name}\n        if: ${{{{ !inputs.diagnose }}}}" in workflow


def test_deployment_injects_arraylake_token_without_committing_it() -> None:
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
    task = (ROOT / "deploy" / "ecs-task-definition.json").read_text()

    assert "ARRAYLAKE_API_TOKEN=${{ secrets.ARRAYLAKE_API_TOKEN }}" in workflow
    assert "ARRAYLAKE_API_TOKEN" not in task
