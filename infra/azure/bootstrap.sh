#!/usr/bin/env bash
# One-time bootstrap of the Azure lab subscription (plan Step 10;
# cicd-pipeline.md, "Bootstrap, once"; infrastructure-specification.md, "Root
# modules and layers"). It is a script, not a Terraform root, because it creates
# what Terraform itself needs before its first run.
#
# You run it once, from your own terminal, signed in with `az login` as the
# subscription's owner and with `gh auth login` as the repository's owner. The
# coding agent never runs it. It is safe to run again: every step first looks
# for what is already there, and brings the plan role to its current
# definition. It:
#   0. stops unless the GitHub environment `terraform-plan` exists and names
#      you as a required reviewer. GitHub creates an environment that a
#      workflow names with no protection at all, and the identity of step 4
#      trusts any job in that environment, so the protection comes first;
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
#   5. prints the four values to set as secrets of the `terraform-plan`
#      environment. They are identifiers, not credentials; all the same, do not
#      paste them into a file in the repository.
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

# Storage account and App Configuration names are global. The suffix is derived
# from the subscription ID, so a second run finds the same names.
suffix="$(printf '%s' "$subscription_id" | shasum -a 256 | cut -c1-8)"
readonly subscription_scope="/subscriptions/$subscription_id"

say "Subscription and tenant: read from your az login (not printed here)."
say "GitHub repository: $repository"

# --- 1. Resource providers ----------------------------------------------------
say "1/5 Registering resource providers ..."
for namespace in $PROVIDERS; do
  az provider register --namespace "$namespace" --only-show-errors --output none
done

# --- 2. Terraform state -------------------------------------------------------
say "2/5 Terraform state storage ..."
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
say "3/5 App Configuration store ..."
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
say "4/5 CI plan identity $PLAN_APP_NAME ..."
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

# --- 5. What to set in GitHub --------------------------------------------------
say "5/5 Done."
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
say "bootstrap: complete"
