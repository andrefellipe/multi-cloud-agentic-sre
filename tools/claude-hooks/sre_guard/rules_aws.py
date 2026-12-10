"""The AWS CLI: out of scope until Phase 5, with its read model dormant (SD-5, BR3.6, BR3.9).

While the policy's ``awsEnabled`` switch is off, every ``aws`` segment is
blocked as ``aws-not-in-scope``, whatever the operation (REQ-011.3). The read
model of 2026-11-21 stays here, tested against a policy that switches it on
(REQ-015.1). It reads ``aws [global options] <service> <operation>``:

- ``--profile`` must name the read-only profile (the credential rule blocks any
  other one first), and ``--endpoint-url`` and ``--debug`` block;
- the service must be on the model's reviewed list;
- the operation must not be on the deny table (``service operation``; an
  operation ending in ``*`` is a prefix), which holds the reads that return
  secrets and the operations that mint credentials;
- the operation must be a read by name (``describe-*``, ``list-*``, ``get-*``),
  or a named read or a reviewed exception.

Everything else is ``cloud-cli-not-read``. Words the guard cannot know, and
words from xargs or ``find -exec``, raise :class:`UnreadableError`.
"""

from sre_guard.commands import Command, UnreadableError, values
from sre_guard.model import Cloud, CloudCli, CloudCliReadModel, GuardPolicy
from sre_guard.reasons import AWS_NOT_IN_SCOPE, CLOUD_CLI_NOT_READ
from sre_guard.rules_azure import denied, read_operation

BLOCKED_FLAGS = frozenset({"--endpoint-url", "--debug"})


class AwsRules:
    """The AWS switch and the dormant read model of one policy."""

    def __init__(self, policy: GuardPolicy) -> None:
        self.enabled = policy.aws_enabled
        models = [model for model in policy.cloud_cli_read_models if model.cli is CloudCli.AWS]
        self.model: CloudCliReadModel | None = models[0] if models else None
        refs = [ref for ref in policy.read_only_identity_refs if ref.cloud is Cloud.AWS]
        self.profile = refs[0].profile_name if refs else None

    def check(self, command: Command) -> str | None:
        """Return ``aws-not-in-scope``, ``cloud-cli-not-read`` or None."""
        if not self.enabled:
            return AWS_NOT_IN_SCOPE
        model = self.model
        if model is None or self.profile is None:
            return CLOUD_CLI_NOT_READ
        if command.segment.args_from_input:
            raise UnreadableError("xargs or find adds words to an aws command")
        words = values(command.args)
        value_flags = frozenset(flag.casefold() for flag in model.value_flags)
        profile: str | None = None
        operands: list[str] = []
        index = 0
        while index < len(words):
            word = words[index]
            name, equals, attached = word.partition("=")
            folded = name.casefold()
            if not word.startswith("-") or len(word) == 1:
                operands.append(word.casefold())
                index += 1
                continue
            if folded in BLOCKED_FLAGS:
                return CLOUD_CLI_NOT_READ
            text: str | None = None
            if equals:
                text, index = attached, index + 1
            elif folded in value_flags:
                text = words[index + 1] if index + 1 < len(words) else None
                index += 2
            else:
                index += 1
            if folded == "--profile":
                profile = text
        if profile != self.profile or len(operands) < 2:
            return CLOUD_CLI_NOT_READ
        service, operation = operands[0], operands[1]
        if service not in {entry.casefold() for entry in model.services}:
            return CLOUD_CLI_NOT_READ
        pair = f"{service} {operation}"
        if denied(pair, model.denied_even_if_read):
            return CLOUD_CLI_NOT_READ
        named = {entry.casefold() for entry in (*model.read_commands, *model.read_only_exceptions)}
        if pair in named or read_operation(operation, model.read_operations):
            return None
        return CLOUD_CLI_NOT_READ
