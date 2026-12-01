"""Deploy a verified OCI artifact to the single approved ECS service."""

import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from oci_artifact import verify

REGION = "eu-north-1"
NAME = "cicd-thesis-dev"
PARAMETER = "/cicd-thesis/dev/bootstrap-task-definition-arn"
SKOPEO = "quay.io/skopeo/stable@sha256:99093db6a83ff6fb3b57e348b6f9f7e5100098fa3cb5d9aa23a86099b479e528"
SHA_PATTERN = re.compile(r"[0-9a-f]{40}\Z")
EXCLUDED_TD = {
    "taskDefinitionArn",
    "revision",
    "status",
    "requiresAttributes",
    "compatibilities",
    "registeredAt",
    "registeredBy",
    "deregisteredAt",
}


def command(*args: str, input_text: str | None = None) -> str:
    result = subprocess.run(
        args, input=input_text, text=True, capture_output=True, check=False
    )
    if result.returncode:
        raise RuntimeError(
            f"Command failed: {args[0]} {args[1] if len(args) > 1 else ''}"
        )
    return result.stdout.strip()


def aws(*args: str) -> dict:
    return json.loads(command("aws", *args, "--region", REGION, "--output", "json"))


def assert_current_sha(sha: str) -> None:
    current = github_json("branches/main")["commit"]["sha"]
    if current != sha:
        raise ValueError("Workflow SHA is no longer current main")


def github_json(path: str) -> dict:
    token = os.environ["GITHUB_TOKEN"]
    request = urllib.request.Request(
        f"https://api.github.com/repos/marchewadm/cicd-thesis/{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def normalized_td(td: dict) -> dict:
    """Compare all registrable fields except image and GIT_SHA release fields."""
    value = {key: item for key, item in td.items() if key not in EXCLUDED_TD}
    value = json.loads(json.dumps(value))
    for container in value["containerDefinitions"]:
        container.pop("image", None)
        container["environment"] = sorted(
            (
                item
                for item in container.get("environment", [])
                if item["name"] != "GIT_SHA"
            ),
            key=lambda item: item["name"],
        )
    return value


def task_definition(value: str) -> dict:
    return aws("ecs", "describe-task-definition", "--task-definition", value)[
        "taskDefinition"
    ]


def service() -> dict:
    services = aws("ecs", "describe-services", "--cluster", NAME, "--services", NAME)[
        "services"
    ]
    if len(services) != 1 or services[0]["status"] != "ACTIVE":
        raise ValueError("Application service is absent")
    return services[0]


def tasks() -> list[dict]:
    arns = aws("ecs", "list-tasks", "--cluster", NAME, "--service-name", NAME)[
        "taskArns"
    ]
    if not arns:
        return []
    return aws("ecs", "describe-tasks", "--cluster", NAME, "--tasks", *arns)["tasks"]


def preflight() -> tuple[dict, dict, str]:
    parameter = aws("ssm", "get-parameter", "--name", PARAMETER)["Parameter"]["Value"]
    if not re.fullmatch(
        r"arn:aws:ecs:eu-north-1:[0-9]{12}:task-definition/cicd-thesis-dev:[0-9]+",
        parameter,
    ):
        raise ValueError("Invalid bootstrap task definition ARN")
    baseline = task_definition(parameter)
    current_service = service()
    configuration = current_service.get("deploymentConfiguration", {})
    if (
        current_service.get("launchType") != "FARGATE"
        or configuration.get("minimumHealthyPercent") != 100
        or configuration.get("maximumPercent") != 200
        or configuration.get("deploymentCircuitBreaker", {}).get("enable") is not True
        or configuration.get("deploymentCircuitBreaker", {}).get("rollback") is not True
        or current_service.get("networkConfiguration", {})
        .get("awsvpcConfiguration", {})
        .get("assignPublicIp")
        != "ENABLED"
        or len(current_service.get("loadBalancers", [])) != 1
    ):
        raise ValueError("ECS service configuration drift")
    deployments = current_service["deployments"]
    if (
        len(deployments) != 1
        or deployments[0]["status"] != "PRIMARY"
        or deployments[0].get("rolloutState") != "COMPLETED"
        or current_service["desiredCount"] != 1
        or current_service["runningCount"] != 1
        or current_service["pendingCount"] != 0
    ):
        raise ValueError("Service is not steady before deployment")
    current = task_definition(current_service["taskDefinition"])
    if normalized_td(current) != normalized_td(baseline):
        raise ValueError("Task definition configuration drift")
    running = tasks()
    if len(running) != 1 or any(
        t["lastStatus"] != "RUNNING"
        or t["taskDefinitionArn"] != current_service["taskDefinition"]
        for t in running
    ):
        raise ValueError("Running task drift")
    image = current["containerDefinitions"][0]["image"]
    old_digest = image.rsplit("@", 1)[-1]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", old_digest):
        raise ValueError("Existing release is not pinned by digest")
    old_sha = next(
        (
            item["value"]
            for item in current["containerDefinitions"][0]["environment"]
            if item["name"] == "GIT_SHA"
        ),
        None,
    )
    if not isinstance(old_sha, str) or not SHA_PATTERN.fullmatch(old_sha):
        raise ValueError("Existing release SHA is invalid")
    detail = image_detail(old_sha)
    if detail is None or detail["imageDigest"] != old_digest:
        raise ValueError("Existing release ECR tag mismatch")
    manifest = aws(
        "ecr",
        "batch-get-image",
        "--repository-name",
        NAME,
        "--image-ids",
        f"imageDigest={old_digest}",
    )["images"]
    if len(manifest) != 1:
        raise ValueError("Existing release manifest is unavailable")
    document = json.loads(manifest[0]["imageManifest"])
    platform = {old_digest}
    if document.get("mediaType") == "application/vnd.oci.image.index.v1+json":
        platform.update(
            item["digest"]
            for item in document["manifests"]
            if item.get("platform") == {"os": "linux", "architecture": "amd64"}
        )
    if running[0]["containers"][0].get("imageDigest") not in platform:
        raise ValueError("Existing task image digest mismatch")
    smoke_group_and_dns()
    return baseline, current_service, old_digest


def repository(account: str) -> str:
    if not re.fullmatch(r"[0-9]{12}", account):
        raise ValueError("Invalid AWS account")
    return f"{account}.dkr.ecr.{REGION}.amazonaws.com/{NAME}"


def image_detail(sha: str) -> dict | None:
    result = subprocess.run(
        (
            "aws",
            "ecr",
            "describe-images",
            "--repository-name",
            NAME,
            "--image-ids",
            f"imageTag={sha}",
            "--region",
            REGION,
            "--output",
            "json",
        ),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        if "ImageNotFoundException" in result.stderr:
            return None
        raise RuntimeError("ECR image inspection failed")
    result = json.loads(result.stdout)
    details = result.get("imageDetails", [])
    return details[0] if details else None


def publish(archive: Path, sha: str, digests: dict[str, str], repo: str) -> str:
    existing = image_detail(sha)
    if existing is not None:
        if existing["imageDigest"] != digests["index_digest"]:
            raise ValueError("Existing immutable tag has another digest")
        verify_ecr_graph(digests)
        return existing["imageDigest"]
    password = command("aws", "ecr", "get-login-password", "--region", REGION)
    auth_dir = Path(os.environ["RUNNER_TEMP"]) / "ecr-auth"
    auth_dir.mkdir(mode=0o700, exist_ok=True)
    try:
        command(
            "docker",
            "--config",
            str(auth_dir),
            "login",
            "--username",
            "AWS",
            "--password-stdin",
            repo.split("/")[0],
            input_text=password,
        )
        command(
            "docker",
            "run",
            "--rm",
            "-v",
            f"{archive.parent}:/work:ro",
            "-v",
            f"{auth_dir}:/auth:ro",
            "-e",
            "REGISTRY_AUTH_FILE=/auth/config.json",
            SKOPEO,
            "copy",
            "--all",
            "--preserve-digests",
            "oci-archive:/work/image.oci.tar",
            f"docker://{repo}:{sha}",
        )
    finally:
        for path in auth_dir.glob("*"):
            path.unlink()
        auth_dir.rmdir()
    published = image_detail(sha)
    if published is None or published["imageDigest"] != digests["index_digest"]:
        raise ValueError("ECR index digest mismatch after publication")
    verify_ecr_graph(digests)
    return published["imageDigest"]


def verify_ecr_graph(digests: dict[str, str]) -> None:
    expected = {
        digests["index_digest"],
        digests["platform_digest"],
        digests["attestation_digest"],
    }
    result = aws(
        "ecr",
        "batch-get-image",
        "--repository-name",
        NAME,
        "--image-ids",
        *(f"imageDigest={digest}" for digest in expected),
    )
    observed = {item["imageId"]["imageDigest"] for item in result["images"]}
    if observed != expected or result.get("failures"):
        raise ValueError("ECR OCI graph is incomplete")


def register(baseline: dict, repo: str, digest: str, sha: str) -> str:
    definition = {
        key: value for key, value in baseline.items() if key not in EXCLUDED_TD
    }
    definition = json.loads(json.dumps(definition))
    containers = definition["containerDefinitions"]
    if len(containers) != 1 or containers[0]["name"] != "app":
        raise ValueError("Unexpected container definition")
    containers[0]["image"] = f"{repo}@{digest}"
    for item in containers[0]["environment"]:
        if item["name"] == "GIT_SHA":
            item["value"] = sha
            break
    else:
        raise ValueError("GIT_SHA is absent")
    path = Path(os.environ["RUNNER_TEMP"]) / "task-definition.json"
    path.write_text(json.dumps(definition))
    return aws("ecs", "register-task-definition", "--cli-input-json", f"file://{path}")[
        "taskDefinition"
    ]["taskDefinitionArn"]


def stable(td_arn: str, platform_digest: str, index_digest: str) -> tuple[float, str]:
    start = time.monotonic()
    deadline = start + 600
    while time.monotonic() < deadline:
        current = service()
        deployments = current["deployments"]
        if any(d.get("rolloutState") == "FAILED" for d in deployments):
            raise RuntimeError("ECS deployment failed or rolled back")
        if (
            len(deployments) == 1
            and deployments[0]["taskDefinition"] == td_arn
            and deployments[0].get("rolloutState") == "COMPLETED"
            and current["taskDefinition"] == td_arn
            and current["desiredCount"] == 1
            and current["runningCount"] == 1
            and current["pendingCount"] == 0
        ):
            running = tasks()
            if (
                len(running) == 1
                and running[0]["taskDefinitionArn"] == td_arn
                and running[0]["lastStatus"] == "RUNNING"
            ):
                observed = running[0]["containers"][0].get("imageDigest")
                # ECS may report the platform manifest rather than the OCI index.
                if observed not in {platform_digest, index_digest}:
                    raise ValueError("ECS task imageDigest differs from OCI digests")
                targets = aws("elbv2", "describe-target-groups", "--names", NAME)[
                    "TargetGroups"
                ]
                if len(targets) != 1:
                    raise ValueError("Target group is absent")
                health = aws(
                    "elbv2",
                    "describe-target-health",
                    "--target-group-arn",
                    targets[0]["TargetGroupArn"],
                )["TargetHealthDescriptions"]
                addresses = [
                    detail["value"]
                    for attachment in running[0].get("attachments", [])
                    for detail in attachment.get("details", [])
                    if detail.get("name") == "privateIPv4Address"
                ]
                if (
                    len(addresses) != 1
                    or len(health) != 1
                    or health[0]["Target"]["Id"] != addresses[0]
                    or health[0]["TargetHealth"]["State"] != "healthy"
                ):
                    time.sleep(10)
                    continue
                return time.monotonic() - start, observed
        time.sleep(10)
    raise TimeoutError("ECS stabilization timed out")


def smoke_group_and_dns() -> tuple[str, str]:
    result = aws("elbv2", "describe-load-balancers", "--names", NAME)["LoadBalancers"]
    if len(result) != 1 or result[0]["State"]["Code"] != "active":
        raise ValueError("ALB is not active")
    dns = result[0]["DNSName"]
    groups = result[0]["SecurityGroups"]
    if len(groups) != 2:
        raise ValueError("Unexpected ALB security groups")
    rules = aws(
        "ec2",
        "describe-security-group-rules",
        "--filters",
        f"Name=group-id,Values={','.join(groups)}",
    )["SecurityGroupRules"]
    empty_groups = [
        group
        for group in groups
        if not any(item["GroupId"] == group and not item["IsEgress"] for item in rules)
    ]
    if len(empty_groups) != 1:
        raise ValueError("Cannot identify empty smoke security group")
    return empty_groups[0], dns


def smoke(sha: str, run_id: str) -> dict:
    group, dns = smoke_group_and_dns()
    with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=5) as response:
        cidr = f"{response.read().decode().strip()}/32"
    if (
        not isinstance(ipaddress.ip_network(cidr), ipaddress.IPv4Network)
        or not ipaddress.ip_network(cidr).network_address.is_global
    ):
        raise ValueError("Runner address is not public IPv4")
    function = "cicd-thesis-dev-smoke-gate"
    payload = json.dumps({"run_id": run_id, "cidr_ipv4": cidr})
    result_path = Path(os.environ["RUNNER_TEMP"]) / "smoke-gate.json"
    invocation = aws(
        "lambda",
        "invoke",
        "--function-name",
        function,
        "--payload",
        payload,
        "--cli-binary-format",
        "raw-in-base64-out",
        str(result_path),
    )
    if invocation.get("FunctionError"):
        raise RuntimeError("Smoke Gate Lambda failed")
    rule = json.loads(result_path.read_text())
    rule_id = rule["rule_id"]
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://{dns}/health", timeout=5
                ) as response:
                    health_ok = (
                        response.status == 200
                        and json.load(response).get("status") == "ok"
                    )
                version_requested_at = datetime.now(UTC)
                with urllib.request.urlopen(
                    f"http://{dns}/version", timeout=5
                ) as response:
                    version_ok = (
                        response.status == 200
                        and json.load(response).get("git_sha") == sha
                    )
                if health_ok and version_ok:
                    verified_at = datetime.now(UTC)
                    try:
                        print(
                            json.dumps(
                                {
                                    "event": "deployment_verified",
                                    "verified_at_utc": verified_at.isoformat(),
                                    "sha": sha,
                                    "run_id": run_id,
                                    "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                                    "version_requested_at_utc": (
                                        version_requested_at.isoformat()
                                    ),
                                    "version_http_date": response.getheader("Date"),
                                },
                                sort_keys=True,
                            ),
                            flush=True,
                        )
                    except OSError:
                        # A missing measurement must not fail the smoke test.
                        pass
                    return {"rule_id": rule_id, "health": 200, "version_sha": sha}
            except (urllib.error.URLError, ValueError, TimeoutError):
                pass
            time.sleep(5)
        raise TimeoutError("HTTP smoke test timed out")
    finally:
        # The independent scheduled cleanup covers loss of this runner.
        rules = aws(
            "ec2",
            "describe-security-group-rules",
            "--filters",
            f"Name=group-id,Values={group}",
        )["SecurityGroupRules"]
        if any(item.get("SecurityGroupRuleId") == rule_id for item in rules):
            aws(
                "ec2",
                "revoke-security-group-ingress",
                "--group-id",
                group,
                "--security-group-rule-ids",
                rule_id,
            )
        for _ in range(12):
            rules = aws(
                "ec2",
                "describe-security-group-rules",
                "--filters",
                f"Name=group-id,Values={group}",
            )["SecurityGroupRules"]
            if not any(not item["IsEgress"] for item in rules):
                break
            time.sleep(2)
        else:
            raise RuntimeError("Smoke ingress remains after cleanup")


def main() -> None:
    def interrupted(_signum: int, _frame: object) -> None:
        raise InterruptedError("Deployment cancelled")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    sha = os.environ["GITHUB_SHA"]
    if not SHA_PATTERN.fullmatch(sha) or os.environ["GITHUB_REF"] != "refs/heads/main":
        raise ValueError("Unqualified deployment event")
    assert_current_sha(sha)
    archive = Path(os.environ["RUNNER_TEMP"]) / "image.oci.tar"
    digests = verify(archive, archive.with_name("image.oci.tar.sha256"), sha)
    baseline, current, old_digest = preflight()
    account = aws("sts", "get-caller-identity")["Account"]
    repo = repository(account)
    digest = publish(archive, sha, digests, repo)
    td_arn = register(baseline, repo, digest, sha)
    aws(
        "ecs",
        "update-service",
        "--cluster",
        NAME,
        "--service",
        NAME,
        "--task-definition",
        td_arn,
    )
    seconds, observed_digest = stable(td_arn, digests["platform_digest"], digest)
    report = smoke(sha, os.environ["GITHUB_RUN_ID"])
    print(
        json.dumps(
            {
                "sha": sha,
                "run_id": os.environ["GITHUB_RUN_ID"],
                "old_digest": old_digest,
                "index_digest": digest,
                "platform_digest": digests["platform_digest"],
                "ecs_image_digest": observed_digest,
                "task_definition": td_arn,
                "stabilization_seconds": round(seconds, 1),
                "smoke": report,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Deployment failed: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
