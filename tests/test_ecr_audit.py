"""Focused tests for conservative operator audit decisions."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parents[1] / "scripts" / file
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ecr = load("audit_ecr_images", "audit-ecr-images.py")
SHA = "a" * 40
ROOT = "sha256:" + "b" * 64
CHILD = "sha256:" + "c" * 64
OTHER = "sha256:" + "d" * 64
POLICY = {
    "rules": [
        {
            "selection": {
                "tagStatus": "untagged",
                "countType": "sinceImagePushed",
                "countUnit": "days",
                "countNumber": 30,
            },
            "action": {"type": "expire"},
        }
    ]
}
REGISTRY = {
    "schema_version": 1,
    "region": "eu-north-1",
    "environment": "dev",
    "protected_images": [
        {"git_sha": SHA, "tag": SHA, "index_digest": ROOT, "roles": ["RECREATE"]}
    ],
    "in_flight": [],
}
REPOSITORY = {"imageTagMutability": "IMMUTABLE"}
IMAGES = {
    ROOT: {
        "tags": [SHA],
        "manifest": {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [{"digest": CHILD}],
        },
    },
    CHILD: {
        "tags": [],
        "manifest": {"mediaType": "application/vnd.oci.image.manifest.v1+json"},
    },
    OTHER: {
        "tags": [],
        "manifest": {"mediaType": "application/vnd.oci.image.manifest.v1+json"},
    },
}


def classifications(report: dict) -> dict:
    return {item["digest"]: item["classification"] for item in report["images"]}


def test_no_application_protects_recreate_graph() -> None:
    report = ecr.audit(REGISTRY, REPOSITORY, POLICY, IMAGES)
    assert report["application_present"] is False
    assert classifications(report) == {
        ROOT: "PROTECTED",
        CHILD: "PROTECTED",
        OTHER: "CANDIDATE",
    }
    assert report["candidate_is_deletion_approval"] is False


def test_missing_child_makes_remaining_images_unknown() -> None:
    report = ecr.audit(
        REGISTRY, REPOSITORY, POLICY, {ROOT: IMAGES[ROOT], OTHER: IMAGES[OTHER]}
    )
    assert report["missing_digests"] == [CHILD]
    assert classifications(report)[OTHER] == "UNKNOWN"


def test_running_platform_protects_parent_index() -> None:
    registry = json.loads(json.dumps(REGISTRY))
    registry["protected_images"][0]["index_digest"] = OTHER
    registry["protected_images"][0]["tag"] = SHA
    images = json.loads(json.dumps(IMAGES))
    images[OTHER]["tags"] = [SHA]
    images[ROOT]["tags"] = []
    report = ecr.audit(registry, REPOSITORY, POLICY, images, None, {CHILD})
    assert classifications(report)[ROOT] == "PROTECTED"


def test_main_without_application_or_ssm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry_file = tmp_path / "registry.json"
    registry_file.write_text(json.dumps(REGISTRY))
    monkeypatch.setattr(ecr, "inventory", lambda _: (REPOSITORY, POLICY, IMAGES))

    def aws_read(*args: str, **kwargs: str) -> dict:
        if args[:2] == ("ecs", "describe-services"):
            return {"services": []}
        if args[:2] == ("ecs", "list-tasks"):
            return {"taskArns": []}
        if args[:2] == ("ssm", "get-parameter"):
            raise RuntimeError("AWS read failed: ssm get-parameter (ParameterNotFound)")
        raise AssertionError(args)

    monkeypatch.setattr(ecr, "aws", aws_read)
    monkeypatch.setattr(
        sys, "argv", ["audit-ecr-images.py", "--registry", str(registry_file)]
    )
    assert ecr.main() == 0
    assert json.loads(capsys.readouterr().out)["application_present"] is False


def test_runtime_digest_is_protected_even_if_registry_omits_it() -> None:
    report = ecr.audit(
        REGISTRY, REPOSITORY, POLICY, IMAGES, {"task_definition_digest": OTHER}, {OTHER}
    )
    assert classifications(report)[OTHER] == "PROTECTED"


def test_registry_tag_mismatch_is_uncertain() -> None:
    altered = json.loads(json.dumps(IMAGES))
    altered[ROOT]["tags"] = []
    report = ecr.audit(REGISTRY, REPOSITORY, POLICY, altered)
    assert report["complete"] is False
    assert classifications(report)[OTHER] == "UNKNOWN"


def test_unexpected_lifecycle_is_rejected() -> None:
    with pytest.raises(ValueError, match="lifecycle"):
        ecr.audit(REGISTRY, REPOSITORY, {"rules": []}, IMAGES)


def test_missing_runtime_digest_prevents_candidate_classification() -> None:
    missing = "sha256:" + "e" * 64
    report = ecr.audit(REGISTRY, REPOSITORY, POLICY, IMAGES, None, {missing})
    assert report["missing_digests"] == [missing]
    assert classifications(report)[OTHER] == "UNKNOWN"


def test_aws_error_exits_without_candidate_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry_file = tmp_path / "registry.json"
    registry_file.write_text(json.dumps(REGISTRY))

    def failed_inventory(_profile: str | None) -> tuple:
        raise RuntimeError("AWS read failed")

    monkeypatch.setattr(ecr, "inventory", failed_inventory)
    monkeypatch.setattr(
        sys, "argv", ["audit-ecr-images.py", "--registry", str(registry_file)]
    )
    assert ecr.main() == 2
    assert capsys.readouterr().out == ""
