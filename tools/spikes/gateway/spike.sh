#!/bin/bash
# Gateway spike: create the throwaway resources, one step per call (REQ-109, REQ-100, REQ-102).
# You run every step, in this order, from the repository root, signed in with `az login`:
#
#   providers    register the resource providers the spike uses
#   base         resource group sre-lab-gw-spike (East US 2) and a Basic container registry
#   entra        app registration sre-lab-gw-spike: the audience of the gateway and the stub
#   apim         API Management, Consumption tier, with a system-assigned identity
#   stub         the stub k8s_read MCP server on Container Apps, behind Entra authentication
#                that admits only the gateway's identity
#   api          the k8s-tools API, its named values and policy.xml
#   foundry      only for `init-env.sh new`: Foundry resource (key auth off), project, Haiku 5.5
#   roles        you: Foundry Project Manager on the project; the project: AcrPull on the registry
#   agent-image  build the hosted agent's image in the registry, pinned by digest
#   agent        create the hosted agent, then admit its identity at the gateway and give it
#                Cognitive Services User on the Foundry resource
#   status       read-only: what exists now
#
# Every write uses `-o none`; no step prints an ID, a key, a token, your domain or your name.
set -euo pipefail
# shellcheck source=tools/spikes/gateway/common.sh
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
load_settings

step_providers() {
  local namespace
  for namespace in Microsoft.ApiManagement Microsoft.App Microsoft.ContainerRegistry \
    Microsoft.OperationalInsights Microsoft.CognitiveServices; do
    az provider register -n "$namespace" --wait -o none
  done
  echo "OK providers registered"
}

step_base() {
  az group create -n "$RG" -l "$LOC" --tags purpose=gateway-spike -o none
  az acr create -n "$ACR" -g "$RG" -l "$LOC" --sku Basic -o none
  az acr config authentication-as-arm update -r "$ACR" --status enabled -o none
  echo "OK resource group and registry created"
}

step_entra() {
  local app_id
  app_id=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg \
    --query appId -o tsv)
  az ad app update --id "$app_id" --identifier-uris "api://$app_id" -o none
  az ad sp create --id "$app_id" -o none
  save_state TOOL_APP_ID "$app_id"
  save_state TOOL_AUDIENCE "api://$app_id"
  echo "OK app registration $APP_NAME created"
}

step_apim() {
  az apim create -n "$APIM" -g "$RG" -l "$LOC" --sku-name Consumption \
    --publisher-email "$APIM_PUBLISHER_EMAIL" --publisher-name "$APIM_PUBLISHER_NAME" \
    --enable-managed-identity true -o none
  save_state APIM_OID "$(az apim show -n "$APIM" -g "$RG" --query identity.principalId -o tsv)"
  save_state GATEWAY_MCP_URL "https://$APIM.azure-api.net/tools/mcp"
  echo "OK API Management $APIM created (Consumption)"
}

auth_config_body() {
  jq -n --arg app "$TOOL_APP_ID" --arg aud "$TOOL_AUDIENCE" --arg tenant "$(tenant_id)" \
    --arg caller "$APIM_OID" '{properties: {
      platform: {enabled: true},
      globalValidation: {unauthenticatedClientAction: "Return401"},
      identityProviders: {azureActiveDirectory: {enabled: true,
        registration: {clientId: $app, openIdIssuer: ("https://sts.windows.net/" + $tenant + "/")},
        validation: {allowedAudiences: [$aud, $app],
          defaultAuthorizationPolicy: {allowedPrincipals: {identities: [$caller]}}}}}}}'
}

step_stub() {
  need TOOL_APP_ID TOOL_AUDIENCE APIM_OID
  local digest fqdn url
  az acr build -r "$ACR" -t k8s-read-stub:spike --platform linux/amd64 \
    "$HERE/stub_server" -o none
  digest=$(az acr repository show -n "$ACR" --image k8s-read-stub:spike --query digest -o tsv)
  az containerapp env create -n "$CAE" -g "$RG" -l "$LOC" -o none
  az containerapp create -n "$CA" -g "$RG" --environment "$CAE" \
    --image "$ACR.azurecr.io/k8s-read-stub@$digest" \
    --registry-server "$ACR.azurecr.io" --registry-identity system \
    --ingress external --target-port 8080 --min-replicas 1 --max-replicas 1 \
    --cpu 0.25 --memory 0.5Gi --env-vars "ALLOWED_CALLER_OID=$APIM_OID" -o none
  fqdn=$(az containerapp show -n "$CA" -g "$RG" --query properties.configuration.ingress.fqdn -o tsv)
  url="https://management.azure.com$(arm_rg "$RG")/providers/Microsoft.App/containerApps/$CA/authConfigs/current?api-version=$AUTH_API_VERSION"
  az rest --method put --url "$url" --body "$(auth_config_body)" \
    --headers Content-Type=application/json -o none
  save_state STUB_BASE_URL "https://$fqdn"
  save_state STUB_MCP_URL "https://$fqdn/mcp"
  echo "OK stub server running behind Entra authentication"
}

named_value() {
  local id="$1" value="$2" secret="$3"
  az apim nv create --service-name "$APIM" -g "$RG" --named-value-id "$id" \
    --display-name "$id" --value "$value" --secret "$secret" -o none
}

step_api() {
  need STUB_BASE_URL TOOL_AUDIENCE
  local method
  named_value kill-switch off false
  named_value tool-catalogue k8s_read false
  named_value tool-audience "$TOOL_AUDIENCE" false
  named_value tenant-id "$(tenant_id)" true
  named_value agent-oid pending true
  az apim api create --service-name "$APIM" -g "$RG" --api-id k8s-tools --path tools \
    --display-name "k8s tools (gateway spike)" --service-url "$STUB_BASE_URL" \
    --protocols https --subscription-required false -o none
  for method in POST GET DELETE; do
    az apim api operation create --service-name "$APIM" -g "$RG" --api-id k8s-tools \
      --operation-id "mcp-$(echo "$method" | tr '[:upper:]' '[:lower:]')" --url-template /mcp \
      --method "$method" --display-name "MCP $method" -o none
  done
  put_api_policy "$HERE/policy.xml"
  echo "OK API k8s-tools, named values and policy in place (agent-oid still pending)"
}

step_foundry() {
  if [ "$FOUNDRY_NEW" != "yes" ]; then
    echo "OK skipped: reusing the model test's Foundry resource"
    return 0
  fi
  need CLAUDE_ORG CLAUDE_CC
  local base body
  az cognitiveservices account create -n "$FOUNDRY_NAME" -g "$FOUNDRY_RG" -l "$LOC" \
    --kind AIServices --sku S0 --custom-domain "$FOUNDRY_NAME" --allow-project-management \
    --yes -o none
  az resource update --ids "$(foundry_id)" --set properties.disableLocalAuth=true -o none
  base="https://management.azure.com$(foundry_id)"
  body=$(jq -n --arg loc "$LOC" '{location: $loc, identity: {type: "SystemAssigned"}, properties: {}}')
  az rest --method put --url "$base/projects/$FOUNDRY_PROJECT?api-version=$FOUNDRY_API_VERSION" \
    --body "$body" --headers Content-Type=application/json -o none
  body=$(jq -n --arg m "$MODEL_DEPLOYMENT" --arg o "$CLAUDE_ORG" --arg cc "$CLAUDE_CC" \
    '{sku: {name: "DataZoneStandard", capacity: 10}, properties: {
      model: {format: "Anthropic", name: $m, version: "2"},
      modelProviderData: {organizationName: $o, countryCode: $cc, industry: "technology"},
      versionUpgradeOption: "NoAutoUpgrade", raiPolicyName: "Microsoft.DefaultV2"}}')
  az rest --method put \
    --url "$base/deployments/$MODEL_DEPLOYMENT?api-version=$FOUNDRY_API_VERSION" \
    --body "$body" --headers Content-Type=application/json -o none
  echo "OK Foundry resource (key auth off), project and $MODEL_DEPLOYMENT submitted"
}

step_roles() {
  local me project_id project_oid
  me=$(az ad signed-in-user show --query id -o tsv)
  project_id="$(foundry_id)/projects/$FOUNDRY_PROJECT"
  assign_role "$me" User "$project_id" "Foundry Project Manager" "Azure AI Project Manager"
  project_oid=$(az rest --method get \
    --url "https://management.azure.com$project_id?api-version=$FOUNDRY_API_VERSION" \
    --query identity.principalId -o tsv)
  assign_role "$project_oid" ServicePrincipal \
    "$(arm_rg "$RG")/providers/Microsoft.ContainerRegistry/registries/$ACR" AcrPull
  save_state FOUNDRY_PROJECT_ENDPOINT \
    "https://$FOUNDRY_NAME.services.ai.azure.com/api/projects/$FOUNDRY_PROJECT"
}

step_agent_image() {
  local digest
  az acr build -r "$ACR" -t spike-agent:spike --platform linux/amd64 "$HERE/agent" -o none
  digest=$(az acr repository show -n "$ACR" --image spike-agent:spike --query digest -o tsv)
  save_state AGENT_IMAGE "$ACR.azurecr.io/spike-agent@$digest"
  echo "OK agent image built and pinned by digest"
}

step_agent() {
  need AGENT_IMAGE GATEWAY_MCP_URL STUB_MCP_URL TOOL_AUDIENCE
  uv run --no-project --python 3.12 --with azure-ai-projects==2.11.0 \
    --with azure-identity==1.27.1 python "$HERE/deploy_agent.py" create
  load_settings
  need AGENT_OID
  az apim nv update --service-name "$APIM" -g "$RG" --named-value-id agent-oid \
    --value "$AGENT_OID" -o none
  assign_role "$AGENT_OID" ServicePrincipal "$(foundry_id)" "Cognitive Services User"
  echo "OK agent identity admitted at the gateway and allowed to call Claude"
}

step_status() {
  local kind
  echo "resource group: $(az group exists -n "$RG")"
  for kind in "apim show -n $APIM -g $RG --query provisioningState" \
    "containerapp show -n $CA -g $RG --query properties.runningStatus" \
    "acr show -n $ACR -g $RG --query provisioningState"; do
    # shellcheck disable=SC2086
    echo "${kind%% *}: $(az $kind -o tsv 2>/dev/null || echo absent)"
  done
  echo "app registration: $(az ad app list --display-name "$APP_NAME" --query 'length(@)' -o tsv)"
  echo "kill switch: $(az apim nv show --service-name "$APIM" -g "$RG" --named-value-id kill-switch \
    --query value -o tsv 2>/dev/null || echo absent)"
}

case "${1:-}" in
  providers) step_providers ;;
  base) step_base ;;
  entra) step_entra ;;
  apim) step_apim ;;
  stub) step_stub ;;
  api) step_api ;;
  foundry) step_foundry ;;
  roles) step_roles ;;
  agent-image) step_agent_image ;;
  agent) step_agent ;;
  status) step_status ;;
  *)
    echo "usage: spike.sh providers|base|entra|apim|stub|api|foundry|roles|agent-image|agent|status" >&2
    exit 2
    ;;
esac
