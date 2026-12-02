# Entities: u2-coding-agent-guardrails

The entity model for the coding-agent guardrails. The YAML block is the source of truth; `functional-spec.md` carries a derived diagram. Owners follow `inception/domain-design/components.md`: CodingAgentGuard owns GuardPolicy and GuardAuditRecord, and this design adds the per-session identity verdict to it. GuardrailCiGate owns no stored entity; its value objects exist only while a check runs.

```yaml
entities:
  - name: GuardPolicy
    kind: aggregate-root
    owner: CodingAgentGuard
    description: >
      The one policy file the guard reads for every tool type. It lives on a protected path, so the
      coding agent cannot change it (REQ-004). The CI gate reads main's copy of it to know the protected paths.
    identifier: policyVersion
    attributes:
      - {name: policyVersion, type: integer, required: true, unique: true, min: 1, description: Raised on every change.}
      - {name: protectedPaths, type: list<PathPattern>, required: true, constraints: [at least the paths of BR1.2]}
      - {name: mcpAllowlist, type: list<McpToolRef>, required: true, description: Read-only MCP tools; every other MCP tool is denied (BR2.1).}
      - {name: verbFamilies, type: list<VerbFamily>, required: true, description: Shell command families with blocked verbs (BR3.4, BR3.5, BR3.7).}
      - {name: protectedPathReadCommands, type: list<string>, required: true, description: "Commands that may name a protected path because they only read it, such as cat, grep and git diff (BR1.3)."}
      - {name: cloudCliReadModels, type: list<CloudCliReadModel>, required: true, constraints: [one per cloud CLI the agent may use; today only aws, since the Azure CLI is blocked (BR3.8)]}
      - {name: guardStateDir, type: path, required: true, description: "Where the guard keeps the identity verdicts: under the user's cache directory, outside the repository, owner-only and protected (BR4.7)."}
      - {name: credentialSelectors, type: list<CredentialSelector>, required: true, description: The ways a command can pick other credentials (BR4.4, BR4.6).}
      - {name: readOnlyAwsIdentity, type: ReadOnlyIdentityRef, required: true}
      - {name: agentGithubIdentity, type: AgentIdentityRef, required: true}
      - {name: auditLogPath, type: path, required: true, default: docs/evidence/hook-audit.jsonl}
      - {name: guardDeadlineSeconds, type: integer, required: true, default: 10, min: 1, constraints: [below the hook timeout set in the settings wiring]}
    constraints:
      - Holds no secret, token, account ID or personal value; identities are references resolved on the machine at run time.
      - Every rule it names has at least one allowed and one blocked test case (BR6.4).

  - name: PathPattern
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: pattern, type: string, required: true, description: "A file or directory pattern, such as .github/** or .mcp.json."}
      - {name: scope, type: enum, required: true, allowed: [project, home], description: project patterns are relative to the project root; home patterns are under the user's home directory.}
      - {name: caseInsensitive, type: boolean, required: true, default: true, description: The default macOS file system ignores case, so .GITHUB/ is .github/.}

  - name: McpToolRef
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: server, type: string, required: true}
      - {name: source, type: enum, required: true, allowed: [project, user, connector, plugin], description: Where Claude Code says the server comes from; matching uses it as well as the name.}
      - {name: tool, type: string, required: true, description: An exact tool name; no wildcards on the allowlist.}
      - {name: purpose, type: string, required: true}

  - name: VerbFamily
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: rule, type: string, required: true, unique: true, description: "The rule name shown to the agent and written to the audit line, such as kubectl-write."}
      - {name: executables, type: list<string>, required: true}
      - {name: blockedVerbs, type: list<string>, required: true}
      - {name: dryRunExempt, type: boolean, required: true, default: false, description: True only for families whose tools support a dry run (kubectl, helm).}

  - name: CloudCliReadModel
    kind: value-object
    owner: CodingAgentGuard
    description: Allow-reads-only model for one cloud CLI (decision Q4). The Azure CLI has none while Azure work is out of scope, because it is blocked outright (BR3.8).
    attributes:
      - {name: cli, type: enum, required: true, allowed: [aws]}
      - {name: readOperationPrefixes, type: list<string>, required: true, description: "Such as describe, list, get, head, search, lookup, batch-get."}
      - {name: readCommands, type: list<string>, required: true, description: "Named reads, such as logs tail, s3 ls, sts get-caller-identity, sso login, configure get."}
      - {name: readOnlyExceptions, type: list<string>, required: true, description: "Reviewed operations allowed although their names do not read as reads, such as logs start-query."}
      - {name: deniedEvenIfRead, type: list<string>, required: true, description: Operations that read as reads but return secrets or mint credentials (BR3.6).}

  - name: CredentialSelector
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: provider, type: enum, required: true, allowed: [aws, github, keychain]}
      - {name: kind, type: enum, required: true, allowed: [env-var, flag, command]}
      - {name: name, type: string, required: true, description: "Such as AWS_PROFILE, --profile, GH_TOKEN or gh auth switch."}
      - {name: allowedValue, type: string, required: false, description: The one value that stays allowed, such as the read-only profile's name for --profile.}

  - name: ReadOnlyIdentityRef
    kind: value-object
    owner: CodingAgentGuard
    description: How the guard recognises the designated read-only AWS identity without storing an account ID (REQ-012, REQ-014).
    attributes:
      - {name: profileName, type: string, required: true, description: The read-only profile's name in the local AWS configuration.}
      - {name: roleNamePrefix, type: string, required: true, description: The prefix of the role name that the read-only permission set provisions.}
      - {name: accountSource, type: string, required: true, description: "Where the account comes from at run time: the read-only profile's account in the local AWS configuration."}

  - name: AgentIdentityRef
    kind: value-object
    owner: CodingAgentGuard
    description: The coding agent's own GitHub identity, a machine user (decisions Q1 and Q6).
    attributes:
      - {name: loginSource, type: string, required: true, description: Where the guard reads the machine user's login at run time; the login is public and not secret.}
      - {name: tokenSource, type: string, required: true, description: The environment variable the launch command sets from the macOS Keychain.}
      - {name: tokenPermissions, type: list<string>, required: true, description: "This repository only: contents write and pull requests write; no workflows, no administration."}

  - name: ToolCallRequest
    kind: value-object
    owner: CodingAgentGuard
    description: One tool call as Claude Code hands it to the guard before it runs. Transient.
    attributes:
      - {name: sessionId, type: string, required: true}
      - {name: toolName, type: string, required: true}
      - {name: toolType, type: enum, required: true, allowed: [shell, file-edit, mcp]}
      - {name: command, type: string, required: false, description: Shell calls only.}
      - {name: targetPaths, type: list<path>, required: false, description: File-edit calls only.}
      - {name: mcpServer, type: string, required: false}
      - {name: mcpServerSource, type: string, required: false}
      - {name: mcpTool, type: string, required: false}
      - {name: agentId, type: string, required: false, description: Set when a subagent makes the call; the same rules apply.}
    constraints:
      - The settings wiring sends the guard only shell, file-edit and MCP calls (BR6.3).
      - Input the guard cannot parse or classify is never a ToolCallRequest; it is a block (BR5.1).

  - name: CommandSegment
    kind: value-object
    owner: CodingAgentGuard
    description: One simple command inside a shell call, after splitting at operators and unwrapping nested commands. Transient.
    attributes:
      - {name: envAssignments, type: list<string>, required: true, default: [], description: Variable names set or unset for this segment; values are never kept.}
      - {name: executable, type: string, required: true}
      - {name: globalFlags, type: list<string>, required: true, default: []}
      - {name: verbPath, type: list<string>, required: true, description: "The subcommand words after the global flags, such as [delete] or [pr, merge]."}
      - {name: hasDryRun, type: boolean, required: true, default: false}
      - {name: writeTargets, type: list<path>, required: true, default: [], description: Paths the segment writes by redirection or by a write command.}
      - {name: nested, type: list<CommandSegment>, required: true, default: [], description: "Commands inside $(...), backticks, sh -c or eval strings, and heredocs fed to a shell."}

  - name: GuardDecision
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: outcome, type: enum, required: true, allowed: [allow, block]}
      - {name: rule, type: string, required: false, description: Required when outcome is block.}
      - {name: reason, type: string, required: false, description: The message shown to the agent; it names the rule and never repeats arguments or content.}
      - {name: toolType, type: enum, required: true, allowed: [shell, file-edit, mcp]}
      - {name: mcpServer, type: string, required: false}
      - {name: mcpTool, type: string, required: false}

  - name: GuardAuditRecord
    kind: entity
    owner: CodingAgentGuard
    description: One JSON line per block in the audit log (REQ-006). Append-only.
    identifier: timestamp
    attributes:
      - {name: timestamp, type: datetime-utc, required: true}
      - {name: toolType, type: enum, required: true, allowed: [shell, file-edit, mcp]}
      - {name: rule, type: string, required: true}
      - {name: mcpServer, type: string, required: false}
      - {name: mcpTool, type: string, required: false}
    constraints:
      - Never holds command arguments, paths, file content, identities or tokens.
      - The timestamp is not unique on its own; a record is identified by its timestamp and its line position.

  - name: SessionIdentityVerdict
    kind: entity
    owner: CodingAgentGuard
    description: >
      The result of the identity check for one provider in one Claude Code session (BR4.1, BR4.5). One file per
      session and provider in the guard's state directory, which is owner-only, outside the repository and protected,
      and written only by the guard (BR4.7).
    identifier: [sessionId, provider]
    attributes:
      - {name: sessionId, type: string, required: true}
      - {name: provider, type: enum, required: true, allowed: [aws, github]}
      - {name: status, type: enum, required: true, allowed: [unchecked, confirmed, other, none], default: unchecked}
      - {name: checkedAt, type: datetime-utc, required: false}
      - {name: credentialFilesChangedAt, type: datetime-utc, required: false, description: The latest change time of the credential and configuration files the check rested on (BR4.8).}
      - {name: reasonCode, type: string, required: false, description: "Such as other-role, no-credentials or other-login; never the identity itself."}
    constraints:
      - Created exclusively; when two first checks race, the first written verdict stands (BR4.7).
      - Moves from unchecked to a settled status, and back to unchecked only when its credential files change (BR4.8) or its file cannot be trusted (BR4.7). See the lifecycle in functional-spec.md.

  - name: PullRequestFacts
    kind: value-object
    owner: GuardrailCiGate
    description: What a privileged check reads about a PR through the GitHub API and the event, as data only (REQ-008). Transient.
    attributes:
      - {name: number, type: integer, required: true}
      - {name: authorLogin, type: string, required: true}
      - {name: headSha, type: string, required: true}
      - {name: changedPaths, type: list<path>, required: true}
      - {name: labels, type: list<string>, required: true}
      - {name: labelEvents, type: list<LabelEvent>, required: true, description: Each labeled and unlabeled event with its actor and time.}
      - {name: settingsContent, type: text, required: false, description: The PR's .claude/settings.json, fetched as text and never executed.}
      - {name: body, type: text, required: true, description: Passed to the check through an environment variable only.}

  - name: LabelEvent
    kind: value-object
    owner: GuardrailCiGate
    attributes:
      - {name: action, type: enum, required: true, allowed: [labeled, unlabeled]}
      - {name: label, type: string, required: true}
      - {name: actorLogin, type: string, required: true}
      - {name: createdAt, type: datetime-utc, required: true}

  - name: CheckOutcome
    kind: value-object
    owner: GuardrailCiGate
    attributes:
      - {name: check, type: enum, required: true, allowed: [pr-evidence, guardrail-paths, settings-wiring, guard-tests, quality, pinning, traceability, iam-simulation, oidc-only]}
      - {name: status, type: enum, required: true, allowed: [pass, fail]}
      - {name: findings, type: list<string>, required: true, default: [], description: Plain messages with no secrets or PR-supplied text echoed back.}

  - name: RulesetPolicy
    kind: value-object
    owner: GuardrailCiGate
    description: The main branch ruleset this unit defines as part of contract C11 (decision Q7). Applied by the human.
    attributes:
      - {name: requiredChecks, type: list<string>, required: true}
      - {name: requiredApprovals, type: integer, required: true, default: 1, min: 1}
      - {name: dismissStaleApprovals, type: boolean, required: true, default: true}
      - {name: bypassActors, type: list<string>, required: true, default: [], constraints: [empty]}
      - {name: blocksForcePushAndDeletion, type: boolean, required: true, default: true}

relationships:
  - {from: GuardPolicy, to: PathPattern, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: McpToolRef, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: VerbFamily, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: CloudCliReadModel, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: CredentialSelector, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: ReadOnlyIdentityRef, cardinality: one-to-one, direction: owns}
  - {from: GuardPolicy, to: AgentIdentityRef, cardinality: one-to-one, direction: owns}
  - {from: ToolCallRequest, to: CommandSegment, cardinality: one-to-many, direction: produces, note: shell calls only}
  - {from: ToolCallRequest, to: GuardDecision, cardinality: one-to-one, direction: produces}
  - {from: GuardDecision, to: GuardAuditRecord, cardinality: one-to-zero-or-one, direction: produces, note: one record per block}
  - {from: ToolCallRequest, to: SessionIdentityVerdict, cardinality: many-to-one, direction: reads, note: by sessionId and provider}
  - {from: PullRequestFacts, to: LabelEvent, cardinality: one-to-many, direction: owns}
  - {from: PullRequestFacts, to: CheckOutcome, cardinality: one-to-many, direction: produces}
  - {from: CheckOutcome, to: GuardPolicy, cardinality: many-to-one, direction: reads, note: main's copy, for protected paths}
```

## Summary

- **GuardPolicy** is the single source of truth for the guard. It holds:
  - the protected paths, in the project and the home directory, and the read-only commands allowed to name them;
  - the MCP allowlist and the verb families;
  - the allow-reads-only model for `aws` (the Azure CLI is blocked outright);
  - the credential selectors;
  - references to the read-only AWS identity and the agent's GitHub identity;
  - where the guard keeps its state.

  It holds no secret and no account ID.
- A **ToolCallRequest** comes in for every shell, file-edit or MCP call. A shell call is split into **CommandSegments**, and every call ends in one **GuardDecision**. Each block writes one **GuardAuditRecord**.
- A **SessionIdentityVerdict** records, per session and provider, whether the session runs as the read-only AWS role and as the agent's GitHub machine user. It sits in a protected, owner-only folder only the guard writes, and it is checked again when the credential files change.
- On the CI side, **PullRequestFacts** and **LabelEvents** are read as data, and each check yields a **CheckOutcome**. The **RulesetPolicy** describes the `main` ruleset: the required checks, one approval with stale approvals dismissed, and no bypass.
