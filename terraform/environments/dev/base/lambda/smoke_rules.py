"""Constrain temporary ALB smoke ingress and remove stale rules."""

import ipaddress
import os
import re
import time
from datetime import UTC, datetime

TTL_SECONDS = 300
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DESCRIPTION_PATTERN = re.compile(r"^smoke:([A-Za-z0-9_-]{1,64}):([0-9]{10})$")
GROUP_ID_PATTERN = re.compile(r"^sg-[0-9a-f]{8,17}$")
RETRY_DELAYS = (0.2, 0.4, 0.8, 1.6)
ABSENCE_CONFIRMATIONS = 3


def _client():
    import boto3

    return boto3.client("ec2", region_name="eu-north-1")


def _group_id():
    group_id = os.environ["SMOKE_SECURITY_GROUP_ID"]
    if not GROUP_ID_PATTERN.fullmatch(group_id):
        raise ValueError("Invalid configured security group")
    return group_id


def _now():
    return int(datetime.now(UTC).timestamp())


def _is_retryable(error):
    response = getattr(error, "response", {})
    code = response.get("Error", {}).get("Code", "")
    return code in {
        "RequestLimitExceeded",
        "Throttling",
        "ThrottlingException",
        "ServiceUnavailable",
        "InternalError",
    }


def _call(operation, **kwargs):
    for delay in (*RETRY_DELAYS, None):
        try:
            return operation(**kwargs)
        except Exception as error:
            if delay is None or not _is_retryable(error):
                raise
            time.sleep(delay)
    raise RuntimeError("Unreachable retry state")


def _rules(client, group_id):
    rules = []
    token = None
    while True:
        request = {"Filters": [{"Name": "group-id", "Values": [group_id]}]}
        if token:
            request["NextToken"] = token
        response = _call(client.describe_security_group_rules, **request)
        rules.extend(
            rule
            for rule in response.get("SecurityGroupRules", [])
            if rule.get("GroupId") == group_id and not rule.get("IsEgress")
        )
        token = response.get("NextToken")
        if not token:
            return rules


def _public_host_cidr(value):
    if not isinstance(value, str) or value.count("/") != 1:
        raise ValueError("Expected one public IPv4 /32")
    try:
        network = ipaddress.ip_network(value, strict=True)
    except ValueError as error:
        raise ValueError("Expected one public IPv4 /32") from error
    if (
        network.version != 4
        or network.prefixlen != 32
        or not network.network_address.is_global
        or value != str(network)
    ):
        raise ValueError("Expected one public IPv4 /32")
    return value


def _request(event):
    if not isinstance(event, dict) or set(event) != {"run_id", "cidr_ipv4"}:
        raise ValueError("Unexpected smoke request fields")
    run_id = event["run_id"]
    if not isinstance(run_id, str) or not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    return run_id, _public_host_cidr(event["cidr_ipv4"])


def _metadata(rule):
    description = rule.get("Description")
    if not isinstance(description, str):
        return None
    match = DESCRIPTION_PATTERN.fullmatch(description)
    if not match:
        return None
    return match.group(1), int(match.group(2))


def _valid_rule(rule, group_id):
    try:
        _public_host_cidr(rule.get("CidrIpv4"))
    except ValueError:
        return False
    return (
        rule.get("GroupId") == group_id
        and rule.get("IsEgress") is False
        and rule.get("IpProtocol") == "tcp"
        and rule.get("FromPort") == 80
        and rule.get("ToPort") == 80
        and isinstance(rule.get("SecurityGroupRuleId"), str)
        and bool(re.fullmatch(r"sgr-[0-9a-f]{8,17}", rule["SecurityGroupRuleId"]))
        and _metadata(rule) is not None
    )


def _authorize_request(group_id, cidr, run_id, expires):
    request = {
        "GroupId": group_id,
        "IpPermissions": [
            {
                "IpProtocol": "tcp",
                "FromPort": 80,
                "ToPort": 80,
                "IpRanges": [
                    {
                        "CidrIp": cidr,
                        "Description": f"smoke:{run_id}:{expires}",
                    }
                ],
            }
        ],
    }
    permission = request["IpPermissions"][0]
    ip_range = permission["IpRanges"][0]
    if (
        set(request) != {"GroupId", "IpPermissions"}
        or request["GroupId"] != group_id
        or set(permission) != {"IpProtocol", "FromPort", "ToPort", "IpRanges"}
        or permission["IpProtocol"] != "tcp"
        or permission["FromPort"] != 80
        or permission["ToPort"] != 80
        or len(request["IpPermissions"]) != 1
        or len(permission["IpRanges"]) != 1
        or set(ip_range) != {"CidrIp", "Description"}
        or _public_host_cidr(ip_range["CidrIp"]) != cidr
        or _metadata({"Description": ip_range["Description"]}) != (run_id, expires)
    ):
        raise ValueError("Invalid EC2 authorization request")
    return request


def _matching_rule(rules, group_id, run_id, cidr, now):
    if len(rules) != 1:
        return None
    rule = rules[0]
    if not _valid_rule(rule, group_id):
        return None
    metadata = _metadata(rule)
    if metadata[0] != run_id or rule["CidrIpv4"] != cidr:
        return None
    if not now < metadata[1] <= now + TTL_SECONDS:
        return None
    return rule


def smoke_gate_handler(event, context):
    """Best-effort reject conflicting ingress or return the same visible rule."""
    del context
    run_id, cidr = _request(event)
    group_id = _group_id()
    client = _client()

    # Stable repeated reads limit stale-empty and cleanup-race decisions.
    first = _rules(client, group_id)
    time.sleep(0.4)
    second = _rules(client, group_id)
    if first != second:
        raise RuntimeError("Smoke security group changed during preflight")
    if second:
        rule = _matching_rule(second, group_id, run_id, cidr, _now())
        if rule is None:
            raise RuntimeError("Smoke security group is occupied or invalid")
        return {
            "rule_id": rule["SecurityGroupRuleId"],
            "expires_at": _metadata(rule)[1],
        }

    expires = _now() + TTL_SECONDS
    request = _authorize_request(group_id, cidr, run_id, expires)
    try:
        client.authorize_security_group_ingress(**request)
    except Exception:
        # A timeout may follow successful creation. Never issue a blind second authorize.
        pass

    for delay in (*RETRY_DELAYS, None):
        rules = _rules(client, group_id)
        rule = _matching_rule(rules, group_id, run_id, cidr, _now())
        if rule is not None and _metadata(rule)[1] == expires:
            return {"rule_id": rule["SecurityGroupRuleId"], "expires_at": expires}
        if rules and (len(rules) != 1 or not _valid_rule(rules[0], group_id)):
            raise RuntimeError("Smoke security group has conflicting rules")
        if delay is not None:
            time.sleep(delay)
    raise RuntimeError("Smoke rule creation could not be confirmed")


def smoke_cleanup_handler(event, context):
    """Remove stale or conflicting ingress from only the configured group."""
    del event, context
    group_id = _group_id()
    client = _client()
    rules = _rules(client, group_id)
    now = _now()
    candidates = []
    unidentified = False
    for rule in rules:
        metadata = _metadata(rule)
        if (
            len(rules) > 1
            or not _valid_rule(rule, group_id)
            or metadata is None
            or not now < metadata[1] <= now + TTL_SECONDS
        ):
            rule_id = rule.get("SecurityGroupRuleId")
            if not isinstance(rule_id, str) or not re.fullmatch(
                r"sgr-[0-9a-f]{8,17}", rule_id
            ):
                unidentified = True
                continue
            if rule_id not in candidates:
                candidates.append(rule_id)

    if not candidates:
        if unidentified:
            raise RuntimeError("Cannot safely identify malformed smoke rule")
        return {"removed_rule_ids": []}

    for rule_id in candidates:
        try:
            _call(
                client.revoke_security_group_ingress,
                GroupId=group_id,
                SecurityGroupRuleIds=[rule_id],
            )
        except Exception:
            # Continue with other rules; final reads decide whether removal succeeded.
            continue

    absent_reads = 0
    conflicting_rules_seen = False
    for delay in (*RETRY_DELAYS, None):
        visible_rules = _rules(client, group_id)
        visible_ids = {rule.get("SecurityGroupRuleId") for rule in visible_rules}
        other_rules = [
            rule
            for rule in visible_rules
            if rule.get("SecurityGroupRuleId") not in candidates
        ]
        if (
            (other_rules and visible_ids.intersection(candidates))
            or len(other_rules) > 1
            or any(
                not _valid_rule(rule, group_id)
                or not now < _metadata(rule)[1] <= now + TTL_SECONDS
                for rule in other_rules
            )
        ):
            conflicting_rules_seen = True
        if not visible_ids.intersection(candidates):
            absent_reads += 1
            if absent_reads == ABSENCE_CONFIRMATIONS:
                break
        else:
            absent_reads = 0
        if delay is not None:
            time.sleep(delay)
    if unidentified or conflicting_rules_seen or absent_reads < ABSENCE_CONFIRMATIONS:
        raise RuntimeError("Smoke rule removal could not be confirmed")
    return {"removed_rule_ids": candidates}
