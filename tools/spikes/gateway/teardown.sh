#!/bin/bash
# Gateway spike: remove what spike.sh created, one step per call. Run each step only after
# the one before it succeeded:
#
#   agent       save the identity of every agent version, then delete the hosted agent and all
#               its versions (ends its sessions). If the versions cannot be read, nothing is
#               deleted
#   roles       only for `init-env.sh reuse`: remove the spike's role assignments on the
#               model test's Foundry resource and project (yours, and every agent identity's)
#   rg          delete the resource group sre-lab-gw-spike and everything in it
#   apim-purge  purge the soft-deleted API Management service, so its name is free again
#   foundry-purge  only for `init-env.sh new`: purge the soft-deleted Foundry resource
#   entra       delete the app registration sre-lab-gw-spike
#   local       delete ~/sre-lab-gateway-spike (settings and state)
#   check       read-only: confirm each of the above is gone
set -euo pipefail
# shellcheck source=tools/spikes/gateway/common.sh
. "$(cd "$(dirname "$0")" && pwd)/common.sh"

# The only roles `spike.sh roles` gives you on the Foundry project.
PROJECT_ROLES="roleDefinitionName=='Foundry Project Manager' || roleDefinitionName=='Azure AI Project Manager'"

agent_tool() {
  uv run --no-project --python 3.12 --with azure-ai-projects==2.11.0 \
    --with azure-identity==1.27.1 python "$HERE/deploy_agent.py" "$1"
}

# Object IDs of every agent identity the spike created, one per line. Each agent version can
# have its own, so `deploy_agent.py` saves them all in AGENT_OIDS; AGENT_OID is the latest.
agent_oids() {
  printf '%s' "${AGENT_OIDS:-${AGENT_OID:-}}" | tr ',' '\n'
}

agent_oid_count() {
  agent_oids | grep -c . || true
}

# How many of the agent identities Entra still knows.
entra_visible() {
  local oid count=0
  for oid in $(agent_oids); do
    if az ad sp show --id "$oid" -o none 2>/dev/null; then
      count=$((count + 1))
    fi
  done
  echo "$count"
}

# Role assignments at exactly this scope that match a filter. The filter is on principalId,
# not `--assignee`, so it needs no directory lookup and still finds a deleted principal's.
count_assignments() {
  az role assignment list --scope "$1" --query "length([?$2])" -o tsv
}

remove_assignments() {
  local ids
  ids=$(az role assignment list --scope "$1" --query "[?$2].id" -o tsv)
  if [ -n "$ids" ]; then
    # shellcheck disable=SC2086
    az role assignment delete --ids $ids -o none
  fi
}

step_agent() {
  agent_tool identities
  load_settings
  echo "agent identities in Entra before the delete: $(entra_visible) of $(agent_oid_count)"
  agent_tool delete
  echo "OK hosted agent deleted"
}

step_roles() {
  if [ "$FOUNDRY_NEW" = "yes" ]; then
    echo "OK skipped: the spike's own Foundry resource goes with the resource group"
    return 0
  fi
  local me oid foundry
  me=$(az ad signed-in-user show --query id -o tsv)
  foundry=$(foundry_id)
  remove_assignments "$foundry/projects/$FOUNDRY_PROJECT" "principalId=='$me' && ($PROJECT_ROLES)"
  for oid in $(agent_oids); do
    remove_assignments "$foundry" "principalId=='$oid'"
  done
  echo "OK spike role assignments on the model test's Foundry resource removed"
}

step_check() {
  echo "resource group exists: $(az group exists -n "$RG")"
  echo "soft-deleted API Management: $(az apim deletedservice list --query "[?name=='$APIM'] | length(@)" -o tsv)"
  echo "app registrations named $APP_NAME: $(az ad app list --display-name "$APP_NAME" --query 'length(@)' -o tsv)"
  if [ "$FOUNDRY_NEW" = "yes" ]; then
    echo "soft-deleted Foundry: $(az cognitiveservices account list-deleted --query "[?name=='$FOUNDRY_NAME'] | length(@)" -o tsv)"
  else
    local me oid foundry left=0
    me=$(az ad signed-in-user show --query id -o tsv)
    foundry=$(foundry_id)
    for oid in $(agent_oids); do
      left=$((left + $(count_assignments "$foundry" "principalId=='$oid'")))
    done
    echo "agent role assignments left on the Foundry resource: $left"
    echo "your spike role left on the Foundry project: $(count_assignments "$foundry/projects/$FOUNDRY_PROJECT" "principalId=='$me' && ($PROJECT_ROLES)")"
  fi
  echo "agent identities still in Entra: $(entra_visible) of $(agent_oid_count)"
}

step="${1:-}"
if [ "$step" = "local" ]; then
  rm -rf "$SPIKE_DIR"
  echo "OK local settings removed"
  exit 0
fi
load_settings

case "$step" in
  agent) step_agent ;;
  roles) step_roles ;;
  rg)
    az group delete -n "$RG" --yes -o none
    echo "OK resource group deleted"
    ;;
  apim-purge)
    az apim deletedservice purge --service-name "$APIM" --location "$LOC" -o none
    echo "OK API Management purged"
    ;;
  foundry-purge)
    if [ "$FOUNDRY_NEW" != "yes" ]; then
      echo "OK skipped: the model test's Foundry resource is not the spike's to purge"
      exit 0
    fi
    az cognitiveservices account purge -n "$FOUNDRY_NAME" -g "$FOUNDRY_RG" -l "$LOC" -o none
    echo "OK Foundry resource purged"
    ;;
  entra)
    need TOOL_APP_ID
    az ad app delete --id "$TOOL_APP_ID" -o none
    echo "OK app registration deleted"
    ;;
  check) step_check ;;
  *)
    echo "usage: teardown.sh agent|roles|rg|apim-purge|foundry-purge|entra|local|check" >&2
    exit 2
    ;;
esac
