#!/usr/bin/env bash
# Run Terraform in one of the two Azure layers with your private values
# (cicd-pipeline.md, "What you run for each apply"; infrastructure-specification.md,
# "Values kept outside Git").
#
# You run it from your own terminal, signed in with `az login`. It reads the
# private values from the App Configuration store that infra/azure/bootstrap.sh
# created, passes them to Terraform as TF_VAR_ environment variables for this
# one command, and runs `terraform -chdir=infra/azure/<root>` with your
# arguments. It writes no file and prints no value. CI never uses it: CI plans
# with fixed placeholders.
#
# Usage:
#   tools/tf.sh permanent|lab TERRAFORM_ARGUMENT...
#
# Examples:
#   tools/tf.sh permanent init -lockfile=readonly
#   tools/tf.sh permanent plan -out=permanent.tfplan
#   tools/tf.sh lab output -raw rancher_public_ip
#
# For `init` it adds the state storage account to the backend configuration.
# For the lab layer you first set TF_VAR_rancher_image_version to an exact
# Ubuntu image version; the script refuses to plan or apply without it.
# The coding agent's read-only sign-in has no role on the App Configuration
# store, so this script works only as you.
#
# Exit status: Terraform's own, or 2 for a usage error, or 1 when a value
# cannot be read. Written for macOS bash 3.2 and BSD tools as well as Linux.
set -euo pipefail

readonly STATE_GROUP=rg-sre-lab-state

fail() {
  printf 'tf.sh: %s\n' "$2" >&2
  exit "$1"
}

if [ "$#" -lt 2 ]; then
  fail 2 "usage: tools/tf.sh permanent|lab TERRAFORM_ARGUMENT..."
fi
case "$1" in
  permanent | lab) readonly root="$1" ;;
  *) fail 2 "the first argument must be permanent or lab" ;;
esac
shift

# The lab layer's VM image is pinned by you, for each plan: its version is
# never read from App Configuration and has no usable default (`latest` is
# only CI's placeholder). List the versions with
#   az vm image list --publisher Canonical --offer ubuntu-24_04-lts --sku server --all --location eastus2 --query "[].version" --output tsv | sort | tail -n 1
if [ "$root" = lab ]; then
  case "$1" in
    plan | apply | refresh | import)
      case "${TF_VAR_rancher_image_version:-}" in
        "" | latest)
          fail 2 "set TF_VAR_rancher_image_version to an exact Ubuntu image version first; the comment in tools/tf.sh has the command that lists them"
          ;;
      esac
      ;;
  esac
fi

repository="$(cd "$(dirname "$0")/.." && pwd)"
readonly root_dir="$repository/infra/azure/$root"
[ -d "$root_dir" ] || fail 2 "no such root: infra/azure/$root"

command -v az >/dev/null 2>&1 || fail 1 "the Azure CLI (az) is not installed"
command -v terraform >/dev/null 2>&1 || fail 1 "terraform is not installed"

ARM_SUBSCRIPTION_ID="$(az account show --query id --output tsv)" \
  || fail 1 "not signed in; run az login first"
ARM_TENANT_ID="$(az account show --query tenantId --output tsv)"
export ARM_SUBSCRIPTION_ID ARM_TENANT_ID

# Exactly one of each is expected in the resource group; more than one stops
# the run rather than picking the first.
state_account="$(az storage account list --resource-group "$STATE_GROUP" \
  --query "[?tags.purpose=='terraform-state'].name" --output tsv)"
[ -n "$state_account" ] || fail 1 "no state storage account in $STATE_GROUP; run infra/azure/bootstrap.sh first"
case "$state_account" in
  *[[:space:]]*) fail 1 "more than one state storage account in $STATE_GROUP; expected one" ;;
esac
export TF_VAR_state_storage_account_name="$state_account"

config_store="$(az appconfig list --resource-group "$STATE_GROUP" --query "[].name" --output tsv)"
[ -n "$config_store" ] || fail 1 "no App Configuration store in $STATE_GROUP; run infra/azure/bootstrap.sh first"
case "$config_store" in
  *[[:space:]]*) fail 1 "more than one App Configuration store in $STATE_GROUP; expected one" ;;
esac

# One read of the whole store: a line per key, the key and its value separated
# by a tab.
values="$(az appconfig kv list --name "$config_store" --auth-mode login --all \
  --query "[].[key, value]" --output tsv)" \
  || fail 1 "cannot read the App Configuration store; you need the App Configuration Data Reader or Data Owner role on it"

# cidr_list VALUE: turn "192.0.2.10/32, 192.0.2.20/32" into a JSON list.
cidr_list() {
  local compact
  compact="$(printf '%s' "$1" | tr -d '[:space:]')"
  case "$compact" in
    "" | *[!0-9./,]*) return 1 ;;
  esac
  printf '["%s"]' "$(printf '%s' "$compact" | sed 's/,/","/g')"
}

tab="$(printf '\t')"
while IFS="$tab" read -r key value; do
  case "$key" in
    allowlist-cidrs)
      TF_VAR_allowlist_cidrs="$(cidr_list "$value")" \
        || fail 1 "the key allowlist-cidrs must hold IPv4 ranges separated by commas"
      export TF_VAR_allowlist_cidrs
      ;;
    operator-email) export TF_VAR_operator_email="$value" ;;
    operator-object-id) export TF_VAR_operator_object_id="$value" ;;
    domain-name) export TF_VAR_domain_name="$value" ;;
    claude-org-name) export TF_VAR_claude_org_name="$value" ;;
    claude-country-code) export TF_VAR_claude_country_code="$value" ;;
    hosted-agent-principal-id) export TF_VAR_hosted_agent_principal_id="$value" ;;
    coding-agent-object-id) export TF_VAR_coding_agent_object_id="$value" ;;
    read-server-image-digest) export TF_VAR_read_server_image_digest="$value" ;;
    *) ;;
  esac
done <<EOF
$values
EOF
unset values

if [ "$1" = init ]; then
  shift
  exec terraform -chdir="$root_dir" init "-backend-config=storage_account_name=$state_account" "$@"
fi
exec terraform -chdir="$root_dir" "$@"
