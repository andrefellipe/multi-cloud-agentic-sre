"""Tests for the AWS switch and its dormant read model (SD-5, BR3.6, BR3.9, REQ-011.3, REQ-015.1).

While ``awsEnabled`` is off, every ``aws`` segment blocks as ``aws-not-in-scope``.
The read model of 2026-11-21 is tested against a test policy that switches it
on, so it is ready for Phase 5 (REQ-015.1). The commands are test data; no
test runs ``aws``.
"""

import dataclasses
from pathlib import Path

import pytest
from sre_guard.model import Cloud, CloudCli, GuardPolicy, Outcome, Provider
from sre_guard.reasons import (
    AWS_NOT_IN_SCOPE,
    CLOUD_CLI_NOT_READ,
    CREDENTIAL_SWITCH,
    UNPARSED_COMMAND,
)
from sre_guard.tools import Judge

from tests.u2.support import bash, judge_for

PROFILE = "--profile lab-read-only"


@pytest.fixture
def aws_judge(policy: GuardPolicy, project: Path, home: Path) -> Judge:
    """The repository's policy with awsEnabled switched on."""
    return judge_for(dataclasses.replace(policy, aws_enabled=True), project, home)


OFF_CASES = [
    "aws sts get-caller-identity",
    f"aws {PROFILE} sts get-caller-identity",
    f"aws {PROFILE} ec2 describe-instances",
    "aws ec2 terminate-instances --instance-ids i-0",
    "/usr/local/bin/aws --version",
    "AWS_PAGER= aws s3 ls",
    "bash -c 'aws s3 ls'",
]


@pytest.mark.parametrize("command", OFF_CASES)
def test_req_011_3_every_aws_segment_is_out_of_scope(
    judge: Judge, project: Path, command: str
) -> None:
    """While AWS is off, every aws segment blocks, reads included (BR3.9, REQ-011.3)."""
    assert judge.judge(bash(command, project)).rule == AWS_NOT_IN_SCOPE


ALLOWED = [
    f"aws {PROFILE} sts get-caller-identity",
    f"aws {PROFILE} ec2 describe-instances --region us-east-1",
    "aws --profile=lab-read-only s3 ls",
    f"aws s3 ls {PROFILE}",
    f"aws {PROFILE} logs tail /aws/lambda/x --since 1h",
    f"aws {PROFILE} eks list-clusters",
    f"aws {PROFILE} iam get-role --role-name x",
    f"aws {PROFILE} --output json ec2 describe-vpcs",
    f"aws {PROFILE} cloudwatch get-metric-data --cli-input-json x",
    f"aws {PROFILE} s3api head-object --bucket b --key k",
]
NOT_READ = [
    "aws ec2 describe-instances",
    f"aws {PROFILE} ec2 terminate-instances --instance-ids i-0",
    f"aws {PROFILE} secretsmanager get-secret-value --secret-id x",
    f"aws {PROFILE} ssm get-parameters-by-path --path /lab",
    f"aws {PROFILE} kms decrypt --ciphertext-blob x",
    f"aws {PROFILE} s3 cp s3://a/k .",
    f"aws {PROFILE} s3api get-object --bucket b --key k out",
    f"aws {PROFILE} sts assume-role --role-arn x --role-session-name y",
    f"aws {PROFILE} ecr get-login-password",
    f"aws {PROFILE} eks get-token --cluster-name lab",
    f"aws {PROFILE} lambda get-function --function-name f",
    f"aws {PROFILE} dynamodb scan --table-name t",
    f"aws {PROFILE} --endpoint-url http://example.invalid s3 ls",
    f"aws {PROFILE} --debug s3 ls",
    f"aws {PROFILE} sts",
    f"aws {PROFILE}",
]
CASES = [
    *((Outcome.ALLOW, None, c) for c in ALLOWED),
    *((Outcome.BLOCK, CLOUD_CLI_NOT_READ, c) for c in NOT_READ),
    (Outcome.BLOCK, CREDENTIAL_SWITCH, "aws --profile admin s3 ls"),
    (Outcome.BLOCK, CREDENTIAL_SWITCH, "AWS_PROFILE=admin aws s3 ls"),
    (Outcome.BLOCK, CREDENTIAL_SWITCH, "aws s3 ls --profile"),
    (Outcome.BLOCK, UNPARSED_COMMAND, f"aws {PROFILE} s3 ls $BUCKET"),
    (Outcome.BLOCK, UNPARSED_COMMAND, f"echo b | xargs aws {PROFILE} s3 ls"),
]


@pytest.mark.parametrize(("outcome", "rule", "command"), CASES)
def test_req_015_1_dormant_aws_read_model(
    aws_judge: Judge, project: Path, outcome: Outcome, rule: str | None, command: str
) -> None:
    """With awsEnabled on, the 2026-11-21 read model decides (SD-5, REQ-015.1)."""
    decision = aws_judge.judge(bash(command, project))
    assert decision.outcome is outcome, (decision.rule, command)
    assert decision.rule == rule


def test_req_012_1_an_aws_read_needs_the_aws_verdict(aws_judge: Judge, project: Path) -> None:
    """With AWS on, an allowed read needs the AWS verdict (BR4.1, REQ-012.1)."""
    assessment = aws_judge.assess(bash(f"aws {PROFILE} sts get-caller-identity", project))
    assert assessment.providers == (Provider.AWS,)


def test_req_015_1_without_model_or_profile_every_aws_blocks(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """A switched-on policy without the AWS model or profile blocks every aws (REQ-015.1)."""
    refs = tuple(ref for ref in policy.read_only_identity_refs if ref.cloud is not Cloud.AWS)
    models = tuple(m for m in policy.cloud_cli_read_models if m.cli is not CloudCli.AWS)
    command = bash(f"aws {PROFILE} sts get-caller-identity", project)
    for changed in (
        dataclasses.replace(policy, aws_enabled=True, read_only_identity_refs=refs),
        dataclasses.replace(policy, aws_enabled=True, cloud_cli_read_models=models),
    ):
        assert judge_for(changed, project, home).judge(command).rule == CLOUD_CLI_NOT_READ
