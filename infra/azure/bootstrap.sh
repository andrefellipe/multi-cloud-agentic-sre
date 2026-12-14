#!/usr/bin/env bash
# One-time bootstrap of the Azure lab subscription (plan Step 10;
# cicd-pipeline.md, "Bootstrap, once"; infrastructure-specification.md, "Root
# modules and layers"), and u2's two CI identities (u2 plan Step 25; u2
# security-design.md SD-17; u2 cicd-pipeline.md, section 5). It is a script,
# not a Terraform root, because it creates what Terraform itself needs before
# its first run.
#
# You run it once, from your own terminal, signed in with `az login` as the
# subscription's owner and with `gh auth login` as the repository's owner. The
# coding agent never runs it. It is safe to run again: every step first looks
# for what is already there, and brings the plan role to its current
# definition. For the two CI identities of steps 5 and 6, a re-run repairs what
# is missing and changes nothing else. It:
#   0. stops unless the GitHub environment `terraform-plan` exists and names
#      you as a required reviewer. GitHub creates an environment that a
#      workflow names with no protection at all, and the identity of step 4
#      trusts any job in that environment, so the protection comes first.
#      For the same reason it stops unless `guardrail-checks` exists and
#      admits the branch `main` and nothing else, and `claude-review` exists
#      (steps 5 and 6 trust them). It also stops unless Azure names the
#      management group above the subscription. Nothing is created before
#      these checks pass;
#   1. registers the resource providers the two Terraform layers use (they
#      never register one themselves: the CI plan identity is read-only);
#   2. creates the resource group rg-sre-lab-state and the Terraform state
#      storage account: shared keys off, TLS 1.2, no public blobs, versioning
#      and soft delete on, Entra-only access; and its container `tfstate`;
#   3. creates the App Configuration store (Free tier, local authentication
#      off) and asks you, one value at a time, for the private values, which it
#      writes there as keys. What you type is not echoed and not saved to disk;
#   4. creates the CI plan identity `sre-lab-ci-plan` (LC14, REQ-152.1): an
#      Entra app with no secret and no certificate, one federated credential
#      for this repository's GitHub environment `terraform-plan`, the role
#      `sre-lab-plan-reader` on the subscription (read actions, and the one
#      AKS action a plan cannot do without), Storage Blob Data Reader
#      on the state container, and Microsoft Graph Application.Read.All;
#   5. creates the role-check identity `sre-lab-ci-role-check` (GC16,
#      REQ-013.3): an Entra app and service principal with no secret and no
#      certificate; one federated credential, for the environment
#      `guardrail-checks`; the custom role `sre-lab-ci-role-check-reader`,
#      which reads role definitions, role assignments and the subscription's
#      own record, and nothing else, assigned at the management group above the
#      subscription; and Microsoft Graph GroupMember.Read.All and RoleManagement.Read.Directory, which it
#      asks for and then consents to with your sign-in, as step 4 does. If
#      Azure refuses the role at that group and the group is the tenant's root
#      group, it stops and names the one-time elevation;
#   6. creates the review identity `sre-lab-ci-claude-review` (GC16,
#      REQ-074.1): an Entra app and service principal with no secret and no
#      certificate; one federated credential, for the environment
#      `claude-review`; and Cognitive Services User on the review's own
#      Foundry resource, aif-sre-review-<suffix> (foundry_review.tf;
#      ADR-0026). It never gets a role on the lab's shared Foundry resource,
#      aif-sre-lab-<suffix>, which holds the hosted agent's project (SD-16).
#      Steps 5 and 6 store each identity's client ID, the tenant and the
#      subscription as secrets of its environment with `gh secret set`, and
#      the review resource's name as `claude-review`'s
#      ANTHROPIC_FOUNDRY_RESOURCE. The values reach gh on standard input and
#      are never printed. They are rewritten on every run, since a secret
#      cannot be read back to compare;
#   7. prints the four values to set as secrets of the `terraform-plan`
#      environment. They are identifiers, not credentials; all the same, do not
#      paste them into a file in the repository.
#
# If the review's Foundry resource does not exist yet (a first bootstrap, before
# the permanent layer is applied), step 6 does everything else and the script
# ends with a line that says so: apply the permanent layer, then run it again.
#
# Usage:
#   infra/azure/bootstrap.sh
#
# The repository is the one `gh repo view` reports for this checkout. Written
# for macOS bash 3.2 and BSD tools as well as Linux.
set -euo pipefail

readonly LOCATION=eastus2
readonly STATE_GROUP=rg-sre-lab-state
readonly STATE_CONTAINER=tfstate
readonly PLAN_APP_NAME=sre-lab-ci-plan
readonly PLAN_ROLE_NAME=sre-lab-plan-reader
readonly PLAN_ENVIRONMENT=terraform-plan
readonly GITHUB_ISSUER=https://token.actions.githubusercontent.com
readonly TOKEN_EXCHANGE_AUDIENCE=api://AzureADTokenExchange
# Microsoft Graph's application ID, the same in every tenant.
readonly GRAPH_APP_ID=00000003-0000-0000-c000-000000000000
readonly TAGS="project=sre-lab layer=permanent teardown-policy=keep unit=u1"
readonly PROVIDERS="Microsoft.AlertsManagement Microsoft.ApiManagement Microsoft.App Microsoft.AppConfiguration
Microsoft.CognitiveServices Microsoft.Compute Microsoft.Consumption Microsoft.ContainerRegistry
Microsoft.ContainerService Microsoft.Dashboard Microsoft.DocumentDB Microsoft.Insights Microsoft.KeyVault
Microsoft.ManagedIdentity Microsoft.Monitor Microsoft.Network Microsoft.OperationalInsights
Microsoft.ServiceBus Microsoft.Storage Microsoft.Web"

# u2's two CI identities (SD-17). Each trusts one GitHub environment.
readonly ROLE_CHECK_APP_NAME=sre-lab-ci-role-check
readonly ROLE_CHECK_ROLE_NAME=sre-lab-ci-role-check-reader
readonly ROLE_CHECK_ENVIRONMENT=guardrail-checks
readonly ROLE_CHECK_GRAPH_PERMISSIONS="GroupMember.Read.All RoleManagement.Read.Directory"
readonly REVIEW_APP_NAME=sre-lab-ci-claude-review
readonly REVIEW_ENVIRONMENT=claude-review
readonly REVIEW_ROLE="Cognitive Services User"
# The permanent layer's resource group, which holds the review's Foundry
# resource (infra/azure/permanent/main.tf and foundry_review.tf), and the
# prefix of that resource's name. The lab's shared resource is named
# aif-sre-lab-<suffix> (foundry.tf); the review identity never gets a role there.
readonly LAB_GROUP=rg-sre-lab
readonly REVIEW_FOUNDRY_PREFIX=aif-sre-review-
readonly MANAGEMENT_GROUPS=/providers/Microsoft.Management/managementGroups
readonly RESOURCE_GRAPH_URL="https://management.azure.com/providers/Microsoft.ResourceGraph/resources?api-version=2021-03-01"
# The one-time elevation, for a Global Administrator, when the group above the
# subscription is the tenant's root group (Microsoft Learn, "Elevate access to
# manage all Azure subscriptions and management groups").
readonly ELEVATE_COMMAND='az rest --method post --url "/providers/Microsoft.Authorization/elevateAccess?api-version=2016-07-01"'
readonly RUNBOOK=docs/runbooks/u2-coding-agent-guardrails.md
# The key IDs of an app's or service principal's secrets and certificates.
readonly CREDENTIAL_KEYS_QUERY="[passwordCredentials[].keyId, keyCredentials[].keyId][]"
# One line that sums up a role definition: its ID, a GUID; its actions, sorted;
# its not actions, data actions and not data actions; and its assignable scopes.
# Nothing when the list does not hold the role.
readonly ROLE_SUMMARY_QUERY="[].join('|', [name, join(' ', sort(permissions[].actions[])), join(' ', permissions[].notActions[]), join(' ', permissions[].dataActions[]), join(' ', permissions[].notDataActions[]), join(' ', assignableScopes)])"

say() {
  printf '%s\n' "$*"
}

fail() {
  printf 'bootstrap: %s\n' "$*" >&2
  exit 1
}

# retry SECONDS DESCRIPTION COMMAND...: run COMMAND every 10 s until it works.
# A new role assignment can take a few minutes to take effect.
retry() {
  local deadline=$((SECONDS + $1)) description="$2"
  shift 2
  until "$@" >/dev/null 2>&1; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      fail "timed out: $description"
    fi
    sleep 10
  done
}

# one_name WHAT NAMES: stop when a lookup that must find at most one object
# found several, rather than adopt the first. NAMES is az's tsv output, one
# name a line.
one_name() {
  case "$2" in
    *[[:space:]]*) fail "found more than one $1; expected at most one. Remove or rename the extra one, then run this again" ;;
  esac
}

# github_repository: print owner/name of this checkout's repository.
github_repository() {
  (cd "$(dirname "$0")" && gh repo view --json nameWithOwner --jq .nameWithOwner)
}

# environment_reviewers: print the logins of the environment's required
# reviewers, one a line; nothing when it has no such rule. Fails when the
# environment does not exist.
environment_reviewers() {
  gh api "repos/$repository/environments/$PLAN_ENVIRONMENT" \
    --jq '.protection_rules[]? | select(.type == "required_reviewers") | .reviewers[]?.reviewer.login'
}

# --- Helpers for u2's two CI identities (steps 0, 5 and 6) ----------------------

# lower TEXT: print TEXT in lower case. Azure compares scopes without case.
lower() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

# has_line LINES WANTED: true when one line of LINES is exactly WANTED.
has_line() {
  local line
  while IFS= read -r line; do
    if [ "$line" = "$2" ]; then
      return 0
    fi
  done <<EOF
$1
EOF
  return 1
}

# environment_stop ENVIRONMENT PROBLEM: stop before anything is created.
environment_stop() {
  printf 'bootstrap: the GitHub environment %s %s.\n' "$1" "$2" >&2
  printf 'Nothing was created. Set up the environments %s and %s as %s says (rollout step 5), then run this script again.\n' \
    "$ROLE_CHECK_ENVIRONMENT" "$REVIEW_ENVIRONMENT" "$RUNBOOK" >&2
  exit 1
}

# check_ci_environments: stop unless guardrail-checks admits the branch main
# and nothing else, and claude-review exists (SD-17). The role-check identity
# trusts every job in guardrail-checks, so only main's copy of a workflow may
# run there; a PR's branch must never reach it (BR6.9).
check_ci_environments() {
  local branches policies
  if ! branches="$(gh api "repos/$repository/environments/$ROLE_CHECK_ENVIRONMENT" \
    --jq 'if .deployment_branch_policy == null then "all" elif .deployment_branch_policy.custom_branch_policies then "custom" else "protected" end' \
    2>/dev/null)"; then
    environment_stop "$ROLE_CHECK_ENVIRONMENT" "does not exist"
  fi
  if [ "$branches" != custom ]; then
    environment_stop "$ROLE_CHECK_ENVIRONMENT" "does not limit its deployment branches to main by name"
  fi
  if ! policies="$(gh api "repos/$repository/environments/$ROLE_CHECK_ENVIRONMENT/deployment-branch-policies" \
    --jq '.branch_policies[] | "\(.type // "branch") \(.name)"' 2>/dev/null)"; then
    policies=""
  fi
  if [ "$policies" != "branch main" ]; then
    environment_stop "$ROLE_CHECK_ENVIRONMENT" "must admit the branch main and nothing else"
  fi
  if ! gh api "repos/$repository/environments/$REVIEW_ENVIRONMENT" --jq .name >/dev/null 2>&1; then
    environment_stop "$REVIEW_ENVIRONMENT" "does not exist"
  fi
}

# parent_management_group: print the name of the management group directly
# above the subscription: the first entry of the subscription's ancestor chain
# in Azure Resource Graph (a query, not a change, though it is a POST). The
# tenant's root group is named by the tenant ID. Prints nothing when Azure
# gives no chain.
parent_management_group() {
  local query="resourcecontainers | where type =~ 'microsoft.resources/subscriptions' | project parent = tostring(properties.managementGroupAncestorsChain[0].name)"
  az rest --method post --url "$RESOURCE_GRAPH_URL" \
    --body "{\"subscriptions\":[\"$subscription_id\"],\"query\":\"$query\",\"options\":{\"resultFormat\":\"objectArray\"}}" \
    --query "data[0].parent" --output tsv
}

# refused_at_management_group WHAT: stop after Azure refused WHAT at the
# management group above the subscription for lack of rights.
refused_at_management_group() {
  if [ "$management_group_is_root" = true ]; then
    printf 'bootstrap: Azure refused to %s at the management group above the subscription,\n' "$1" >&2
    printf 'which is the tenant root group. Writing there needs your elevated access, once.\n' >&2
    printf 'As a Global Administrator, run this, wait five minutes, then run this script again:\n' >&2
    printf '  %s\n' "$ELEVATE_COMMAND" >&2
    printf 'Remove the elevation as soon as this script completes, as %s says (rollout step 5).\n' "$RUNBOOK" >&2
  else
    printf 'bootstrap: Azure refused to %s at the management group above the subscription.\n' "$1" >&2
    printf 'You need Owner or User Access Administrator on that group. Get it, then run this script again.\n' >&2
  fi
  exit 1
}

# management_group_write WHAT COMMAND...: run an az command that writes at the
# management group above the subscription. It retries for up to ten minutes
# while a new role or service principal spreads, and stops at once when Azure
# refuses it for lack of rights. Azure's error text is not printed then, since
# it names IDs; on any other failure it is, as az itself would print it.
management_group_write() {
  local what="$1" deadline=$((SECONDS + 600)) errors
  shift
  while ! errors="$("$@" 2>&1 >/dev/null)"; do
    case "$errors" in
      *AuthorizationFailed* | *"does not have authorization"*) refused_at_management_group "$what" ;;
      # An earlier run created the role, and Azure's list left it out this time.
      *RoleDefinitionWithSameNameExists*) return 0 ;;
    esac
    if [ "$SECONDS" -ge "$deadline" ]; then
      printf '%s\n' "$errors" >&2
      fail "timed out: could not $what"
    fi
    sleep 10
  done
}

# ensure_app NAME: find the app registration named exactly NAME and its service
# principal, or create them, with no secret and no certificate. Sets
# app_client_id and app_principal_id. Stops when an app or service principal
# that was already there holds a secret or a certificate: an identity that
# signs in through GitHub OIDC must hold none (REQ-152.1), and this script
# never removes one.
ensure_app() {
  local name="$1" keys
  app_client_id="$(az ad app list --filter "displayName eq '$name'" --query "[].appId" --output tsv)"
  one_name "app registration named $name" "$app_client_id"
  if [ -z "$app_client_id" ]; then
    app_client_id="$(az ad app create --display-name "$name" \
      --sign-in-audience AzureADMyOrg --query appId --output tsv --only-show-errors)"
    say "    Created the app registration $name, with no secret and no certificate."
  else
    keys="$(az ad app show --id "$app_client_id" --query "$CREDENTIAL_KEYS_QUERY" --output tsv)"
    [ -z "$keys" ] || fail "the app registration $name holds a secret or a certificate, which an identity that signs in through GitHub OIDC must not hold. Remove it from your own terminal, then run this script again"
  fi
  app_principal_id="$(az ad sp list --filter "appId eq '$app_client_id'" --query "[0].id" --output tsv)"
  if [ -z "$app_principal_id" ]; then
    app_principal_id="$(az ad sp create --id "$app_client_id" --query id --output tsv --only-show-errors)"
  else
    keys="$(az ad sp show --id "$app_principal_id" --query "$CREDENTIAL_KEYS_QUERY" --output tsv)"
    [ -z "$keys" ] || fail "the service principal of $name holds a secret or a certificate, which an identity that signs in through GitHub OIDC must not hold. Remove it from your own terminal, then run this script again"
  fi
}

# ensure_federated_credential CLIENT_ID ENVIRONMENT: the app's one federated
# credential, named github-ENVIRONMENT, trusts that GitHub environment and
# nothing else. Creates it when it is missing and brings its subject back when
# it differs. Stops when the app has any other federated credential, since a
# second subject (a branch or pull_request) would let other jobs sign in.
ensure_federated_credential() {
  # Step 4 holds subject and credential_name as read-only globals, so these
  # locals take other names.
  local client_id="$1" environment="$2" fc_name fc_subject fc_parameters others existing
  fc_name="github-$environment"
  fc_subject="$subject_prefix:environment:$environment"
  fc_parameters="{\"name\":\"$fc_name\",\"issuer\":\"$GITHUB_ISSUER\",\"subject\":\"$fc_subject\",\"audiences\":[\"$TOKEN_EXCHANGE_AUDIENCE\"],\"description\":\"GitHub Actions, environment $environment only\"}"
  others="$(az ad app federated-credential list --id "$client_id" \
    --query "[?name!='$fc_name'].name" --output tsv)"
  [ -z "$others" ] || fail "the app for the environment $environment has a federated credential other than $fc_name. Remove it from your own terminal, then run this script again"
  existing="$(az ad app federated-credential list --id "$client_id" \
    --query "[?name=='$fc_name'].subject | [0]" --output tsv)"
  if [ -z "$existing" ]; then
    az ad app federated-credential create --id "$client_id" --only-show-errors --output none \
      --parameters "$fc_parameters"
    say "    Added its federated credential for the environment $environment."
  elif [ "$existing" != "$fc_subject" ]; then
    az ad app federated-credential update --id "$client_id" \
      --federated-credential-id "$fc_name" --only-show-errors --output none \
      --parameters "$fc_parameters"
    say "    Brought its federated credential back to the environment $environment."
  fi
}

# read_role_check_role: find the role-check role from the subscription, which
# lies below the group it is assignable at. Sets role_check_role_guid and
# role_check_role_found, its definition in ROLE_SUMMARY_QUERY's form. For some
# minutes after the role is created, Azure's list can show it and then leave it
# out again, so an empty answer is asked again for up to ten minutes.
read_role_check_role() {
  local deadline=$((SECONDS + 600)) found
  while :; do
    found="$(az role definition list --name "$ROLE_CHECK_ROLE_NAME" --scope "$subscription_scope" \
      --query "$ROLE_SUMMARY_QUERY" --output tsv)"
    if [ -n "$found" ]; then
      break
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      fail "timed out: Azure does not list the role $ROLE_CHECK_ROLE_NAME. Wait a while, then run this again"
    fi
    sleep 10
  done
  role_check_role_guid="${found%%|*}"
  role_check_role_found="${found#*|}"
}

# ensure_role_check_role: the custom role reads role definitions, role
# assignments and the subscription's own record, and nothing else, and is
# assignable at the management group above the subscription only (REQ-013.3,
# ADR-0025). The check signs in to the subscription and asks Azure Resource
# Graph which management groups are above it, and both need to read that
# record. Creates the role when it is missing and brings it back to that
# definition when it differs.
ensure_role_check_role() {
  local existing
  existing="$(az role definition list --name "$ROLE_CHECK_ROLE_NAME" --scope "$subscription_scope" \
    --query "[].roleName" --output tsv)"
  one_name "role definition named $ROLE_CHECK_ROLE_NAME" "$existing"
  if [ -z "$existing" ]; then
    management_group_write "create the role $ROLE_CHECK_ROLE_NAME" \
      az role definition create --only-show-errors --output none \
      --role-definition "$role_check_definition"
    say "    The role $ROLE_CHECK_ROLE_NAME is there. Waiting until Azure lists it ..."
  fi
  read_role_check_role
  if [ "$(lower "$role_check_role_found")" != "$(lower "$role_check_summary")" ]; then
    management_group_write "bring the role $ROLE_CHECK_ROLE_NAME back to its definition" \
      az role definition update --only-show-errors --output none \
      --role-definition "$role_check_definition"
    say "    Brought the role $ROLE_CHECK_ROLE_NAME back to its definition."
  fi
}

# ensure_role_check_assignment: the role-check identity holds its role at the
# management group above the subscription. The assignments are read from the
# subscription, with those it inherits, so the read needs no right at the group.
# The role is known by its GUID there, because az stops when it looks up the name
# of a new role and Azure's list leaves it out (read_role_check_role). The write
# looks the name up too, but it is tried again.
ensure_role_check_assignment() {
  local scopes
  scopes="$(az role assignment list --scope "$subscription_scope" --include-inherited \
    --query "[?principalId=='$role_check_principal_id' && ends_with(roleDefinitionId, '/$role_check_role_guid')].scope" \
    --output tsv)"
  if has_line "$(lower "$scopes")" "$(lower "$management_group_scope")"; then
    return 0
  fi
  management_group_write "assign the role $ROLE_CHECK_ROLE_NAME" \
    az role assignment create --assignee-object-id "$role_check_principal_id" \
    --assignee-principal-type ServicePrincipal --role "$ROLE_CHECK_ROLE_NAME" \
    --scope "$management_group_scope" --only-show-errors --output none
  say "    Assigned $ROLE_CHECK_ROLE_NAME to it at that management group."
}

# graph_app_role_id PERMISSION: print the ID of Microsoft Graph's application
# permission named PERMISSION. It is looked up, not written here.
graph_app_role_id() {
  az ad sp show --id "$GRAPH_APP_ID" \
    --query "appRoles[?value=='$1' && contains(allowedMemberTypes, 'Application')].id | [0]" \
    --output tsv
}

# ensure_role_check_graph_permissions: the app asks for Graph's
# GroupMember.Read.All and RoleManagement.Read.Directory as application
# permissions, and its service principal holds both. A permission it does not
# ask for yet is added; when either is not granted yet, you give admin consent
# with your sign-in, as step 4 does for the plan identity.
ensure_role_check_graph_permissions() {
  local requested granted permission role_id consent_needed=false
  requested="$(az ad app show --id "$role_check_client_id" \
    --query "requiredResourceAccess[?resourceAppId=='$GRAPH_APP_ID'].resourceAccess[].id" --output tsv)"
  granted="$(az rest --method get \
    --url "https://graph.microsoft.com/v1.0/servicePrincipals/$role_check_principal_id/appRoleAssignments" \
    --query "value[].appRoleId" --output tsv)"
  for permission in $ROLE_CHECK_GRAPH_PERMISSIONS; do
    role_id="$(graph_app_role_id "$permission")"
    [ -n "$role_id" ] || fail "cannot find Microsoft Graph's $permission role"
    if ! has_line "$requested" "$role_id"; then
      az ad app permission add --id "$role_check_client_id" --api "$GRAPH_APP_ID" \
        --api-permissions "$role_id=Role" --only-show-errors --output none
      say "    Asked for Microsoft Graph $permission."
    fi
    if ! has_line "$granted" "$role_id"; then
      consent_needed=true
    fi
  done
  if [ "$consent_needed" = true ]; then
    say "    Giving admin consent to its Graph permissions with your sign-in ..."
    retry 300 "could not give admin consent to the role-check identity's Graph permissions" \
      az ad app permission admin-consent --id "$role_check_client_id" --only-show-errors
  fi
}

# ensure_review_role: the review identity holds Cognitive Services User on the
# review's own Foundry resource, and on nothing else (SD-16, ADR-0026). The
# scope is that resource's ID as Azure reports it for the review's name, and
# must end in exactly that account: never the lab's resource, never a child.
ensure_review_role() {
  local existing
  case "$(lower "$review_foundry_id")" in
    /subscriptions/*/providers/microsoft.cognitiveservices/accounts/"$review_foundry_name") ;;
    *) fail "the review identity's role would sit on a resource other than the review's Foundry resource" ;;
  esac
  existing="$(az role assignment list --scope "$review_foundry_id" --role "$REVIEW_ROLE" \
    --query "[?principalId=='$review_principal_id'].id" --output tsv)"
  if [ -n "$existing" ]; then
    return 0
  fi
  retry 600 "could not assign $REVIEW_ROLE to the review identity" \
    az role assignment create --assignee-object-id "$review_principal_id" \
    --assignee-principal-type ServicePrincipal --role "$REVIEW_ROLE" \
    --scope "$review_foundry_id" --only-show-errors --output none
  say "    Assigned $REVIEW_ROLE to it on the review's Foundry resource."
}

# set_environment_secret ENVIRONMENT NAME VALUE: store VALUE as the GitHub
# environment's secret NAME. The value reaches gh on standard input and is
# never printed.
set_environment_secret() {
  printf '%s' "$3" | gh secret set "$2" --env "$1" --repo "$repository" >/dev/null \
    || fail "could not set the secret $2 of the environment $1"
  say "    Secret $2 of the environment $1 set."
}

command -v az >/dev/null 2>&1 || fail "the Azure CLI (az) is not installed"
command -v shasum >/dev/null 2>&1 || fail "shasum is not installed"
command -v gh >/dev/null 2>&1 \
  || fail "the GitHub CLI (gh) is not installed; it is needed to check that the environment $PLAN_ENVIRONMENT is protected"
gh auth status >/dev/null 2>&1 \
  || fail "gh is not signed in; run gh auth login first, so that the environment $PLAN_ENVIRONMENT can be checked"

subscription_id="$(az account show --query id --output tsv)" \
  || fail "not signed in; run az login first"
tenant_id="$(az account show --query tenantId --output tsv)"
operator_object_id="$(az ad signed-in-user show --query id --output tsv)" \
  || fail "cannot read your own Entra user; sign in as a user, not a service principal"
repository="$(github_repository)" \
  || fail "gh repo view cannot tell which GitHub repository this checkout belongs to"
case "$repository" in
  */*/* | /* | */ | *[!A-Za-z0-9._/-]*) fail "gh repo view gave an unexpected repository name" ;;
  */*) ;;
  *) fail "gh repo view gave an unexpected repository name" ;;
esac

# --- 0. The GitHub environment is protected before anything trusts it ------------
# The plan identity below trusts every job that runs in this environment. An
# environment that a workflow merely names is created by GitHub with no
# protection rule, so it must exist, with you as its required reviewer, before
# the identity is created and before any value is handed over.
github_login="$(gh api user --jq .login)" || fail "gh cannot read your GitHub user"
if ! reviewers="$(environment_reviewers 2>/dev/null)"; then
  reviewers=""
fi
if ! printf '%s\n' "$reviewers" | grep -qx "$github_login"; then
  printf 'bootstrap: the GitHub environment %s does not exist, or you (%s) are not its required reviewer.\n' \
    "$PLAN_ENVIRONMENT" "$github_login" >&2
  printf 'Nothing was created. Create or protect it with this command, then run this script again:\n' >&2
  # The command is printed for you to run: its $(...) must not expand here.
  # shellcheck disable=SC2016
  printf '  gh api --method PUT "repos/%s/environments/%s" -F "reviewers[][type]=User" -F "reviewers[][id]=$(gh api user --jq .id)"\n' \
    "$repository" "$PLAN_ENVIRONMENT" >&2
  exit 1
fi

# --- 0b. The environments and the management group of u2's CI identities -------
# The role-check identity (step 5) trusts every job in guardrail-checks, and
# the review identity (step 6) every job in claude-review, so both must exist
# before either identity does (SD-17). You create them with gh api, as the u2
# runbook says; this script only checks them.
check_ci_environments

# The role-check role is assigned at the management group directly above the
# subscription (REQ-013.3). Its name is never printed.
if ! management_group="$(parent_management_group 2>/dev/null)"; then
  management_group=""
fi
case "$management_group" in
  "" | *[!A-Za-z0-9._\(\)-]*)
    fail "cannot read the management group above the subscription from Azure Resource Graph. Nothing was created. Check that your sign-in can read the subscription, then run this script again" ;;
esac
readonly management_group
readonly management_group_scope="$MANAGEMENT_GROUPS/$management_group"
if [ "$(lower "$management_group")" = "$(lower "$tenant_id")" ]; then
  readonly management_group_is_root=true
  say "The management group above the subscription is the tenant's root group."
else
  readonly management_group_is_root=false
  say "The management group above the subscription is below the tenant's root group."
fi
readonly role_check_definition="{\"Name\":\"$ROLE_CHECK_ROLE_NAME\",\"Description\":\"Reads role definitions, role assignments and the subscription record, for the daily read-only role check in CI (REQ-013.3).\",\"Actions\":[\"Microsoft.Authorization/roleDefinitions/read\",\"Microsoft.Authorization/roleAssignments/read\",\"Microsoft.Resources/subscriptions/read\"],\"NotActions\":[],\"DataActions\":[],\"NotDataActions\":[],\"AssignableScopes\":[\"$management_group_scope\"]}"
# The same definition as ROLE_SUMMARY_QUERY sums one up.
readonly role_check_summary="Microsoft.Authorization/roleAssignments/read Microsoft.Authorization/roleDefinitions/read Microsoft.Resources/subscriptions/read||||$management_group_scope"

# Storage account and App Configuration names are global. The suffix is derived
# from the subscription ID, so a second run finds the same names.
suffix="$(printf '%s' "$subscription_id" | shasum -a 256 | cut -c1-8)"
readonly subscription_scope="/subscriptions/$subscription_id"

say "Subscription and tenant: read from your az login (not printed here)."
say "GitHub repository: $repository"

# --- 1. Resource providers ----------------------------------------------------
say "1/7 Registering resource providers ..."
for namespace in $PROVIDERS; do
  az provider register --namespace "$namespace" --only-show-errors --output none
done

# --- 2. Terraform state -------------------------------------------------------
say "2/7 Terraform state storage ..."
# TAGS is a list of words on purpose.
# shellcheck disable=SC2086
az group create --name "$STATE_GROUP" --location "$LOCATION" --tags $TAGS \
  --only-show-errors --output none

state_account="$(az storage account list --resource-group "$STATE_GROUP" \
  --query "[?tags.purpose=='terraform-state'].name" --output tsv)"
one_name "state storage account in $STATE_GROUP" "$state_account"
if [ -z "$state_account" ]; then
  state_account="stsrelabtf$suffix"
  # shellcheck disable=SC2086
  az storage account create --name "$state_account" --resource-group "$STATE_GROUP" \
    --location "$LOCATION" --sku Standard_LRS --kind StorageV2 \
    --allow-shared-key-access false --allow-blob-public-access false \
    --min-tls-version TLS1_2 --https-only true \
    --tags $TAGS purpose=terraform-state --only-show-errors --output none
fi
az storage account blob-service-properties update --account-name "$state_account" \
  --resource-group "$STATE_GROUP" --enable-versioning true \
  --enable-delete-retention true --delete-retention-days 30 \
  --enable-container-delete-retention true --container-delete-retention-days 30 \
  --only-show-errors --output none
# Through Azure Resource Manager, so no data-plane role is needed yet.
if ! az storage container-rm show --storage-account "$state_account" \
  --resource-group "$STATE_GROUP" --name "$STATE_CONTAINER" >/dev/null 2>&1; then
  az storage container-rm create --storage-account "$state_account" \
    --resource-group "$STATE_GROUP" --name "$STATE_CONTAINER" \
    --only-show-errors --output none
fi
state_account_id="$(az storage account show --name "$state_account" \
  --resource-group "$STATE_GROUP" --query id --output tsv)"
readonly container_scope="$state_account_id/blobServices/default/containers/$STATE_CONTAINER"
# You read and write state with your own sign-in (use_azuread_auth).
az role assignment create --assignee-object-id "$operator_object_id" \
  --assignee-principal-type User --role "Storage Blob Data Contributor" \
  --scope "$container_scope" --only-show-errors --output none

# --- 3. App Configuration and the private values -------------------------------
say "3/7 App Configuration store ..."
config_store="$(az appconfig list --resource-group "$STATE_GROUP" --query "[].name" --output tsv)"
one_name "App Configuration store in $STATE_GROUP" "$config_store"
if [ -z "$config_store" ]; then
  config_store="appcs-sre-lab-$suffix"
  # shellcheck disable=SC2086
  az appconfig create --name "$config_store" --resource-group "$STATE_GROUP" \
    --location "$LOCATION" --sku Free --disable-local-auth true \
    --tags $TAGS --only-show-errors --output none
fi
config_store_id="$(az appconfig show --name "$config_store" --resource-group "$STATE_GROUP" \
  --query id --output tsv)"
az role assignment create --assignee-object-id "$operator_object_id" \
  --assignee-principal-type User --role "App Configuration Data Owner" \
  --scope "$config_store_id" --only-show-errors --output none
say "    Waiting until your role on the store works ..."
retry 600 "your App Configuration Data Owner role did not take effect" \
  az appconfig kv list --name "$config_store" --auth-mode login --top 1

# key_exists KEY: true when the store already holds KEY.
key_exists() {
  az appconfig kv show --name "$config_store" --auth-mode login --key "$1" \
    --query key --output tsv >/dev/null 2>&1
}

# ask_value KEY QUESTION [DEFAULT]: ask for a value without echoing it and
# store it under KEY. An empty answer keeps what the store holds, or takes
# DEFAULT, or skips the key.
ask_value() {
  local key="$1" question="$2" fallback="${3:-}" value="" state="not set yet"
  if key_exists "$key"; then
    state="already set; Enter keeps it"
  elif [ -n "$fallback" ]; then
    state="Enter takes the value from your sign-in"
  fi
  printf '    %s\n      %s (%s): ' "$key" "$question" "$state"
  IFS= read -r -s value
  printf '\n'
  if [ -z "$value" ]; then
    if key_exists "$key"; then
      return 0
    fi
    value="$fallback"
  fi
  if [ -z "$value" ]; then
    say "      Skipped. Run this script again to set it."
    return 0
  fi
  az appconfig kv set --name "$config_store" --auth-mode login --key "$key" \
    --value "$value" --yes --only-show-errors --output none
  say "      Stored."
}

say "    The private values. What you type is not shown."
ask_value allowlist-cidrs "your public address ranges in CIDR form, comma-separated, such as 192.0.2.10/32"
ask_value operator-email "your email address, for budget and operations alerts"
ask_value operator-object-id "your Entra object ID" "$operator_object_id"
ask_value domain-name "the domain you own, without the lab label, such as example.com"
ask_value claude-org-name "the organisation name for the Claude deployments (needed from PR 5)"
ask_value claude-country-code "its two-letter country code (needed from PR 5)"

# --- 4. The CI plan identity (LC14) --------------------------------------------
say "4/7 CI plan identity $PLAN_APP_NAME ..."
# An exact match on the name, never a prefix match, and never the first of
# several: an app someone else registered under a similar name is not adopted.
plan_client_id="$(az ad app list --filter "displayName eq '$PLAN_APP_NAME'" \
  --query "[].appId" --output tsv)"
one_name "app registration named $PLAN_APP_NAME" "$plan_client_id"
if [ -z "$plan_client_id" ]; then
  plan_client_id="$(az ad app create --display-name "$PLAN_APP_NAME" \
    --sign-in-audience AzureADMyOrg --query appId --output tsv --only-show-errors)"
fi
plan_principal_id="$(az ad sp list --filter "appId eq '$plan_client_id'" --query "[0].id" --output tsv)"
if [ -z "$plan_principal_id" ]; then
  plan_principal_id="$(az ad sp create --id "$plan_client_id" --query id --output tsv --only-show-errors)"
fi

# One subject, the GitHub environment: no pull_request and no branch subject,
# so no job outside that environment can get a token.
#
# The subject's repository part is what GitHub itself reports for this
# repository. With immutable subjects on, it carries the owner's and the
# repository's numeric IDs (repo:<owner>@<id>/<name>@<id>), and Entra matches
# the subject exactly, so the plain repo:<owner>/<name> form is refused with
# AADSTS700213 (first plan run of PR 2a, 2026-12-03).
subject_prefix="$(gh api "repos/$repository/actions/oidc/customization/sub" \
  --jq '.sub_claim_prefix // empty' 2>/dev/null || true)"
if [ -z "$subject_prefix" ]; then
  subject_prefix="repo:$repository"
fi
readonly subject="$subject_prefix:environment:$PLAN_ENVIRONMENT"
readonly credential_name="github-$PLAN_ENVIRONMENT"
readonly credential_parameters="{\"name\":\"$credential_name\",\"issuer\":\"$GITHUB_ISSUER\",\"subject\":\"$subject\",\"audiences\":[\"$TOKEN_EXCHANGE_AUDIENCE\"],\"description\":\"GitHub Actions, environment $PLAN_ENVIRONMENT only\"}"
existing_subject="$(az ad app federated-credential list --id "$plan_client_id" \
  --query "[?name=='$credential_name'].subject | [0]" --output tsv)"
if [ -z "$existing_subject" ]; then
  az ad app federated-credential create --id "$plan_client_id" --only-show-errors --output none \
    --parameters "$credential_parameters"
elif [ "$existing_subject" != "$subject" ]; then
  # The credential exists with another subject: bring it to the current one.
  az ad app federated-credential update --id "$plan_client_id" \
    --federated-credential-id "$credential_name" --only-show-errors --output none \
    --parameters "$credential_parameters"
fi

# Read-only on the subscription, plus the one action a plan cannot do without:
#   Microsoft.ContainerService/managedClusters/listClusterUserCredential/action
# The pinned azurerm provider calls it every time it refreshes the AKS cluster
# (kubernetes_cluster/r_read.go: ListClusterUserCredentials, unconditional), so
# without it every plan fails while the lab is up. It is inert here: local
# accounts are off, so the kubeconfig it returns holds no credential, only the
# API server's address and CA; using the cluster still takes an Entra sign-in
# with a Kubernetes data role, and this role has no data action; and the API
# server answers only the allow-listed addresses.
# The same holds for the three key-listing actions of Cosmos DB:
#   Microsoft.DocumentDB/databaseAccounts/listKeys/action
#   Microsoft.DocumentDB/databaseAccounts/readonlykeys/action
#   Microsoft.DocumentDB/databaseAccounts/listConnectionStrings/action
# The pinned azurerm provider calls all three every time it refreshes the
# ledger's account, and fails the read on a refusal (cosmos/
# cosmosdb_account_resource.go at v5.15.0: DatabaseAccountsListKeys,
# ListReadOnlyKeys, ListConnectionStrings, each "return fmt.Errorf"), so
# without them every plan fails once the account exists. They are inert here:
# the account has local authentication off, so its data plane refuses a key,
# and key-based metadata writes off, so a key changes nothing either
# (infra/azure/permanent/cosmos.tf). The keys are in Terraform state for the
# same reason, where this identity could already read them.
# No other listKeys action: the provider's reads of a storage account and of a
# Service Bus namespace go on without one (storage_account_resource.go
# tolerates the refusal, servicebus_namespace_resource.go logs it). A later PR
# adds an action only when its plan fails without it
# (infrastructure-specification.md, "Open points").
readonly role_definition="{\"Name\":\"$PLAN_ROLE_NAME\",\"Description\":\"Read-only access for terraform plan in CI (REQ-152.1).\",\"Actions\":[\"*/read\",\"Microsoft.ContainerService/managedClusters/listClusterUserCredential/action\",\"Microsoft.DocumentDB/databaseAccounts/listKeys/action\",\"Microsoft.DocumentDB/databaseAccounts/readonlykeys/action\",\"Microsoft.DocumentDB/databaseAccounts/listConnectionStrings/action\"],\"NotActions\":[],\"DataActions\":[],\"NotDataActions\":[],\"AssignableScopes\":[\"$subscription_scope\"]}"
existing_role="$(az role definition list --name "$PLAN_ROLE_NAME" --scope "$subscription_scope" \
  --query "[].roleName" --output tsv)"
one_name "role definition named $PLAN_ROLE_NAME" "$existing_role"
if [ -n "$existing_role" ]; then
  # A re-run brings the existing role to the definition above. Nothing else is
  # replaced or removed.
  az role definition update --only-show-errors --output none --role-definition "$role_definition"
else
  az role definition create --only-show-errors --output none --role-definition "$role_definition"
  say "    Waiting until the new role can be assigned ..."
  retry 600 "the role $PLAN_ROLE_NAME did not appear" \
    az role definition list --name "$PLAN_ROLE_NAME" --scope "$subscription_scope" --query "[0].id" --output tsv
fi
retry 600 "could not assign $PLAN_ROLE_NAME to the plan identity" \
  az role assignment create --assignee-object-id "$plan_principal_id" \
  --assignee-principal-type ServicePrincipal --role "$PLAN_ROLE_NAME" \
  --scope "$subscription_scope" --only-show-errors --output none
# Read state, and nothing more: no lease, no write (CI plans with -lock=false).
az role assignment create --assignee-object-id "$plan_principal_id" \
  --assignee-principal-type ServicePrincipal --role "Storage Blob Data Reader" \
  --scope "$container_scope" --only-show-errors --output none

# Microsoft Graph Application.Read.All, so the plan can read the app
# registrations the azuread provider manages. The role's ID is looked up, not
# written here.
graph_role_id="$(az ad sp show --id "$GRAPH_APP_ID" \
  --query "appRoles[?value=='Application.Read.All' && contains(allowedMemberTypes, 'Application')].id | [0]" \
  --output tsv)"
[ -n "$graph_role_id" ] || fail "cannot find Microsoft Graph's Application.Read.All role"
az ad app permission add --id "$plan_client_id" --api "$GRAPH_APP_ID" \
  --api-permissions "$graph_role_id=Role" --only-show-errors --output none
retry 300 "could not give admin consent to the plan identity's Graph permission" \
  az ad app permission admin-consent --id "$plan_client_id" --only-show-errors

# --- 5. The CI role-check identity (GC16, SD-17, REQ-013.3) ----------------------
# It reads, from main's copy of the gate workflow only, the agent's role
# definition and every role assignment from the management group above the
# subscription down, and Graph's group memberships and directory roles.
say "5/7 CI role-check identity $ROLE_CHECK_APP_NAME ..."
ensure_app "$ROLE_CHECK_APP_NAME"
readonly role_check_client_id="$app_client_id"
readonly role_check_principal_id="$app_principal_id"
ensure_federated_credential "$role_check_client_id" "$ROLE_CHECK_ENVIRONMENT"
ensure_role_check_role
ensure_role_check_assignment
ensure_role_check_graph_permissions
set_environment_secret "$ROLE_CHECK_ENVIRONMENT" AZURE_CLIENT_ID "$role_check_client_id"
set_environment_secret "$ROLE_CHECK_ENVIRONMENT" AZURE_TENANT_ID "$tenant_id"
set_environment_secret "$ROLE_CHECK_ENVIRONMENT" AZURE_SUBSCRIPTION_ID "$subscription_id"

# --- 6. The CI review identity (GC16, SD-16, SD-17, REQ-074.1) -------------------
# It calls Claude on the review's own Foundry resource for the review action.
# Its one role, Cognitive Services User, reaches everything on that resource
# (SD-16), which holds one Claude deployment and nothing else (ADR-0026).
say "6/7 CI review identity $REVIEW_APP_NAME ..."
ensure_app "$REVIEW_APP_NAME"
readonly review_client_id="$app_client_id"
readonly review_principal_id="$app_principal_id"
ensure_federated_credential "$review_client_id" "$REVIEW_ENVIRONMENT"
# The review resource's name, as the permanent layer derives it
# (infra/azure/permanent/foundry_review.tf: aif-sre-review-<name_suffix>, where
# main.tf's name_suffix is the first six hex digits of the subscription ID's
# SHA-256). An exact match on that name: never the lab's aif-sre-lab-<suffix>.
readonly review_foundry_name="$REVIEW_FOUNDRY_PREFIX${suffix:0:6}"
if ! review_foundry_id="$(az cognitiveservices account list --resource-group "$LAB_GROUP" \
  --query "[?name=='$review_foundry_name'].id" --output tsv 2>/dev/null)"; then
  review_foundry_id=""
fi
one_name "Foundry resource named $review_foundry_name" "$review_foundry_id"
readonly review_foundry_id
if [ -n "$review_foundry_id" ]; then
  ensure_review_role
else
  say "    The review's Foundry resource is not there yet; its role waits for the permanent layer."
fi
set_environment_secret "$REVIEW_ENVIRONMENT" AZURE_CLIENT_ID "$review_client_id"
set_environment_secret "$REVIEW_ENVIRONMENT" AZURE_TENANT_ID "$tenant_id"
set_environment_secret "$REVIEW_ENVIRONMENT" AZURE_SUBSCRIPTION_ID "$subscription_id"
if [ -n "$review_foundry_id" ]; then
  set_environment_secret "$REVIEW_ENVIRONMENT" ANTHROPIC_FOUNDRY_RESOURCE "$review_foundry_name"
fi

# --- 7. What to set in GitHub --------------------------------------------------
say "7/7 Done."
say ""
say "The environment $PLAN_ENVIRONMENT exists and names you ($github_login) as a required"
say "reviewer; that was checked before anything was created. Confirm it is still so in the"
say "repository settings before you set anything, then set these as the environment's"
say "secrets (not variables: a variable's value is printed in the public workflow log):"
say "  AZURE_CLIENT_ID          $plan_client_id"
say "  AZURE_TENANT_ID          $tenant_id"
say "  AZURE_SUBSCRIPTION_ID    $subscription_id"
say "  TFSTATE_STORAGE_ACCOUNT  $state_account"
say ""
say "The environments $ROLE_CHECK_ENVIRONMENT and $REVIEW_ENVIRONMENT already hold their"
say "identities' values as secrets, set by this script; there is nothing to set by hand there."
if [ -z "$review_foundry_id" ]; then
  fail "the review's Foundry resource is not in $LAB_GROUP yet, so the review identity has no role on it and $REVIEW_ENVIRONMENT has no ANTHROPIC_FOUNDRY_RESOURCE secret. Apply the permanent layer, then run this script again"
fi
say ""
say "bootstrap: complete"
