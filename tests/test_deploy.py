import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import deploy  # noqa: E402

SHA = "a" * 40
OTHER_SHA = "b" * 40
DIGEST = "sha256:" + "c" * 64


def test_skopeo_image_is_pinned_to_upstream_digest() -> None:
    assert re.fullmatch(r"quay\.io/skopeo/stable@sha256:[0-9a-f]{64}", deploy.SKOPEO)


def definition(sha: str = SHA, image: str = DIGEST) -> dict:
    return {
        "family": deploy.NAME,
        "cpu": "256",
        "memory": "512",
        "containerDefinitions": [
            {
                "name": "app",
                "image": f"repo@{image}",
                "environment": [
                    {"name": "APP_ENV", "value": "dev"},
                    {"name": "GIT_SHA", "value": sha},
                ],
            }
        ],
    }


def test_normalized_definition_ignores_only_release_fields() -> None:
    first = definition()
    second = definition(OTHER_SHA, "sha256:" + "d" * 64)
    assert deploy.normalized_td(first) == deploy.normalized_td(second)
    second["cpu"] = "512"
    assert deploy.normalized_td(first) != deploy.normalized_td(second)


def test_stale_sha_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deploy, "github_json", lambda _: {"commit": {"sha": OTHER_SHA}})
    with pytest.raises(ValueError, match="no longer current"):
        deploy.assert_current_sha(SHA)


def test_existing_tag_with_different_digest_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        deploy, "image_detail", lambda _: {"imageDigest": "sha256:" + "d" * 64}
    )
    with pytest.raises(ValueError, match="another digest"):
        deploy.publish(
            tmp_path / "image.oci.tar", SHA, {"index_digest": DIGEST}, "repo"
        )


def test_existing_verified_tag_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(deploy, "image_detail", lambda _: {"imageDigest": DIGEST})
    monkeypatch.setattr(deploy, "verify_ecr_graph", lambda _: None)
    assert (
        deploy.publish(
            tmp_path / "image.oci.tar", SHA, {"index_digest": DIGEST}, "repo"
        )
        == DIGEST
    )


def test_no_application_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deploy, "aws", lambda *args: {"services": []})
    with pytest.raises(ValueError, match="absent"):
        deploy.service()


def test_incomplete_ecr_graph_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deploy, "aws", lambda *args: {"images": [], "failures": []})
    digests = {
        "index_digest": DIGEST,
        "platform_digest": "sha256:" + "d" * 64,
        "attestation_digest": "sha256:" + "e" * 64,
    }
    with pytest.raises(ValueError, match="incomplete"):
        deploy.verify_ecr_graph(digests)


def test_pull_request_ref_fails_before_aws(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REF", "refs/pull/1/merge")
    monkeypatch.setattr(
        deploy, "aws", lambda *args: pytest.fail("AWS must not be called")
    )
    with pytest.raises(ValueError, match="Unqualified"):
        deploy.main()


def test_rollback_is_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        deploy, "service", lambda: {"deployments": [{"rolloutState": "FAILED"}]}
    )
    with pytest.raises(RuntimeError, match="rolled back"):
        deploy.stable("new-td", DIGEST, DIGEST)


@pytest.mark.parametrize(
    ("version_ok", "cleanup_fails", "output_fails"),
    [
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (True, False, True),
    ],
)
def test_smoke_telemetry_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    version_ok: bool,
    cleanup_fails: bool,
    output_fails: bool,
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    if output_fails:

        def unavailable_output(*_args, **_kwargs):
            raise BrokenPipeError

        monkeypatch.setattr(deploy, "print", unavailable_output, raising=False)
    monkeypatch.setattr(
        deploy, "smoke_group_and_dns", lambda: ("sg-smoke", "example.test")
    )
    clock = iter([0, 1, 121])
    monkeypatch.setattr(deploy.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(deploy.time, "sleep", lambda _: None)

    class Response:
        def __init__(self, body: dict | str):
            self.body = (
                json.dumps(body).encode() if isinstance(body, dict) else body.encode()
            )
            self.status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return self.body

        def getheader(self, name):
            assert name == "Date"
            return "Tue, 01 Dec 2026 12:00:00 GMT"

    def urlopen(url, timeout):
        del timeout
        if url.startswith("https:"):
            return Response("8.8.8.8")
        return Response(
            {"status": "ok"}
            if url.endswith("health")
            else {"git_sha": SHA if version_ok else OTHER_SHA}
        )

    monkeypatch.setattr(deploy.urllib.request, "urlopen", urlopen)
    calls = []

    def fake_aws(*args):
        calls.append(args)
        if args[:2] == ("lambda", "invoke"):
            (tmp_path / "smoke-gate.json").write_text(
                '{"rule_id":"sgr-123","expires_at":123}'
            )
            return {"StatusCode": 200}
        if args[:2] == ("ec2", "describe-security-group-rules"):
            return {
                "SecurityGroupRules": []
                if any(
                    call[:2] == ("ec2", "revoke-security-group-ingress")
                    for call in calls
                )
                else [{"IsEgress": False, "SecurityGroupRuleId": "sgr-123"}]
            }
        if args[:2] == ("ec2", "revoke-security-group-ingress"):
            output = capsys.readouterr().out
            if version_ok and not output_fails:
                marker = json.loads(output)
                assert marker["event"] == "deployment_verified"
                assert (marker["sha"], marker["run_id"], marker["run_attempt"]) == (
                    SHA,
                    "123",
                    "2",
                )
                assert marker["version_http_date"] == "Tue, 01 Dec 2026 12:00:00 GMT"
                assert datetime.fromisoformat(marker["version_requested_at_utc"]) <= (
                    datetime.fromisoformat(marker["verified_at_utc"])
                )
            else:
                assert not output
            if cleanup_fails:
                raise RuntimeError("Revoke failed")
        return {}

    monkeypatch.setattr(deploy, "aws", fake_aws)
    if cleanup_fails:
        with pytest.raises(RuntimeError, match="Revoke failed"):
            deploy.smoke(SHA, "123")
    elif not version_ok:
        with pytest.raises(TimeoutError, match="timed out"):
            deploy.smoke(SHA, "123")
    else:
        assert deploy.smoke(SHA, "123") == {
            "rule_id": "sgr-123",
            "health": 200,
            "version_sha": SHA,
        }
    assert any(call[:2] == ("ec2", "revoke-security-group-ingress") for call in calls)
