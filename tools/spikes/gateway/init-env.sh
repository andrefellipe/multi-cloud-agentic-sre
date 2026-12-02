#!/bin/bash
# Gateway spike: write ~/sre-lab-gateway-spike/env once (REQ-109).
#
#   init-env.sh reuse   use the Foundry resource, project and Haiku 5.5 deployment of the
#                       model test (~/sre-lab-foundry-test/env must still exist)
#   init-env.sh new     create a new Foundry resource, project and deployment in the spike's
#                       resource group (asks for the billing name and country that Anthropic's
#                       Marketplace terms need on a Claude deployment)
#
# It asks for the e-mail address and name that API Management needs as its publisher. Your
# answers go only into the env file (mode 600) and are never printed.
set -euo pipefail

mode="${1:-}"
if [ "$mode" != "reuse" ] && [ "$mode" != "new" ]; then
  echo "usage: init-env.sh reuse|new" >&2
  exit 2
fi

dir="$HOME/sre-lab-gateway-spike"
if [ -f "$dir/env" ]; then
  echo "FAIL $dir/env already exists; teardown.sh local removes it" >&2
  exit 1
fi

suffix=$(openssl rand -hex 3)
read -r -p "API Management publisher e-mail: " publisher_email
read -r -p "API Management publisher name: " publisher_name

if [ "$mode" = "reuse" ]; then
  test_env="$HOME/sre-lab-foundry-test/env"
  if [ ! -f "$test_env" ]; then
    echo "FAIL $test_env is gone; use init-env.sh new" >&2
    exit 1
  fi
  # shellcheck source=/dev/null
  . "$test_env"
  foundry_name="$NAME"
  foundry_rg="$RG"
  foundry_project="sre-lab-proj"
  foundry_new="no"
  claude_org="${CLAUDE_ORG:-}"
  claude_cc="${CLAUDE_CC:-}"
else
  foundry_name="sre-gw-foundry-$suffix"
  foundry_rg="sre-lab-gw-spike"
  foundry_project="sre-gw-proj"
  foundry_new="yes"
  read -r -p "Billing account name for the Claude deployment: " claude_org
  read -r -p "Billing country, two letters: " claude_cc
fi

mkdir -p "$dir"
chmod 700 "$dir"
umask 077
{
  printf 'RG=%s\n' "sre-lab-gw-spike"
  printf 'LOC=%s\n' "eastus2"
  printf 'SUFFIX=%s\n' "$suffix"
  printf 'APIM=%s\n' "apim-sre-gw-$suffix"
  printf 'ACR=%s\n' "acrsregw$suffix"
  printf 'CAE=%s\n' "cae-sre-gw-spike"
  printf 'CA=%s\n' "ca-k8s-read-stub"
  printf 'APP_NAME=%s\n' "sre-lab-gw-spike"
  printf 'AGENT=%s\n' "sre-gw-spike"
  printf 'MODEL_DEPLOYMENT=%s\n' "claude-haiku-5-5"
  printf 'FOUNDRY_NAME=%s\n' "$foundry_name"
  printf 'FOUNDRY_RG=%s\n' "$foundry_rg"
  printf 'FOUNDRY_PROJECT=%s\n' "$foundry_project"
  printf 'FOUNDRY_NEW=%s\n' "$foundry_new"
  printf 'APIM_PUBLISHER_EMAIL=%q\n' "$publisher_email"
  printf 'APIM_PUBLISHER_NAME=%q\n' "$publisher_name"
  printf 'CLAUDE_ORG=%q\n' "$claude_org"
  printf 'CLAUDE_CC=%q\n' "$claude_cc"
} > "$dir/env"
echo "OK settings written ($mode Foundry)"
