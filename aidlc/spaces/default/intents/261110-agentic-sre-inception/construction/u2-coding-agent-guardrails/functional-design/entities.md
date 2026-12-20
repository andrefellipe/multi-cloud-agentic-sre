# Entities: u2-coding-agent-guardrails

The entity model for the coding-agent guardrails. The YAML block is the source of truth; `functional-spec.md` carries a derived diagram. Owners follow `inception/domain-design/components.md`: CodingAgentGuard owns GuardPolicy and GuardAuditRecord, and this design adds the per-session identity verdict to it. GuardrailCiGate owns no stored entity; its value objects exist only while a check or a review run lasts. The review action (REQ-074) is a CI workflow, so its policy sits with GuardrailCiGate.

This version follows the move to Azure (ADR-0013): the Azure CLI is the agent's cloud CLI, on reads only, under a separate Entra user (Q8); the AWS CLI is blocked until Phase 5 (Q9); and the review action reaches Claude on Foundry (Q10).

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
      - {name: protectedPathReadCommands, type: list<string>, required: true, description: "Commands that may name a protected path because they only read it, such as cat, grep and git diff (BR1.3). They never apply to a credential store (BR1.5)."}
      - {name: cloudCliReadModels, type: list<CloudCliReadModel>, required: true, constraints: [one for az and one for aws (BR3.6, BR3.8)]}
      - {name: secretReads, type: list<SecretReadRef>, required: true, description: "The one reviewed list of reads that return secrets, keys or tokens. BR3.8 draws the CLI deny list from it and BR6.8 the role's exclusions."}
      - {name: awsEnabled, type: boolean, required: true, default: false, description: "The AWS switch of BR3.9: false until Phase 5, so the AWS CLI and AWS-calling MCP tools are blocked."}
      - {name: guardStateDir, type: path, required: true, description: "Where the guard keeps the identity verdicts: under the user's cache directory, outside the repository, owner-only and protected (BR4.7)."}
      - {name: localIdentityFile, type: path, required: true, description: "The file outside the repository that names the designated read-only identities on this machine (BR4.2). Protected; written by the human during setup (W9)."}
      - {name: credentialSelectors, type: list<CredentialSelector>, required: true, description: The ways a command can pick other credentials, another Azure CLI folder or another sign-in (BR4.4, BR4.6).}
      - {name: allowedCloudVariables, type: list<string>, required: true, default: [], description: "The reviewed AZURE_ and ARM_ variables that name no credential, folder or sign-in method, which a command may set (BR4.4)."}
      - {name: startupFiles, type: list<PathPattern>, required: true, description: "The shell startup files the identity check reads and BR8.2 protects."}
      - {name: readOnlyIdentityRefs, type: list<ReadOnlyIdentityRef>, required: true, constraints: [one for azure; one for aws, used once awsEnabled is true]}
      - {name: agentGithubIdentity, type: AgentIdentityRef, required: true}
      - {name: auditLogPath, type: path, required: true, default: docs/evidence/hook-audit.jsonl}
      - {name: guardDeadlineSeconds, type: integer, required: true, default: 10, min: 1, constraints: [below the hook timeout set in the settings wiring]}
    constraints:
      - Holds no secret, token, tenant, subscription, object or account ID, and no personal value; identities are references resolved on the machine at run time from the local identity file.
      - Every rule it names has at least one allowed and one blocked test case (BR6.4), the dormant AWS rules included.

  - name: PathPattern
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: pattern, type: string, required: true, description: "A file or directory pattern, such as .github/** or .mcp.json."}
      - {name: scope, type: enum, required: true, allowed: [project, home], description: project patterns are relative to the project root; home patterns are under the user's home directory.}
      - {name: caseInsensitive, type: boolean, required: true, default: true, description: The default macOS file system ignores case, so .GITHUB/ is .github/.}
      - {name: credentialStore, type: boolean, required: true, default: false, description: "True for paths that hold tokens or keys, such as ~/.azure/ and the agent's Azure CLI folder; a shell segment may not name them even to read (BR1.5)."}

  - name: McpToolRef
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: server, type: string, required: true}
      - {name: source, type: enum, required: true, allowed: [project, user, connector, plugin], description: Where Claude Code says the server comes from; matching uses it as well as the name.}
      - {name: tool, type: string, required: true, description: An exact tool name; no wildcards on the allowlist.}
      - {name: cloud, type: enum, required: true, allowed: [none, azure, aws], default: none, description: "The cloud the tool calls with credentials, for the identity check (BR2.3) and the AWS switch (BR3.9). The first allowlist names only tools marked none."}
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
    description: Allow-reads-only model for one cloud CLI (decision Q4). The az model is active; the aws model is active only when awsEnabled is true (BR3.9).
    attributes:
      - {name: cli, type: enum, required: true, allowed: [az, aws]}
      - {name: readOperations, type: list<string>, required: true, description: "For az, the last command words that read, such as show, list, get, query, exists and words starting check-, list- or show-; for aws, the operation prefixes that read, such as describe, list, get, head, search, lookup and batch-get."}
      - {name: readCommands, type: list<string>, required: true, description: "Named reads, such as az graph query, or aws logs tail and sts get-caller-identity."}
      - {name: readOnlyExceptions, type: list<string>, required: true, description: "Reviewed operations allowed although their names do not read as reads, such as az monitor log-analytics query, az rest with GET against Azure Resource Manager, or aws logs start-query."}
      - {name: deniedEvenIfRead, type: list<string>, required: true, description: "Operations that read as reads but return secrets, keys or tokens, such as az account get-access-token, keyvault secret show and storage account keys list (BR3.6, BR3.8)."}

  - name: SecretReadRef
    kind: value-object
    owner: CodingAgentGuard
    description: One read that returns a secret, key or token, named in both forms the guardrails need (BR3.8, BR6.8).
    attributes:
      - {name: armOperation, type: string, required: false, description: "The Azure operation the role must exclude when it would otherwise count as a read, such as a configuration list that returns app settings."}
      - {name: cliCommands, type: list<string>, required: true, description: "The az commands that call it, such as webapp config appsettings list or webapp deployment list-publishing-credentials."}
      - {name: cliWordPattern, type: string, required: false, description: "A word pattern that catches a family of such commands, such as keys, secret, credential, connection-string, appsettings, sas or token."}

  - name: CredentialSelector
    kind: value-object
    owner: CodingAgentGuard
    attributes:
      - {name: provider, type: enum, required: true, allowed: [azure, aws, github, keychain]}
      - {name: kind, type: enum, required: true, allowed: [env-var, flag, command]}
      - {name: name, type: string, required: true, description: "Such as AZURE_CONFIG_DIR, --account-key, az login, AWS_PROFILE, GH_TOKEN or gh auth switch."}
      - {name: allowedValue, type: string, required: false, description: The one value that stays allowed, such as the read-only profile's name for --profile once AWS is enabled.}

  - name: ReadOnlyIdentityRef
    kind: value-object
    owner: CodingAgentGuard
    description: How the guard recognises the designated read-only identity of one cloud without storing an ID in the repository (REQ-012, REQ-013, REQ-014).
    attributes:
      - {name: cloud, type: enum, required: true, allowed: [azure, aws]}
      - {name: principalType, type: enum, required: false, allowed: [user], description: "Azure only: the read-only identity is a separate Entra user (Q8), so a service principal or managed identity is never it."}
      - {name: configDirSource, type: string, required: false, description: "Azure only: where the guard reads the path of the agent's own Azure CLI folder at run time, the local identity file."}
      - {name: principalSource, type: string, required: false, description: "Azure only: where the guard reads the user's object ID and tenant at run time, the local identity file."}
      - {name: profileName, type: string, required: false, description: "AWS only: the read-only profile's name in the local AWS configuration."}
      - {name: roleNamePrefix, type: string, required: false, description: "AWS only: the prefix of the role name that the read-only permission set provisions."}
      - {name: accountSource, type: string, required: false, description: "AWS only: where the account comes from at run time, the read-only profile's account in the local AWS configuration."}
    constraints:
      - The azure reference sets principalType, configDirSource and principalSource; the aws reference sets profileName, roleNamePrefix and accountSource.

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
      - {name: verbPath, type: list<string>, required: true, description: "The subcommand words after the global flags, such as [delete], [pr, merge] or [keyvault, secret, show]."}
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
      - {name: provider, type: enum, required: true, allowed: [azure, aws, github], description: aws verdicts exist only once awsEnabled is true.}
      - {name: status, type: enum, required: true, allowed: [unchecked, confirmed, other, none], default: unchecked}
      - {name: checkedAt, type: datetime-utc, required: false}
      - {name: watchedFilesChangedAt, type: datetime-utc, required: false, description: The latest change time of the credential, configuration and startup files the check rested on (BR4.8, BR8.2).}
      - {name: reasonCode, type: string, required: false, description: "Such as other-identity, not-a-user, wrong-config-dir, startup-file-selector, no-sign-in or other-login; never the identity itself."}
    constraints:
      - Created exclusively; when two first checks race, the first written verdict stands (BR4.7).
      - Moves from unchecked to a settled status, and back to unchecked only when its watched files change (BR4.8) or its file cannot be trusted (BR4.7). See the lifecycle in functional-spec.md.

  - name: PullRequestFacts
    kind: value-object
    owner: GuardrailCiGate
    description: What a privileged check reads about a PR through the GitHub API and the event, as data only (REQ-008). Transient.
    attributes:
      - {name: number, type: integer, required: true}
      - {name: authorLogin, type: string, required: true}
      - {name: headSha, type: string, required: true}
      - {name: fromFork, type: boolean, required: true, description: True when the head branch lives in a fork; the review action never runs then (BR6.11).}
      - {name: changedPaths, type: list<path>, required: true}
      - {name: labels, type: list<string>, required: true}
      - {name: labelEvents, type: list<LabelEvent>, required: true, description: Each labeled and unlabeled event with its actor and time.}
      - {name: settingsContent, type: text, required: false, description: The PR's .claude/settings.json, fetched as text and never executed.}
      - {name: roleDefinitionContent, type: text, required: false, description: "The PR's Terraform file for the agent's read-only role, fetched as text and never run (BR6.8)."}
      - {name: body, type: text, required: true, description: Passed to the check through an environment variable only.}

  - name: LabelEvent
    kind: value-object
    owner: GuardrailCiGate
    attributes:
      - {name: action, type: enum, required: true, allowed: [labeled, unlabeled]}
      - {name: label, type: string, required: true}
      - {name: actorLogin, type: string, required: true}
      - {name: createdAt, type: datetime-utc, required: true}

  - name: ReadOnlyRoleFacts
    kind: value-object
    owner: GuardrailCiGate
    description: What the read-only-role check reads about the agent's custom role, from the PR's Terraform text or from Azure through OIDC (BR6.8). Transient; holds no ID in its output.
    attributes:
      - {name: source, type: enum, required: true, allowed: [pr-terraform, live]}
      - {name: actions, type: list<string>, required: true}
      - {name: notActions, type: list<string>, required: true, description: Must include the armOperation of every SecretReadRef in the policy.}
      - {name: dataActions, type: list<string>, required: true, constraints: [empty]}
      - {name: assignments, type: list<RoleAssignmentFact>, required: false, description: Live source only.}

  - name: RoleAssignmentFact
    kind: value-object
    owner: GuardrailCiGate
    description: What the check finds about the principal the agent's role is assigned to (BR6.8). Holds counts, never IDs.
    attributes:
      - {name: principalType, type: enum, required: true, allowed: [User, ServicePrincipal, Group, Other]}
      - {name: otherRoleCount, type: integer, required: true, min: 0, description: "How many other Azure roles the principal holds, directly or through a group, at any management group the subscription inherits from, the subscription, or any resource group or resource in it; must be 0."}
      - {name: groupCount, type: integer, required: true, min: 0, description: How many groups the principal belongs to; must be 0.}
      - {name: directoryRoleCount, type: integer, required: true, min: 0, description: How many Entra directory roles the principal holds; must be 0.}

  - name: CiIdentityRef
    kind: value-object
    owner: GuardrailCiGate
    description: One Entra identity CI may sign in as through GitHub OIDC (BR6.9). Its IDs are environment secrets, never in the repository.
    attributes:
      - {name: environment, type: enum, required: true, allowed: [terraform-plan, guardrail-checks, claude-review]}
      - {name: purpose, type: string, required: true, description: "terraform plan; the read-only-role check; or calls to the Claude deployments on Foundry."}
      - {name: allowedAccess, type: string, required: true, description: "Read-only access to the lab and its Terraform state; reads of role definitions and assignments, group memberships and directory roles only; or only the role that calls the Claude deployments on the Foundry project."}
      - {name: runGate, type: enum, required: true, allowed: [owner-approval, main-only, same-repository-pr], description: "terraform-plan waits for your approval because its job runs PR code; guardrail-checks accepts runs from main only; claude-review accepts PRs from this repository's branches, never forks."}
    constraints:
      - Each federated credential trusts only its own environment.

  - name: ReviewActionPolicy
    kind: value-object
    owner: GuardrailCiGate
    description: How the CI review action asks Claude on Foundry to review a PR (REQ-074, decision Q10). Lives in the workflow file, a protected path.
    attributes:
      - {name: triggers, type: list<enum>, required: true, allowed: [opened, ready_for_review, labeled-claude-review], description: "All three (Q10); pushes to an open PR do not start a review."}
      - {name: model, type: string, required: true, default: claude-sonnet-5-5}
      - {name: identity, type: CiIdentityRef, required: true, constraints: [environment is claude-review]}
      - {name: githubPermissions, type: list<string>, required: true, description: "Contents read and pull requests write (comments) only."}
      - {name: tools, type: list<string>, required: true, description: Reading the repository and posting comments; no shell.}
      - {name: maxTurns, type: integer, required: true, min: 1, description: Bounds each run's model use (REQ-130).}
      - {name: allowedBots, type: list<string>, required: true, default: [], description: "The runtime SRE agent's GitHub App (u6), added when u6 creates it (REQ-073, BR6.10). The coding agent's machine user is not a bot and needs no entry."}
      - {name: requiredCheck, type: boolean, required: true, default: false, description: Advisory; a Foundry outage never blocks a merge.}
      - {name: mayApprove, type: boolean, required: true, default: false, constraints: [always false]}

  - name: CheckOutcome
    kind: value-object
    owner: GuardrailCiGate
    attributes:
      - {name: check, type: enum, required: true, allowed: [pr-evidence, guardrail-paths, settings-wiring, guard-tests, quality, pinning, traceability, read-only-role, oidc-only]}
      - {name: status, type: enum, required: true, allowed: [pass, fail]}
      - {name: findings, type: list<string>, required: true, default: [], description: Plain messages with no secrets, IDs or PR-supplied text echoed back.}

  - name: RulesetPolicy
    kind: value-object
    owner: GuardrailCiGate
    description: The main branch ruleset this unit defines as part of contract C11 (decision Q7). Applied by the human.
    attributes:
      - {name: requiredChecks, type: list<string>, required: true}
      - {name: requiredApprovals, type: integer, required: true, default: 1, min: 1}
      - {name: dismissStaleApprovals, type: boolean, required: true, default: true}
      - {name: requireLastPushApproval, type: boolean, required: true, default: false, description: "Stays false, so you can approve a PR after pushing to its branch yourself (BR7.4); dismissStaleApprovals still clears an approval when anyone pushes after it."}
      - {name: bypassActors, type: list<string>, required: true, default: [], constraints: [empty]}
      - {name: blocksForcePushAndDeletion, type: boolean, required: true, default: true}

relationships:
  - {from: GuardPolicy, to: PathPattern, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: McpToolRef, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: VerbFamily, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: CloudCliReadModel, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: CredentialSelector, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: SecretReadRef, cardinality: one-to-many, direction: owns}
  - {from: GuardPolicy, to: ReadOnlyIdentityRef, cardinality: one-to-many, direction: owns, note: one per cloud}
  - {from: GuardPolicy, to: AgentIdentityRef, cardinality: one-to-one, direction: owns}
  - {from: ToolCallRequest, to: CommandSegment, cardinality: one-to-many, direction: produces, note: shell calls only}
  - {from: ToolCallRequest, to: GuardDecision, cardinality: one-to-one, direction: produces}
  - {from: GuardDecision, to: GuardAuditRecord, cardinality: one-to-zero-or-one, direction: produces, note: one record per block}
  - {from: ToolCallRequest, to: SessionIdentityVerdict, cardinality: many-to-one, direction: reads, note: by sessionId and provider}
  - {from: PullRequestFacts, to: LabelEvent, cardinality: one-to-many, direction: owns}
  - {from: PullRequestFacts, to: CheckOutcome, cardinality: one-to-many, direction: produces}
  - {from: CheckOutcome, to: GuardPolicy, cardinality: many-to-one, direction: reads, note: main's copy, for protected paths}
  - {from: CheckOutcome, to: ReadOnlyRoleFacts, cardinality: one-to-many, direction: reads, note: read-only-role check only}
  - {from: ReadOnlyRoleFacts, to: RoleAssignmentFact, cardinality: one-to-many, direction: owns}
  - {from: ReviewActionPolicy, to: CiIdentityRef, cardinality: many-to-one, direction: reads}
  - {from: ReviewActionPolicy, to: PullRequestFacts, cardinality: one-to-many, direction: reads}
```

## Summary

- **GuardPolicy** is the single source of truth for the guard. It holds:
  - the protected paths, in the project and the home directory, marking which hold credentials;
  - the read-only commands allowed to name the other protected paths;
  - the MCP allowlist, each tool marked with the cloud it calls, and the verb families;
  - the allow-reads-only models for `az` and `aws`, and the AWS switch, which stays off until Phase 5;
  - one reviewed list of reads that return secrets, shared by the CLI deny list and the role check;
  - the credential selectors, the reviewed cloud variables and the shell startup files;
  - references to the read-only identity of each cloud and to the agent's GitHub identity;
  - where the guard keeps its state, and where it reads this machine's identity file.

  It holds no secret and no tenant, subscription, object or account ID.
- A **ToolCallRequest** comes in for every shell, file-edit or MCP call. A shell call is split into **CommandSegments**, and every call ends in one **GuardDecision**. Each block writes one **GuardAuditRecord**.
- A **SessionIdentityVerdict** records, per session and provider, whether the session signs in to Azure as the read-only Entra user through the agent's own Azure CLI folder, and acts on GitHub as the agent's machine user. An AWS verdict joins from Phase 5. Verdicts sit in a protected, owner-only folder only the guard writes, and are checked again when the files they rest on change.
- On the CI side, **PullRequestFacts** and **LabelEvents** are read as data, and each check yields a **CheckOutcome**.
  - The read-only-role check reads **ReadOnlyRoleFacts** from the PR's Terraform text and from Azure.
  - CI signs in only as one of three **CiIdentityRefs**, each bound to a GitHub environment: the plan identity, the role-check identity and the review identity.
  - The **ReviewActionPolicy** says when the review action runs, with which model and identity, and that it can only comment.
  - The **RulesetPolicy** describes the `main` ruleset: the required checks, one approval with stale approvals dismissed, no last-push rule, and no bypass.
