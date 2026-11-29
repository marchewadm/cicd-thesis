"""Safety checks for operator controlled application plans."""

import argparse
import copy
import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import application_lifecycle as lifecycle  # noqa: E402


def registry_data() -> tuple[dict, dict]:
    sha = "a" * 40
    index = "sha256:" + "b" * 64
    platform = "sha256:" + "c" * 64
    selected = {
        "schema_version": 1,
        "environment": "dev",
        "region": "eu-north-1",
        "git_sha": sha,
        "image_tag": sha,
        "index_digest": index,
        "platform_digest": platform,
        "platform": "linux/amd64",
        "verified_at_utc": "2026-11-29T20:00:00+00:00",
        "health_evidence": {"status": 200},
        "version_evidence": {"status": 200, "git_sha": sha},
        "provenance": {"source": "accepted release", "ecr_index_digest": index},
    }
    protected = {
        "schema_version": 1,
        "environment": "dev",
        "region": "eu-north-1",
        "protected_images": [
            {
                "git_sha": sha,
                "tag": sha,
                "index_digest": index,
                "platform_digest": platform,
                "roles": ["RECREATE"],
                "release_evidence": {"outcome": "SUCCESS"},
            }
        ],
        "verified_recreate_images": [sha],
    }
    return selected, protected


def write_registries(
    tmp_path: Path, selected: dict, protected: dict
) -> tuple[Path, Path]:
    selected_path = tmp_path / "recreate.json"
    protected_path = tmp_path / "protected.json"
    selected_path.write_text(json.dumps(selected))
    protected_path.write_text(json.dumps(protected))
    return selected_path, protected_path


def test_registry_requires_complete_matching_release(tmp_path: Path) -> None:
    selected, protected = registry_data()
    paths = write_registries(tmp_path, selected, protected)
    assert lifecycle.validate_registry(*paths)["git_sha"] == selected["git_sha"]
    for change in (
        {"platform_digest": None},
        {"version_evidence": {"status": 200, "git_sha": "0" * 40}},
        {"health_evidence": {}},
        {"image_tag": "0" * 40},
    ):
        invalid = {**selected, **change}
        with pytest.raises(ValueError):
            lifecycle.validate_registry(*write_registries(tmp_path, invalid, protected))
    unprotected = copy.deepcopy(protected)
    unprotected["protected_images"][0]["roles"] = []
    with pytest.raises(ValueError):
        lifecycle.validate_registry(*write_registries(tmp_path, selected, unprotected))


def test_plan_scope_requires_exact_six_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = tmp_path / "plan.tfplan"
    plan.write_bytes(b"test plan")
    changes = [
        {"address": address, "mode": "managed", "change": {"actions": ["delete"]}}
        for address in lifecycle.ADDRESSES
    ]
    monkeypatch.setattr(
        lifecycle,
        "run",
        lambda *args, **kwargs: json.dumps({"resource_changes": changes}),
    )
    result = lifecycle.inspect_plan(plan, "destroy", {})
    assert result["sha256"] == hashlib.sha256(b"test plan").hexdigest()
    changes[0]["change"]["actions"] = ["update"]
    with pytest.raises(ValueError, match="scope"):
        lifecycle.inspect_plan(plan, "destroy", {})
    changes[0]["change"]["actions"] = ["delete"]
    changes.append(
        {
            "address": "aws_ecr_repository.app",
            "mode": "managed",
            "change": {"actions": ["delete"]},
        }
    )
    with pytest.raises(ValueError, match="scope"):
        lifecycle.inspect_plan(plan, "destroy", {})


def test_cd_gate_fails_when_enabled_or_running(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(path: str) -> dict:
        if "variables" in path:
            return {
                "total_count": 1,
                "variables": [{"name": "CD_ENABLED", "value": "true"}],
            }
        return {"total_count": 0}

    monkeypatch.setattr(lifecycle, "gh", respond)
    with pytest.raises(ValueError, match="gate"):
        lifecycle.verify_cd_lock()

    def active(path: str) -> dict:
        if "variables" in path:
            return {"total_count": 0, "variables": []}
        return {"total_count": 1 if "status=queued" in path else 0}

    monkeypatch.setattr(lifecycle, "gh", active)
    with pytest.raises(ValueError, match="active"):
        lifecycle.verify_cd_lock()


def test_checksum_fails_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = tmp_path / "application"
    (module / ".terraform").mkdir(parents=True)
    plan = module / ".terraform" / "plan.tfplan"
    plan.write_bytes(b"actual")
    selected, protected = registry_data()
    paths = write_registries(tmp_path, selected, protected)
    monkeypatch.setattr(lifecycle, "MODULE", module)
    monkeypatch.setattr(lifecycle, "OVERRIDE", module / "destroy_override.tf")
    monkeypatch.setattr(lifecycle, "verify_cd_lock", lambda: None)
    monkeypatch.setattr(lifecycle, "verify_aws", lambda *args: None)
    monkeypatch.setattr(lifecycle, "state_addresses", lambda env: lifecycle.ADDRESSES)

    def no_terraform(*command: str, **kwargs: object) -> str:
        if command[:2] == ("git", "status"):
            return ""
        pytest.fail("Terraform must not run")

    monkeypatch.setattr(lifecycle, "run", no_terraform)
    args = argparse.Namespace(
        profile="thesis-dev",
        region="eu-north-1",
        environment="dev",
        recreate_registry=paths[0],
        protected_registry=paths[1],
        plan_file=plan,
        action="apply",
        sha256="0" * 64,
        confirm_plan_sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="checksum"):
        lifecycle.execute("destroy", args)


@pytest.mark.parametrize("fail_at", ["validate", "plan", "inspect"])
def test_destroy_override_is_removed_after_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_at: str
) -> None:
    module = tmp_path / "application"
    (module / ".terraform").mkdir(parents=True)
    selected, protected = registry_data()
    paths = write_registries(tmp_path, selected, protected)
    monkeypatch.setattr(lifecycle, "MODULE", module)
    monkeypatch.setattr(lifecycle, "OVERRIDE", module / "destroy_override.tf")
    monkeypatch.setattr(lifecycle, "verify_cd_lock", lambda: None)
    monkeypatch.setattr(lifecycle, "verify_aws", lambda *args: None)
    monkeypatch.setattr(lifecycle, "state_addresses", lambda env: lifecycle.ADDRESSES)

    def fake_run(*command: str, **kwargs: object) -> str:
        if command[:2] == ("git", "status"):
            return ""
        if command[0] == "git":
            return str(lifecycle.OVERRIDE)
        if fail_at == command[2]:
            raise RuntimeError("injected failure")
        return ""

    monkeypatch.setattr(lifecycle, "run", fake_run)
    if fail_at == "inspect":
        monkeypatch.setattr(
            lifecycle,
            "inspect_plan",
            lambda *args: (_ for _ in ()).throw(RuntimeError("injected failure")),
        )
    args = argparse.Namespace(
        profile="thesis-dev",
        region="eu-north-1",
        environment="dev",
        recreate_registry=paths[0],
        protected_registry=paths[1],
        plan_file=module / ".terraform" / "plan.tfplan",
        action="plan",
        state_bucket_name="state-bucket",
        confirm_plan_sha256=None,
    )
    with pytest.raises(RuntimeError, match="injected failure"):
        lifecycle.execute("destroy", args)
    assert not lifecycle.OVERRIDE.exists()


def test_destroy_plan_uses_temporary_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = tmp_path / "application"
    (module / ".terraform").mkdir(parents=True)
    selected, protected = registry_data()
    paths = write_registries(tmp_path, selected, protected)
    monkeypatch.setattr(lifecycle, "MODULE", module)
    monkeypatch.setattr(lifecycle, "OVERRIDE", module / "destroy_override.tf")
    monkeypatch.setattr(lifecycle, "verify_cd_lock", lambda: None)
    monkeypatch.setattr(lifecycle, "verify_aws", lambda *args: None)
    monkeypatch.setattr(lifecycle, "state_addresses", lambda env: lifecycle.ADDRESSES)
    calls = []

    def fake_run(*command: str, **kwargs: object) -> str:
        calls.append(command)
        if command[:2] == ("git", "status"):
            return ""
        if command[:2] == ("git", "check-ignore"):
            return str(lifecycle.OVERRIDE)
        if "plan" in command:
            assert lifecycle.OVERRIDE.read_text() == lifecycle.OVERRIDE_TEXT
        return ""

    monkeypatch.setattr(lifecycle, "run", fake_run)
    monkeypatch.setattr(
        lifecycle,
        "inspect_plan",
        lambda plan, mode, env: {
            "mode": mode,
            "resources": sorted(lifecycle.ADDRESSES),
        },
    )
    args = argparse.Namespace(
        profile="thesis-dev",
        region="eu-north-1",
        environment="dev",
        recreate_registry=paths[0],
        protected_registry=paths[1],
        plan_file=module / ".terraform" / "plan.tfplan",
        action="plan",
        state_bucket_name="state-bucket",
        confirm_plan_sha256=None,
    )
    assert lifecycle.execute("destroy", args)["mode"] == "destroy"
    assert any("-destroy" in command for command in calls)
    assert not lifecycle.OVERRIDE.exists()


def test_child_processes_do_not_inherit_operator_stdin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = {}

    def fake_subprocess_run(
        *args: object, **kwargs: object
    ) -> subprocess.CompletedProcess:
        captured.update(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    monkeypatch.setattr(lifecycle.subprocess, "run", fake_subprocess_run)
    assert lifecycle.run("gh", "api", "example") == "ok"
    assert captured["stdin"] == subprocess.DEVNULL


def test_interactive_confirmation_accepts_exact_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "a" * 64
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda prompt: sha)
    lifecycle.confirm_plan(sha, None)


def test_interactive_confirmation_reaches_only_mock_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, calls, _ = prepared_apply(tmp_path, monkeypatch)
    args.confirm_plan_sha256 = None
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda prompt: args.sha256)
    assert lifecycle.execute("destroy", args)["applied"] is True
    assert calls == ["apply"]


@pytest.mark.parametrize("mode", ["destroy", "recreate"])
def test_noninteractive_confirmation_reaches_only_mock_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    args, calls, _ = prepared_apply(tmp_path, monkeypatch, mode)
    monkeypatch.setattr(
        "builtins.input", lambda prompt: pytest.fail("Interactive input must not run")
    )
    assert lifecycle.execute(mode, args)["applied"] is True
    assert calls == ["apply"]


def prepared_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str = "destroy"
) -> tuple[argparse.Namespace, list[str], Path]:
    module = tmp_path / "application"
    (module / ".terraform").mkdir(parents=True)
    plan = module / ".terraform" / "plan.tfplan"
    plan.write_bytes(b"saved plan")
    sha = hashlib.sha256(plan.read_bytes()).hexdigest()
    selected, protected = registry_data()
    paths = write_registries(tmp_path, selected, protected)
    monkeypatch.setattr(lifecycle, "MODULE", module)
    monkeypatch.setattr(lifecycle, "OVERRIDE", module / "destroy_override.tf")
    monkeypatch.setattr(lifecycle, "verify_cd_lock", lambda: None)
    monkeypatch.setattr(lifecycle, "verify_aws", lambda *args: None)
    monkeypatch.setattr(
        lifecycle,
        "state_addresses",
        lambda env: lifecycle.ADDRESSES if mode == "destroy" else set(),
    )
    monkeypatch.setattr(
        lifecycle,
        "inspect_plan",
        lambda plan, mode, env: {"mode": mode, "sha256": sha},
    )
    calls = []

    def fake_run(*command: str, **kwargs: object) -> str:
        if command[:2] == ("git", "status"):
            return ""
        if "apply" in command:
            calls.append("apply")
            return ""
        pytest.fail("Unexpected command")

    monkeypatch.setattr(lifecycle, "run", fake_run)
    args = argparse.Namespace(
        profile="thesis-dev",
        region="eu-north-1",
        environment="dev",
        recreate_registry=paths[0],
        protected_registry=paths[1],
        plan_file=plan,
        action="apply",
        sha256=sha,
        confirm_plan_sha256=sha,
        execute_reviewed_plan=True,
    )
    return args, calls, plan


@pytest.mark.parametrize("operator_stdin", [io.StringIO(), None])
def test_no_interactive_stdin_stops_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_stdin: io.StringIO | None
) -> None:
    args, calls, _ = prepared_apply(tmp_path, monkeypatch)
    args.confirm_plan_sha256 = None
    monkeypatch.setattr(sys, "stdin", operator_stdin)
    with pytest.raises(ValueError, match="Interactive stdin is unavailable"):
        lifecycle.execute("destroy", args)
    assert calls == []


@pytest.mark.parametrize("failure", [EOFError, KeyboardInterrupt])
def test_interrupted_interactive_confirmation_stops_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: type[BaseException]
) -> None:
    args, calls, _ = prepared_apply(tmp_path, monkeypatch)
    args.confirm_plan_sha256 = None
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))

    def interrupted(prompt: str) -> str:
        raise failure

    monkeypatch.setattr("builtins.input", interrupted)
    with pytest.raises(ValueError, match="interrupted"):
        lifecycle.execute("destroy", args)
    assert calls == []


def test_empty_interactive_confirmation_stops_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, calls, _ = prepared_apply(tmp_path, monkeypatch)
    args.confirm_plan_sha256 = None
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    with pytest.raises(ValueError, match="full SHA-256"):
        lifecycle.execute("destroy", args)
    assert calls == []


@pytest.mark.parametrize("confirmation", ["", "a" * 63, "b" * 64])
def test_invalid_noninteractive_confirmation_stops_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confirmation: str
) -> None:
    args, calls, _ = prepared_apply(tmp_path, monkeypatch)
    args.confirm_plan_sha256 = confirmation
    with pytest.raises(ValueError, match="confirmation"):
        lifecycle.execute("destroy", args)
    assert calls == []


def test_changed_plan_after_confirmation_stops_before_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, calls, plan = prepared_apply(tmp_path, monkeypatch)

    def change_plan(expected: str, supplied: str) -> None:
        assert expected == supplied == args.sha256
        plan.write_bytes(b"modified after confirmation")

    monkeypatch.setattr(lifecycle, "confirm_plan", change_plan)
    with pytest.raises(ValueError, match="changed after confirmation"):
        lifecycle.execute("destroy", args)
    assert calls == []
