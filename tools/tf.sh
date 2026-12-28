#!/usr/bin/env bash
# Run Terraform in one of the three Azure roots with your private values
# (cicd-pipeline.md, "What you run for each apply"; infrastructure-specification.md,
# "Values kept outside Git"; u3's "The budget's place").
#
# You run it from your own terminal, signed in with `az login`. It reads the
# private values from the App Configuration store that infra/azure/bootstrap.sh
# created, passes them to Terraform as TF_VAR_ environment variables for this
# one command, and runs `terraform -chdir=infra/azure/<root>` with your
# arguments. It writes no file and prints no value. CI never uses it: CI plans
# with fixed placeholders.
#
# Usage:
#   tools/tf.sh permanent|lab|budget TERRAFORM_ARGUMENT...
#
# Examples:
#   tools/tf.sh permanent init -lockfile=readonly
#   tools/tf.sh permanent plan -out=permanent.tfplan
#   tools/tf.sh lab output -raw rancher_public_ip
#   tools/tf.sh budget plan -out=budget.tfplan
#
# The roots:
#   permanent  everything that has no hourly charge and outlives a teardown;
#   lab        what bills by the hour, removed at teardown;
#   budget     the US$200 budget alone (u3, BR6.1), which no command of the lab
#              tool plans, so that no teardown can remove it.
#
# Each root gets only the private values it declares as variables, listed per
# root below (private_variables), and the state account's name only where the
# root reads it (the lab, for the permanent layer's outputs). A store key that
# no listed variable names is never passed. tests/u3/test_tf_sh.py holds each
# list to the root's own variable declarations.
#
# For `init` it adds the state storage account to the backend configuration,
# for every root. For the lab layer you first set TF_VAR_rancher_image_version
# to an exact Ubuntu image version; the script refuses to plan or apply without
# it. The coding agent's read-only sign-in has no role on the App Configuration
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
  fail 2 "usage: tools/tf.sh permanent|lab|budget TERRAFORM_ARGUMENT..."
fi
# The Terraform variables each root is given, by name: those of its own that the
# App Configuration store holds (each key is the variable's name with - for _),
# and state_storage_account_name, which this script finds itself.
case "$1" in
  permanent)
    readonly private_variables="operator_email operator_object_id domain_name claude_org_name claude_country_code hosted_agent_principal_id coding_agent_object_id"
    ;;
  lab)
    readonly private_variables="allowlist_cidrs operator_object_id read_server_image_digest state_storage_account_name"
    ;;
  budget)
    readonly private_variables="operator_email"
    ;;
  *) fail 2 "the first argument must be permanent, lab or budget" ;;
esac
readonly root="$1"
shift

# takes VARIABLE: whether this root is given VARIABLE.
takes() {
  case " $private_variables " in
    *" $1 "*) return 0 ;;
  esac
  return 1
}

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
  variable="${key//-/_}"
  takes "$variable" || continue
  if [ "$variable" = allowlist_cidrs ]; then
    value="$(cidr_list "$value")" \
      || fail 1 "the key allowlist-cidrs must hold IPv4 ranges separated by commas"
  fi
  export "TF_VAR_$variable=$value"
done <<EOF
$values
EOF
unset values value

# After the store's keys, so that none of them can replace it.
if takes state_storage_account_name; then
  export TF_VAR_state_storage_account_name="$state_account"
fi

if [ "$1" = init ]; then
  shift
  exec terraform -chdir="$root_dir" init "-backend-config=storage_account_name=$state_account" "$@"
fi
exec terraform -chdir="$root_dir" "$@"
