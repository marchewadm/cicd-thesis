"""Guard controlled plans and separately approved applies for the dev application."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "terraform/environments/dev/application"
OVERRIDE = MODULE / "destroy_override.tf"
ADDRESSES = {
    "aws_ecs_service.app",
    "aws_ecs_task_definition.bootstrap",
    "aws_lb.app",
    "aws_lb_listener.http",
    "aws_lb_target_group.app",
    "aws_ssm_parameter.bootstrap_task_definition",
}
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
OVERRIDE_TEXT = """resource "aws_ecs_service" "app" {
  lifecycle {
    prevent_destroy = false
    ignore_changes  = [task_definition]
  }
}
"""


def run(*command: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Command failed: {command[0]} {command[1]}")
    return result.stdout


def aws(env: dict[str, str], *args: str) -> dict:
    return json.loads(
        run(
            "aws",
            *args,
            "--profile",
            "thesis-dev",
            "--region",
            "eu-north-1",
            "--output",
            "json",
            env=env,
        )
    )


def gh(*args: str) -> dict:
    binary = shutil.which("gh") or shutil.which("gh.exe")
    if not binary:
        raise RuntimeError("GitHub CLI is required to verify the CD lock")
    return json.loads(run(binary, "api", *args))


def validate_registry(path: Path, protected_path: Path) -> dict:
    selected = json.loads(path.read_text())
    protected = json.loads(protected_path.read_text())
    if any(
        (
            selected.get("schema_version") != 1,
            selected.get("environment") != "dev",
            selected.get("region") != "eu-north-1",
            selected.get("platform") != "linux/amd64",
            not isinstance(selected.get("git_sha"), str)
            or not SHA.fullmatch(selected["git_sha"]),
            not isinstance(selected.get("index_digest"), str)
            or not DIGEST.fullmatch(selected["index_digest"]),
            not isinstance(selected.get("platform_digest"), str)
            or not DIGEST.fullmatch(selected["platform_digest"]),
            not selected.get("verified_at_utc"),
            not selected.get("health_evidence", {}).get("status") == 200,
            not selected.get("version_evidence", {}).get("status") == 200,
            not selected.get("provenance", {}).get("source"),
        )
    ):
        raise ValueError("Incomplete recreation registry")
    if (
        selected.get("image_tag") != selected["git_sha"]
        or selected["version_evidence"].get("git_sha") != selected["git_sha"]
        or selected["provenance"].get("ecr_index_digest") != selected["index_digest"]
        or protected.get("schema_version") != 1
        or protected.get("environment") != "dev"
        or protected.get("region") != "eu-north-1"
    ):
        raise ValueError("Recreation identity mismatch")
    matches = [
        image
        for image in protected.get("protected_images", [])
        if image.get("git_sha") == selected["git_sha"]
        and image.get("tag") == selected["image_tag"]
        and image.get("index_digest", image.get("index_or_manifest_digest"))
        == selected["index_digest"]
        and image.get("platform_digest") == selected["platform_digest"]
        and "RECREATE" in image.get("roles", [])
        and image.get("release_evidence", {}).get("outcome") == "SUCCESS"
    ]
    if len(matches) != 1 or selected["git_sha"] not in protected.get(
        "verified_recreate_images", []
    ):
        raise ValueError("Selected release is not independently protected")
    return selected


def verify_cd_lock() -> None:
    repository = "repos/marchewadm/cicd-thesis"
    response = gh(f"{repository}/actions/variables?per_page=100")
    variables = response.get("variables", [])
    if response.get("total_count") != len(variables):
        raise ValueError("GitHub deployment gate inventory is incomplete")
    if any(
        item.get("name") in {"CD_ENABLED", "DEPLOY_ENABLED", "SEC_TEST_ENABLED"}
        for item in variables
    ):
        raise ValueError("A deployment gate is configured")
    for status in ("queued", "in_progress", "waiting", "requested", "pending"):
        response = gh(f"{repository}/actions/runs?status={status}&per_page=1")
        if response.get("total_count") != 0:
            raise ValueError("A workflow is active or queued")


def verify_aws(mode: str, selected: dict, env: dict[str, str]) -> None:
    identity = aws(env, "sts", "get-caller-identity")
    if not re.fullmatch(r"[0-9]{12}", identity.get("Account", "")):
        raise ValueError("AWS identity unavailable")
    groups = aws(
        env,
        "ec2",
        "describe-security-groups",
        "--filters",
        "Name=group-name,Values=cicd-thesis-dev-smoke",
    )["SecurityGroups"]
    if len(groups) != 1 or groups[0].get("IpPermissions"):
        raise ValueError("Smoke security group is not empty")
    services = aws(
        env,
        "ecs",
        "describe-services",
        "--cluster",
        "cicd-thesis-dev",
        "--services",
        "cicd-thesis-dev",
    )["services"]
    active = [service for service in services if service.get("status") == "ACTIVE"]
    if mode == "destroy":
        if len(active) != 1:
            raise ValueError("Expected one active application service")
        service = active[0]
        if (
            service.get("desiredCount"),
            service.get("runningCount"),
            service.get("pendingCount"),
        ) != (1, 1, 0):
            raise ValueError("Application service is not stable")
        deployments = service.get("deployments", [])
        if len(deployments) != 1 or deployments[0].get("rolloutState") != "COMPLETED":
            raise ValueError("Application deployment is active")
        audit = json.loads(
            run(
                sys.executable,
                str(ROOT / "scripts/audit-deployment-drift.py"),
                "--profile",
                "thesis-dev",
                env=env,
            )
        )
        if (
            audit.get("status") != "PASS"
            or audit.get("git_sha") != selected["git_sha"]
            or audit.get("index_or_manifest_digest") != selected["index_digest"]
        ):
            raise ValueError("Deployment drift or release identity mismatch")
    else:
        if active:
            raise ValueError("Application service still exists")
        tasks = aws(env, "ecs", "list-tasks", "--cluster", "cicd-thesis-dev")
        if tasks.get("taskArns"):
            raise ValueError("Application tasks still exist")
        load_balancers = aws(env, "elbv2", "describe-load-balancers")
        if any(
            item.get("LoadBalancerName") == "cicd-thesis-dev"
            for item in load_balancers.get("LoadBalancers", [])
        ):
            raise ValueError("Application ALB still exists")
    audit = json.loads(
        run(
            sys.executable,
            str(ROOT / "scripts/audit-ecr-images.py"),
            "--profile",
            "thesis-dev",
            env=env,
        )
    )
    rows = audit.get("images", [])
    protected_digests = {
        row.get("digest") for row in rows if row.get("classification") == "PROTECTED"
    }
    if (
        not audit.get("complete")
        or not {selected["index_digest"], selected["platform_digest"]}
        <= protected_digests
    ):
        raise ValueError("Protected image audit is incomplete")


def state_addresses(env: dict[str, str]) -> set[str]:
    return {
        line
        for line in run(
            "terraform", f"-chdir={MODULE}", "state", "list", env=env
        ).splitlines()
        if not line.startswith("data.")
    }


def inspect_plan(plan: Path, mode: str, env: dict[str, str]) -> dict:
    payload = json.loads(
        run("terraform", f"-chdir={MODULE}", "show", "-json", str(plan), env=env)
    )
    changes = [
        item
        for item in payload.get("resource_changes", [])
        if item.get("mode") == "managed"
        and item.get("change", {}).get("actions") != ["no-op"]
    ]
    expected = ["delete"] if mode == "destroy" else ["create"]
    if (
        len(changes) != len(ADDRESSES)
        or {item.get("address") for item in changes} != ADDRESSES
        or any(item["change"]["actions"] != expected for item in changes)
    ):
        raise ValueError("Unexpected application plan scope")
    return {
        "mode": mode,
        "resources": sorted(ADDRESSES),
        "actions": expected,
        "sha256": hashlib.sha256(plan.read_bytes()).hexdigest(),
    }


def make_env(profile: str, region: str, environment: str) -> dict[str, str]:
    if (profile, region, environment) != ("thesis-dev", "eu-north-1", "dev"):
        raise ValueError("Unexpected environment, profile or region")
    return {
        **os.environ,
        "AWS_PROFILE": profile,
        "AWS_REGION": region,
        "AWS_DEFAULT_REGION": region,
        "TF_IN_AUTOMATION": "1",
    }


def confirm_plan(expected_sha256: str, supplied_sha256: str | None) -> None:
    if supplied_sha256 is None:
        if sys.stdin is None or not sys.stdin.isatty():
            raise ValueError(
                "Interactive stdin is unavailable; provide --confirm-plan-sha256"
            )
        try:
            supplied_sha256 = input(
                f"Type {expected_sha256} to execute the reviewed plan: "
            ).strip()
        except (EOFError, KeyboardInterrupt) as error:
            raise ValueError("Plan confirmation was interrupted") from error
    if not re.fullmatch(r"[0-9a-f]{64}", supplied_sha256):
        raise ValueError("A full SHA-256 plan confirmation is required")
    if supplied_sha256 != expected_sha256:
        raise ValueError("Plan confirmation does not match the reviewed plan")


def execute(mode: str, args: argparse.Namespace) -> dict:
    env = make_env(args.profile, args.region, args.environment)
    selected = validate_registry(args.recreate_registry, args.protected_registry)
    plan = args.plan_file.resolve()
    if not plan.is_relative_to(MODULE / ".terraform") or plan.suffix != ".tfplan":
        raise ValueError("Plan must be an ignored .tfplan in the application module")
    overrides = [
        path
        for pattern in (
            "override.tf",
            "override.tf.json",
            "*_override.tf",
            "*_override.tf.json",
        )
        for path in MODULE.glob(pattern)
    ]
    if overrides:
        raise ValueError("A Terraform override remains; inspect and remove it first")
    if run("git", "status", "--porcelain", "--", str(MODULE)).strip():
        raise ValueError("Application module has uncommitted changes")
    verify_cd_lock()
    verify_aws(mode, selected, env)
    expected_state = ADDRESSES if mode == "destroy" else set()
    if state_addresses(env) != expected_state:
        raise ValueError("Application state drift")
    if args.action == "plan":
        if args.confirm_plan_sha256 is not None:
            raise ValueError("Plan confirmation applies only to saved-plan execution")
        if plan.exists():
            raise ValueError("Plan file already exists")
        variables = (
            "-var=state_bucket_name=" + args.state_bucket_name,
            "-var=bootstrap_git_sha=" + selected["git_sha"],
            "-var=bootstrap_image_digest=" + selected["index_digest"],
        )
        try:
            if mode == "destroy":
                if run("git", "check-ignore", str(OVERRIDE)).strip() == "":
                    raise ValueError("Destroy override is not ignored by Git")
                OVERRIDE.write_text(OVERRIDE_TEXT)
            run("terraform", f"-chdir={MODULE}", "validate", env=env)
            command = [
                "terraform",
                f"-chdir={MODULE}",
                "plan",
                "-input=false",
                "-lock=true",
                f"-out={plan}",
                *variables,
            ]
            if mode == "destroy":
                command.insert(3, "-destroy")
            run(*command, env=env)
            return inspect_plan(plan, mode, env)
        finally:
            if mode == "destroy" and OVERRIDE.exists():
                OVERRIDE.unlink()
    if not args.sha256 or not re.fullmatch(r"[0-9a-f]{64}", args.sha256):
        raise ValueError("Expected plan SHA-256 is required")
    if (
        not plan.is_file()
        or hashlib.sha256(plan.read_bytes()).hexdigest() != args.sha256
    ):
        raise ValueError("Saved plan checksum mismatch")
    summary = inspect_plan(plan, mode, env)
    if summary["sha256"] != args.sha256 or not args.execute_reviewed_plan:
        raise ValueError("Explicit reviewed-plan execution flag is required")
    confirm_plan(args.sha256, args.confirm_plan_sha256)
    if hashlib.sha256(plan.read_bytes()).hexdigest() != args.sha256:
        raise ValueError("Saved plan checksum changed after confirmation")
    run("terraform", f"-chdir={MODULE}", "apply", "-input=false", str(plan), env=env)
    return {**summary, "applied": True}


def main(mode: str) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("plan", "apply"))
    parser.add_argument("--environment", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--plan-file", required=True, type=Path)
    parser.add_argument(
        "--recreate-registry",
        type=Path,
        default=ROOT / ".workspace/context/recreate-image.json",
    )
    parser.add_argument(
        "--protected-registry",
        type=Path,
        default=ROOT / ".workspace/context/protected-images.json",
    )
    parser.add_argument("--state-bucket-name")
    parser.add_argument("--sha256")
    parser.add_argument("--confirm-plan-sha256")
    parser.add_argument("--execute-reviewed-plan", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "plan" and not args.state_bucket_name:
            raise ValueError("State bucket name is required for planning")
        print(json.dumps(execute(mode, args), sort_keys=True))
        return 0
    except (ValueError, RuntimeError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f"Application lifecycle stopped: {error}", file=sys.stderr)
        return 2
