"""Operator deployment drift checks."""

import importlib.util
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
spec = importlib.util.spec_from_file_location(
    "audit_deployment_drift",
    Path(__file__).resolve().parents[1] / "scripts" / "audit-deployment-drift.py",
)
drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift)


def test_drift_rejects_unexpected_service_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        drift.deploy,
        "aws",
        lambda *args: {
            "Parameter": {
                "Value": "arn:aws:ecs:eu-north-1:123456789012:task-definition/cicd-thesis-dev:1"
            }
        },
    )
    monkeypatch.setattr(
        drift.deploy, "task_definition", lambda _: {"containerDefinitions": []}
    )
    monkeypatch.setattr(
        drift.deploy,
        "service",
        lambda: {
            "launchType": "EC2",
            "desiredCount": 1,
            "runningCount": 1,
            "pendingCount": 0,
        },
    )
    with pytest.raises(ValueError, match="service configuration drift"):
        drift.check({})
