"""Audit protected ECR manifests without changing the repository."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REGION = "eu-north-1"
NAME = "cicd-thesis-dev"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")


def aws(*args: str, profile: str | None = None) -> dict:
    command = ["aws", *args, "--region", REGION, "--output", "json"]
    if profile:
        command.extend(("--profile", profile))
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode:
        reason = (
            "ParameterNotFound" if "ParameterNotFound" in result.stderr else "unknown"
        )
        raise RuntimeError(f"AWS read failed: {args[0]} {args[1]} ({reason})")
    return json.loads(result.stdout)


def inventory(profile: str | None = None) -> tuple[dict, dict, dict]:
    repository = aws(
        "ecr", "describe-repositories", "--repository-names", NAME, profile=profile
    )["repositories"][0]
    policy = json.loads(
        aws("ecr", "get-lifecycle-policy", "--repository-name", NAME, profile=profile)[
            "lifecyclePolicyText"
        ]
    )
    details = aws("ecr", "describe-images", "--repository-name", NAME, profile=profile)[
        "imageDetails"
    ]
    images = {}
    for detail in details:
        digest = detail["imageDigest"]
        response = aws(
            "ecr",
            "batch-get-image",
            "--repository-name",
            NAME,
            "--image-ids",
            f"imageDigest={digest}",
            profile=profile,
        )
        if response.get("failures") or len(response.get("images", [])) != 1:
            raise ValueError("ECR manifest graph is incomplete")
        images[digest] = {
            "tags": detail.get("imageTags", []),
            "manifest": json.loads(response["images"][0]["imageManifest"]),
        }
    return repository, policy, images


def children(manifest: dict) -> set[str]:
    if manifest.get("mediaType") not in {
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    }:
        return set()
    digests = {item.get("digest") for item in manifest.get("manifests", [])}
    if not all(isinstance(item, str) and DIGEST.fullmatch(item) for item in digests):
        raise ValueError("Invalid OCI child digest")
    return digests


def audit(
    registry: dict,
    repository: dict,
    policy: dict,
    images: dict,
    service: dict | None = None,
    task_digests: set[str] | None = None,
    template_digest: str | None = None,
) -> dict:
    if (
        registry.get("schema_version") != 1
        or registry.get("region") != REGION
        or registry.get("environment") != "dev"
    ):
        raise ValueError("Invalid protection registry")
    if not registry.get("protected_images"):
        raise ValueError("Protection registry is empty")
    if repository.get("imageTagMutability") != "IMMUTABLE":
        raise ValueError("ECR tags are not immutable")
    rules = policy.get("rules", [])
    if (
        len(rules) != 1
        or rules[0].get("selection")
        != {
            "tagStatus": "untagged",
            "countType": "sinceImagePushed",
            "countUnit": "days",
            "countNumber": 30,
        }
        or rules[0].get("action") != {"type": "expire"}
    ):
        raise ValueError("Unexpected ECR lifecycle policy")
    protected = set()
    reasons = {}
    uncertain = set()
    for entry in registry.get("protected_images", []):
        sha, tag = entry.get("git_sha"), entry.get("tag")
        root = entry.get("index_digest", entry.get("index_or_manifest_digest"))
        if (
            not isinstance(sha, str)
            or not SHA.fullmatch(sha)
            or tag != sha
            or not isinstance(root, str)
            or not DIGEST.fullmatch(root)
            or not entry.get("roles")
        ):
            raise ValueError("Invalid protected image entry")
        if root not in images or tag not in images[root]["tags"]:
            uncertain.add(root)
        else:
            protected.add(root)
            reasons.setdefault(root, []).extend(entry["roles"])
        for key in ("platform_digest", "attestation_digest"):
            value = entry.get(key)
            if value:
                if value not in images:
                    uncertain.add(value)
                else:
                    protected.add(value)
                    reasons.setdefault(value, []).append(f"{tag}:{key}")
    for entry in registry.get("in_flight", []):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("git_sha"), str)
            or not SHA.fullmatch(entry["git_sha"])
        ):
            raise ValueError("Invalid in-flight entry")
        for digest, image in images.items():
            if entry["git_sha"] in image["tags"]:
                protected.add(digest)
                reasons.setdefault(digest, []).append("IN_FLIGHT")
    for digest in task_digests or set():
        if digest in images:
            protected.add(digest)
            reasons.setdefault(digest, []).append("RUNNING_TASK")
        else:
            uncertain.add(digest)
    if template_digest:
        if template_digest in images:
            protected.add(template_digest)
            reasons.setdefault(template_digest, []).append("SSM_TEMPLATE")
        else:
            uncertain.add(template_digest)
    if service and service.get("task_definition_digest"):
        digest = service["task_definition_digest"]
        if digest in images:
            protected.add(digest)
            reasons.setdefault(digest, []).append("SERVICE")
        else:
            uncertain.add(digest)
    edges = {digest: children(image["manifest"]) for digest, image in images.items()}
    changed = True
    while changed:
        changed = False
        for parent, descendants in edges.items():
            if parent in protected:
                for child in descendants:
                    if child not in images:
                        uncertain.add(child)
                    elif child not in protected:
                        protected.add(child)
                        reasons.setdefault(child, []).append(f"OCI_CHILD_OF:{parent}")
                        changed = True
            elif descendants & protected:
                protected.add(parent)
                reasons.setdefault(parent, []).append("OCI_PARENT_OF_PROTECTED")
                changed = True
    # An incomplete graph or missing runtime evidence makes every unprotected image UNKNOWN.
    complete = not uncertain and (service is None or task_digests is not None)
    rows = [
        {
            "digest": digest,
            "tags": image["tags"],
            "classification": "PROTECTED"
            if digest in protected
            else "CANDIDATE"
            if complete
            else "UNKNOWN",
            "reasons": sorted(set(reasons.get(digest, []))),
        }
        for digest, image in sorted(images.items())
    ]
    return {
        "application_present": service is not None,
        "complete": complete,
        "missing_digests": sorted(uncertain),
        "images": rows,
        "candidate_is_deletion_approval": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--registry",
        type=Path,
        default=Path(".workspace/context/protected-images.json"),
    )
    parser.add_argument("--profile")
    args = parser.parse_args()
    try:
        registry = json.loads(args.registry.read_text())
        repository, policy, images = inventory(args.profile)
        services = aws(
            "ecs",
            "describe-services",
            "--cluster",
            NAME,
            "--services",
            NAME,
            profile=args.profile,
        )["services"]
        service = None
        task_digests = None
        template_digest = None
        if not services or services[0].get("status") != "ACTIVE":
            orphan_arns = aws(
                "ecs", "list-tasks", "--cluster", NAME, profile=args.profile
            )["taskArns"]
            task_digests = set()
            if orphan_arns:
                orphan_tasks = aws(
                    "ecs",
                    "describe-tasks",
                    "--cluster",
                    NAME,
                    "--tasks",
                    *orphan_arns,
                    profile=args.profile,
                )
                if orphan_tasks.get("failures") or len(orphan_tasks["tasks"]) != len(
                    orphan_arns
                ):
                    raise ValueError("Incomplete ECS task inventory")
                task_digests = {
                    task["containers"][0]["imageDigest"]
                    for task in orphan_tasks["tasks"]
                }
        if services and services[0].get("status") == "ACTIVE":
            current = services[0]
            deployment_digests = set()
            for deployment in current.get("deployments", []):
                deployment_td = aws(
                    "ecs",
                    "describe-task-definition",
                    "--task-definition",
                    deployment["taskDefinition"],
                    profile=args.profile,
                )["taskDefinition"]
                deployment_digests.add(
                    deployment_td["containerDefinitions"][0]["image"].rsplit("@", 1)[-1]
                )
            td = aws(
                "ecs",
                "describe-task-definition",
                "--task-definition",
                current["taskDefinition"],
                profile=args.profile,
            )["taskDefinition"]
            service = {
                "task_definition_digest": td["containerDefinitions"][0]["image"].rsplit(
                    "@", 1
                )[-1]
            }
            arns = aws(
                "ecs",
                "list-tasks",
                "--cluster",
                NAME,
                "--service-name",
                NAME,
                profile=args.profile,
            )["taskArns"]
            task_digests = deployment_digests
            if arns:
                tasks = aws(
                    "ecs",
                    "describe-tasks",
                    "--cluster",
                    NAME,
                    "--tasks",
                    *arns,
                    profile=args.profile,
                )
                if tasks.get("failures") or len(tasks["tasks"]) != len(arns):
                    raise ValueError("Incomplete ECS task inventory")
                task_digests |= {
                    task["containers"][0]["imageDigest"] for task in tasks["tasks"]
                }
        try:
            parameter = aws(
                "ssm",
                "get-parameter",
                "--name",
                "/cicd-thesis/dev/bootstrap-task-definition-arn",
                profile=args.profile,
            )["Parameter"]["Value"]
            template = aws(
                "ecs",
                "describe-task-definition",
                "--task-definition",
                parameter,
                profile=args.profile,
            )["taskDefinition"]
            template_digest = template["containerDefinitions"][0]["image"].rsplit(
                "@", 1
            )[-1]
        except RuntimeError as error:
            if service is not None or "ParameterNotFound" not in str(error):
                raise
        print(
            json.dumps(
                audit(
                    registry,
                    repository,
                    policy,
                    images,
                    service,
                    task_digests,
                    template_digest,
                ),
                sort_keys=True,
            )
        )
        return 0
    except (
        KeyError,
        IndexError,
        ValueError,
        RuntimeError,
        OSError,
        json.JSONDecodeError,
    ) as error:
        print(f"Audit inconclusive: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
