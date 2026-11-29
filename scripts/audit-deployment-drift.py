"""Read-only operator check of the Terraform template and deployed ECS release."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import deploy


def check(registry: dict) -> dict:
    parameter = deploy.aws("ssm", "get-parameter", "--name", deploy.PARAMETER)[
        "Parameter"
    ]["Value"]
    if not re.fullmatch(
        r"arn:aws:ecs:eu-north-1:[0-9]{12}:task-definition/cicd-thesis-dev:[0-9]+",
        parameter,
    ):
        raise ValueError("Invalid SSM template ARN")
    baseline = deploy.task_definition(parameter)
    current = deploy.service()
    configuration = current.get("deploymentConfiguration", {})
    if (
        current.get("launchType") != "FARGATE"
        or current.get("desiredCount") != 1
        or current.get("runningCount") != 1
        or current.get("pendingCount") != 0
        or configuration.get("minimumHealthyPercent") != 100
        or configuration.get("maximumPercent") != 200
        or configuration.get("deploymentCircuitBreaker", {}).get("enable") is not True
        or configuration.get("deploymentCircuitBreaker", {}).get("rollback") is not True
        or current.get("healthCheckGracePeriodSeconds") != 60
        or current.get("networkConfiguration", {})
        .get("awsvpcConfiguration", {})
        .get("assignPublicIp")
        != "ENABLED"
        or len(
            current.get("networkConfiguration", {})
            .get("awsvpcConfiguration", {})
            .get("subnets", [])
        )
        != 2
        or len(
            current.get("networkConfiguration", {})
            .get("awsvpcConfiguration", {})
            .get("securityGroups", [])
        )
        != 1
        or len(current.get("loadBalancers", [])) != 1
        or current["loadBalancers"][0].get("containerName") != "app"
        or current["loadBalancers"][0].get("containerPort") != 8000
    ):
        raise ValueError("ECS service configuration drift or incomplete rollout")
    deployments = current.get("deployments", [])
    if (
        len(deployments) != 1
        or deployments[0].get("status") != "PRIMARY"
        or deployments[0].get("rolloutState") != "COMPLETED"
        or deployments[0].get("taskDefinition") != current["taskDefinition"]
    ):
        raise ValueError("ECS deployment is not stable")
    td = deploy.task_definition(current["taskDefinition"])
    if deploy.normalized_td(td) != deploy.normalized_td(baseline):
        raise ValueError("Registrable task definition drift")
    tasks = deploy.tasks()
    if len(tasks) != current["runningCount"] or any(
        task.get("lastStatus") != "RUNNING"
        or task.get("taskDefinitionArn") != current["taskDefinition"]
        for task in tasks
    ):
        raise ValueError("Running task definition drift")
    container = td["containerDefinitions"][0]
    if container.get("name") != "app":
        raise ValueError("Unexpected application container")
    image = container["image"]
    digest = image.rsplit("@", 1)[-1]
    sha = next(
        (
            item["value"]
            for item in container["environment"]
            if item["name"] == "GIT_SHA"
        ),
        None,
    )
    if (
        not isinstance(sha, str)
        or not deploy.SHA_PATTERN.fullmatch(sha)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    ):
        raise ValueError("Invalid release identity")
    detail = deploy.image_detail(sha)
    if detail is None or detail.get("imageDigest") != digest:
        raise ValueError("ECR immutable tag and task definition mismatch")
    manifest_response = deploy.aws(
        "ecr",
        "batch-get-image",
        "--repository-name",
        deploy.NAME,
        "--image-ids",
        f"imageDigest={digest}",
    )
    if (
        manifest_response.get("failures")
        or len(manifest_response.get("images", [])) != 1
    ):
        raise ValueError("Missing ECR release manifest")
    manifest = json.loads(manifest_response["images"][0]["imageManifest"])
    platform = {
        item["digest"]
        for item in manifest.get("manifests", [])
        if item.get("platform") == {"os": "linux", "architecture": "amd64"}
    }
    if (
        manifest.get("mediaType") == "application/vnd.oci.image.index.v1+json"
        and len(platform) != 1
    ):
        raise ValueError("Expected one linux/amd64 manifest")
    for task in tasks:
        observed = task["containers"][0].get("imageDigest")
        if observed not in ({digest} | platform):
            raise ValueError("Running task OCI digest mismatch")
    entries = [
        entry
        for entry in registry["protected_images"]
        if entry.get("git_sha") == sha
        and entry.get("tag") == sha
        and entry.get("index_digest", entry.get("index_or_manifest_digest")) == digest
    ]
    if len(entries) != 1 or not entries[0].get("health_evidence"):
        raise ValueError("No matching operator release evidence")
    evidence = entries[0].get("release_evidence", {})
    if (
        evidence.get("outcome") != "SUCCESS"
        or evidence.get("git_sha") != sha
        or evidence.get("image_digest") != digest
        or not evidence.get("source")
    ):
        raise ValueError("Deployment differs from accepted release evidence")
    return {
        "status": "PASS",
        "ssm_template_revision": parameter.rsplit(":", 1)[-1],
        "service_revision": current["taskDefinition"].rsplit(":", 1)[-1],
        "release_change_expected": parameter != current["taskDefinition"],
        "git_sha": sha,
        "index_or_manifest_digest": digest,
        "platform_digests": sorted(platform),
        "running_tasks": len(tasks),
        "ecs_image_digests": sorted(
            {task["containers"][0]["imageDigest"] for task in tasks}
        ),
        "evidence": entries[0]["health_evidence"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile")
    parser.add_argument(
        "--registry",
        type=Path,
        default=Path(".workspace/context/protected-images.json"),
    )
    args = parser.parse_args()
    if args.profile:
        os.environ["AWS_PROFILE"] = args.profile
    try:
        print(json.dumps(check(json.loads(args.registry.read_text())), sort_keys=True))
        return 0
    except (KeyError, IndexError, ValueError, RuntimeError, OSError) as error:
        print(f"Drift audit failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
