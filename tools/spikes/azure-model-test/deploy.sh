#!/bin/bash
set -euo pipefail
# shellcheck source=/dev/null
source ~/sre-lab-foundry-test/env
MODEL="$1"
VER="$2"
SKU="${3:-DataZoneStandard}"
CAP="${4:-10}"
SUB=$(az account show --query id -o tsv)
URL="https://management.azure.com/subscriptions/$SUB/resourceGroups/$RG/providers/Microsoft.CognitiveServices/accounts/$NAME/deployments/$MODEL?api-version=2025-10-01-preview"
BODY=$(jq -n --arg m "$MODEL" --arg v "$VER" --arg s "$SKU" --argjson c "$CAP" --arg o "$CLAUDE_ORG" --arg cc "$CLAUDE_CC" '{sku:{name:$s,capacity:$c},properties:{model:{format:"Anthropic",name:$m,version:$v},modelProviderData:{organizationName:$o,countryCode:$cc,industry:"technology"},versionUpgradeOption:"NoAutoUpgrade",raiPolicyName:"Microsoft.DefaultV2"}}')
az rest --method put --url "$URL" --body "$BODY" --headers Content-Type=application/json -o none
echo "SUBMITTED $MODEL $VER $SKU $CAP"
