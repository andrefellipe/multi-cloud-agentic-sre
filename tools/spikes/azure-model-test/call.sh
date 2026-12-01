#!/bin/bash
set -uo pipefail
# shellcheck source=/dev/null
source ~/sre-lab-foundry-test/env
MODEL="$1"
AUTH="${2:-key}"
OUT=~/sre-lab-foundry-test/out-$AUTH-$MODEL.json
if [ "$AUTH" = "entra" ]; then
  HDR="Authorization: Bearer $(az account get-access-token --scope https://ai.azure.com/.default --query accessToken -o tsv)"
else
  HDR="x-api-key: $(az cognitiveservices account keys list -n "$NAME" -g "$RG" --query key1 -o tsv)"
fi
BODY=$(jq -n --arg m "$MODEL" '{model:$m,max_tokens:10,messages:[{role:"user",content:"Reply with the single word ok."}]}')
CODE=$(printf '%s\n' "$HDR" | curl -s -o "$OUT" -w '%{http_code}' -X POST "https://$NAME.services.ai.azure.com/anthropic/v1/messages" -H @- -H "Content-Type: application/json" -H "anthropic-version: 2023-06-01" -d "$BODY")
echo "$AUTH $MODEL HTTP $CODE"
jq -r 'if .error then "ERROR " + (.error.message // (.error|tostring)) else "OK " + .model + " " + .stop_reason + " in=" + (.usage.input_tokens|tostring) + " out=" + (.usage.output_tokens|tostring) end' "$OUT"
