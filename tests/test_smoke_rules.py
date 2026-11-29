"""Offline checks for the temporary ALB ingress broker."""

import importlib.util
from pathlib import Path

import pytest

SOURCE = (
    Path(__file__).resolve().parents[1]
    / "terraform/environments/dev/base/lambda/smoke_rules.py"
)
SPEC = importlib.util.spec_from_file_location("smoke_rules", SOURCE)
assert SPEC is not None and SPEC.loader is not None
smoke_rules = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke_rules)

GROUP = "sg-12345678"
RULE_ID = "sgr-12345678"
CIDR = "8.8.8.8/32"
NOW = 1_800_000_000


def rule(description=None, **changes):
    item = {
        "GroupId": GROUP,
        "SecurityGroupRuleId": RULE_ID,
        "IsEgress": False,
        "IpProtocol": "tcp",
        "FromPort": 80,
        "ToPort": 80,
        "CidrIpv4": CIDR,
        "Description": description or f"smoke:run-1:{NOW + 300}",
    }
    item.update(changes)
    return item


class FakeEC2:
    def __init__(self, rules=None, visibility_delay=0):
        self.rules = list(rules or [])
        self.visibility_delay = visibility_delay
        self.authorizations = []
        self.revocations = []

    def describe_security_group_rules(self, **kwargs):
        assert kwargs["Filters"] == [{"Name": "group-id", "Values": [GROUP]}]
        if self.visibility_delay:
            self.visibility_delay -= 1
            return {"SecurityGroupRules": []}
        return {"SecurityGroupRules": self.rules.copy()}

    def authorize_security_group_ingress(self, **kwargs):
        self.authorizations.append(kwargs)
        permission = kwargs["IpPermissions"][0]
        self.rules.append(
            rule(
                description=permission["IpRanges"][0]["Description"],
                CidrIpv4=permission["IpRanges"][0]["CidrIp"],
            )
        )
        return {"Return": True}

    def revoke_security_group_ingress(self, **kwargs):
        self.revocations.append(kwargs)
        self.rules = [
            item
            for item in self.rules
            if item["SecurityGroupRuleId"] not in kwargs["SecurityGroupRuleIds"]
        ]
        return {"Return": True}


@pytest.fixture(autouse=True)
def stable_environment(monkeypatch):
    monkeypatch.setenv("SMOKE_SECURITY_GROUP_ID", GROUP)
    monkeypatch.setattr(smoke_rules, "_now", lambda: NOW)
    monkeypatch.setattr(smoke_rules.time, "sleep", lambda _: None)


@pytest.mark.parametrize(
    "cidr",
    [
        "10.0.0.1/32",
        "192.168.1.1/32",
        "127.0.0.1/32",
        "100.64.0.1/32",
        "2001:4860:4860::8888/128",
        "8.8.8.0/24",
        "0.0.0.0/0",
        "8.8.8.8",
    ],
)
def test_rejects_nonpublic_or_nonhost_cidr(cidr):
    with pytest.raises(ValueError):
        smoke_rules._request({"run_id": "run-1", "cidr_ipv4": cidr})


@pytest.mark.parametrize(
    "event",
    [
        {"run_id": "run-1", "cidr_ipv4": CIDR, "group_id": GROUP},
        {"run_id": "run-1", "cidr_ipv4": CIDR, "port": 81},
        {"run_id": "run-1", "cidr_ipv4": CIDR, "expires_at": NOW + 1000},
        {"run_id": "run-1", "cidr_ipv4": [CIDR, "1.1.1.1/32"]},
        {"run_id": "bad:run", "cidr_ipv4": CIDR},
    ],
)
def test_rejects_extra_fields_and_invalid_request(event):
    with pytest.raises(ValueError):
        smoke_rules._request(event)


def test_creates_one_rule_with_fixed_ec2_parameters(monkeypatch):
    client = FakeEC2(visibility_delay=1)
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    result = smoke_rules.smoke_gate_handler(
        {"run_id": "run-1", "cidr_ipv4": CIDR}, None
    )
    assert result == {"rule_id": RULE_ID, "expires_at": NOW + 300}
    assert client.authorizations == [
        {
            "GroupId": GROUP,
            "IpPermissions": [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 80,
                    "ToPort": 80,
                    "IpRanges": [
                        {"CidrIp": CIDR, "Description": f"smoke:run-1:{NOW + 300}"}
                    ],
                }
            ],
        }
    ]


def test_repeated_run_returns_same_rule_without_extending_expiry(monkeypatch):
    client = FakeEC2([rule(description=f"smoke:run-1:{NOW + 120}")])
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    assert smoke_rules.smoke_gate_handler(
        {"run_id": "run-1", "cidr_ipv4": CIDR}, None
    ) == {
        "rule_id": RULE_ID,
        "expires_at": NOW + 120,
    }
    assert client.authorizations == []


@pytest.mark.parametrize(
    "existing",
    [
        [rule(description=f"smoke:another:{NOW + 300}")],
        [rule(FromPort=81)],
        [rule(description="unowned")],
        [rule(), rule(SecurityGroupRuleId="sgr-abcdef12")],
    ],
)
def test_conflicting_or_malformed_rule_fails_closed(monkeypatch, existing):
    client = FakeEC2(existing)
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    with pytest.raises(RuntimeError):
        smoke_rules.smoke_gate_handler({"run_id": "run-1", "cidr_ipv4": CIDR}, None)
    assert client.authorizations == []


def test_cleanup_removes_expired_and_unowned_rules(monkeypatch):
    expired = rule(description=f"smoke:old:{NOW - 1}")
    malformed = rule(description="unowned", SecurityGroupRuleId="sgr-abcdef12")
    client = FakeEC2([expired, malformed])
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    assert smoke_rules.smoke_cleanup_handler({}, None) == {
        "removed_rule_ids": [RULE_ID, "sgr-abcdef12"],
    }
    assert client.rules == []
    assert all(call["GroupId"] == GROUP for call in client.revocations)


def test_cleanup_preserves_valid_live_rule(monkeypatch):
    client = FakeEC2([rule()])
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    assert smoke_rules.smoke_cleanup_handler({}, None) == {"removed_rule_ids": []}
    assert client.revocations == []


def test_cleanup_removes_rule_with_excessive_expiry(monkeypatch):
    client = FakeEC2([rule(description=f"smoke:run-1:{NOW + 3600}")])
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    assert smoke_rules.smoke_cleanup_handler({}, None) == {
        "removed_rule_ids": [RULE_ID]
    }


def test_cleanup_fails_when_revoke_does_not_remove_rule(monkeypatch):
    client = FakeEC2([rule(description="unowned")])
    client.revoke_security_group_ingress = lambda **_: {"Return": True}
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    with pytest.raises(RuntimeError, match="could not be confirmed"):
        smoke_rules.smoke_cleanup_handler({}, None)


def test_timeout_after_authorize_does_not_create_second_rule(monkeypatch):
    client = FakeEC2()
    authorize = client.authorize_security_group_ingress

    def timeout_after_creation(**kwargs):
        authorize(**kwargs)
        raise TimeoutError("response lost")

    client.authorize_security_group_ingress = timeout_after_creation
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    result = smoke_rules.smoke_gate_handler(
        {"run_id": "run-1", "cidr_ipv4": CIDR}, None
    )
    assert result["rule_id"] == RULE_ID
    assert len(client.authorizations) == 1


def test_retryable_error_after_authorize_does_not_retry(monkeypatch):
    class Throttled(Exception):
        response = {"Error": {"Code": "Throttling"}}

    client = FakeEC2()
    authorize = client.authorize_security_group_ingress

    def uncertain_authorize(**kwargs):
        authorize(**kwargs)
        raise Throttled()

    client.authorize_security_group_ingress = uncertain_authorize
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    assert smoke_rules.smoke_gate_handler(
        {"run_id": "run-1", "cidr_ipv4": CIDR}, None
    ) == {"rule_id": RULE_ID, "expires_at": NOW + 300}
    assert len(client.authorizations) == 1


def test_preflight_change_fails_without_authorize(monkeypatch):
    client = FakeEC2()
    reads = 0

    def changing_read(**kwargs):
        nonlocal reads
        reads += 1
        return {"SecurityGroupRules": [] if reads == 1 else [rule()]}

    client.describe_security_group_rules = changing_read
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    with pytest.raises(RuntimeError, match="changed during preflight"):
        smoke_rules.smoke_gate_handler({"run_id": "run-1", "cidr_ipv4": CIDR}, None)
    assert client.authorizations == []


def test_two_stale_empty_reads_are_only_best_effort(monkeypatch):
    existing = rule(
        description=f"smoke:another:{NOW + 300}",
        SecurityGroupRuleId="sgr-abcdef12",
    )
    client = FakeEC2([existing], visibility_delay=2)
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    with pytest.raises(RuntimeError, match="conflicting rules"):
        smoke_rules.smoke_gate_handler({"run_id": "run-1", "cidr_ipv4": CIDR}, None)

    assert len(client.authorizations) == 1
    assert len(client.rules) == 2


def test_cleanup_removes_all_conflicting_live_rules(monkeypatch):
    second = rule(
        description=f"smoke:another:{NOW + 300}",
        SecurityGroupRuleId="sgr-abcdef12",
    )
    client = FakeEC2([rule(), second])
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    assert smoke_rules.smoke_cleanup_handler({}, None) == {
        "removed_rule_ids": [RULE_ID, "sgr-abcdef12"]
    }
    assert client.rules == []
    assert len(client.revocations) == 2


def test_cleanup_continues_after_partial_revoke_failure(monkeypatch):
    second = rule(description="unowned", SecurityGroupRuleId="sgr-abcdef12")
    client = FakeEC2([rule(description="unowned"), second])
    revoke = client.revoke_security_group_ingress

    def partially_failing_revoke(**kwargs):
        if kwargs["SecurityGroupRuleIds"] == [RULE_ID]:
            raise RuntimeError("revoke failed")
        return revoke(**kwargs)

    client.revoke_security_group_ingress = partially_failing_revoke
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    with pytest.raises(RuntimeError, match="could not be confirmed"):
        smoke_rules.smoke_cleanup_handler({}, None)

    assert [item["SecurityGroupRuleId"] for item in client.rules] == [RULE_ID]
    assert client.revocations == [
        {"GroupId": GROUP, "SecurityGroupRuleIds": ["sgr-abcdef12"]}
    ]


def test_cleanup_reports_unidentifiable_rule_after_removing_known_rule(monkeypatch):
    unknown = rule(description="unowned", SecurityGroupRuleId=123)
    known = rule(description="unowned", SecurityGroupRuleId="sgr-abcdef12")
    client = FakeEC2([unknown, known])
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    with pytest.raises(RuntimeError, match="could not be confirmed"):
        smoke_rules.smoke_cleanup_handler({}, None)

    assert client.revocations == [
        {"GroupId": GROUP, "SecurityGroupRuleIds": ["sgr-abcdef12"]}
    ]


def test_cleanup_rejects_false_empty_read_after_revoke(monkeypatch):
    client = FakeEC2([rule(description="unowned")])
    reads_after_revoke = 0
    revoked = False
    describe = client.describe_security_group_rules

    def false_empty_describe(**kwargs):
        nonlocal reads_after_revoke
        if revoked:
            reads_after_revoke += 1
            if reads_after_revoke <= 2:
                return {"SecurityGroupRules": []}
        return describe(**kwargs)

    def ineffective_revoke(**kwargs):
        nonlocal revoked
        revoked = True
        return {"Return": True}

    client.describe_security_group_rules = false_empty_describe
    client.revoke_security_group_ingress = ineffective_revoke
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    with pytest.raises(RuntimeError, match="could not be confirmed"):
        smoke_rules.smoke_cleanup_handler({}, None)

    assert reads_after_revoke >= 3
    assert client.rules == [rule(description="unowned")]


def test_cleanup_fails_if_new_invalid_rule_appears_during_verification(monkeypatch):
    client = FakeEC2([rule(description="unowned")])
    describe = client.describe_security_group_rules
    revoke = client.revoke_security_group_ingress
    revoked = False

    def newly_visible_invalid_rule(**kwargs):
        if revoked:
            return {
                "SecurityGroupRules": [
                    rule(description="unowned", SecurityGroupRuleId="sgr-abcdef12")
                ]
            }
        return describe(**kwargs)

    def revoke_then_change(**kwargs):
        nonlocal revoked
        result = revoke(**kwargs)
        revoked = True
        return result

    client.describe_security_group_rules = newly_visible_invalid_rule
    client.revoke_security_group_ingress = revoke_then_change
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)

    with pytest.raises(RuntimeError, match="could not be confirmed"):
        smoke_rules.smoke_cleanup_handler({}, None)


def test_cleanup_retries_delayed_removal_visibility(monkeypatch):
    client = FakeEC2([rule(description="unowned")])
    describe = client.describe_security_group_rules
    revoke = client.revoke_security_group_ingress
    stale = []

    def delayed_describe(**kwargs):
        if stale:
            return {"SecurityGroupRules": stale.pop()}
        return describe(**kwargs)

    def delayed_revoke(**kwargs):
        stale.append(client.rules.copy())
        return revoke(**kwargs)

    client.describe_security_group_rules = delayed_describe
    client.revoke_security_group_ingress = delayed_revoke
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    assert smoke_rules.smoke_cleanup_handler({}, None) == {
        "removed_rule_ids": [RULE_ID]
    }


def test_throttled_describe_is_retried(monkeypatch):
    class Throttled(Exception):
        response = {"Error": {"Code": "Throttling"}}

    client = FakeEC2()
    describe = client.describe_security_group_rules
    calls = 0

    def throttled_describe(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise Throttled()
        return describe(**kwargs)

    client.describe_security_group_rules = throttled_describe
    monkeypatch.setattr(smoke_rules, "_client", lambda: client)
    smoke_rules.smoke_gate_handler({"run_id": "run-1", "cidr_ipv4": CIDR}, None)
    assert calls >= 3
