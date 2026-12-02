#!/bin/bash
# Gateway spike: settings and helpers shared by spike.sh, killswitch.sh and teardown.sh.
# Sourced, never run. Bash 3.2 (macOS) compatible.
#
# Settings live outside Git, in ~/sre-lab-gateway-spike/ (mode 700):
#   env    written once by init-env.sh: names, region and your personal values
#   state  written by the steps: IDs and URLs the later steps need
# Nothing here prints a subscription, tenant, object ID, e-mail address or name.

SPIKE_DIR="$HOME/sre-lab-gateway-spike"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APIM_API_VERSION="2024-05-01"
FOUNDRY_API_VERSION="2025-10-01-preview"
AUTH_API_VERSION="2024-03-01"
export SPIKE_DIR HERE APIM_API_VERSION FOUNDRY_API_VERSION AUTH_API_VERSION

load_settings() {
  if [ ! -f "$SPIKE_DIR/env" ]; then
    echo "FAIL no settings: run tools/spikes/gateway/init-env.sh first" >&2
    exit 1
  fi
  # shellcheck source=/dev/null
  . "$SPIKE_DIR/env"
  if [ -f "$SPIKE_DIR/state" ]; then
    # shellcheck source=/dev/null
    . "$SPIKE_DIR/state"
  fi
}

save_state() {
  local key="$1" value="$2" file="$SPIKE_DIR/state"
  touch "$file"
  chmod 600 "$file"
  grep -v "^$key=" "$file" > "$file.new" || true
  printf '%s=%s\n' "$key" "$value" >> "$file.new"
  mv "$file.new" "$file"
  chmod 600 "$file"
  eval "$key=\$value"
}

need() {
  local name
  for name in "$@"; do
    if [ -z "${!name:-}" ]; then
      echo "FAIL setting $name is empty: run the earlier step that saves it" >&2
      exit 1
    fi
  done
}

sub_id() {
  az account show --query id -o tsv
}

tenant_id() {
  az account show --query tenantId -o tsv
}

arm_rg() {
  printf '/subscriptions/%s/resourceGroups/%s' "$(sub_id)" "$1"
}

apim_url() {
  printf 'https://management.azure.com%s/providers/Microsoft.ApiManagement/service/%s%s?api-version=%s' \
    "$(arm_rg "$RG")" "$APIM" "$1" "$APIM_API_VERSION"
}

foundry_id() {
  printf '%s/providers/Microsoft.CognitiveServices/accounts/%s' "$(arm_rg "$FOUNDRY_RG")" "$FOUNDRY_NAME"
}

put_api_policy() {
  local file="$1" body
  body=$(jq -n --rawfile xml "$file" '{properties: {format: "rawxml", value: $xml}}')
  az rest --method put --url "$(apim_url /apis/k8s-tools/policies/policy)" \
    --body "$body" --headers Content-Type=application/json -o none
}

assign_role() {
  local object_id="$1" principal_type="$2" scope="$3" role
  shift 3
  for role in "$@"; do
    if az role assignment create --assignee-object-id "$object_id" \
      --assignee-principal-type "$principal_type" --role "$role" --scope "$scope" -o none 2>/dev/null; then
      echo "OK role '$role' assigned"
      return 0
    fi
  done
  echo "FAIL could not assign any of the roles: $*" >&2
  return 1
}
