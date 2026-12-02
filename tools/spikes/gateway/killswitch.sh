#!/bin/bash
# Gateway spike: turn the kill switch on or off (contract C9 kill_switch, REQ-100).
#
#   killswitch.sh on|off [named-value|policy]
#
# named-value (default) sets the named value `kill-switch`, which policy.xml checks first.
# policy swaps the whole API policy for policy-deny-all.xml (on) or back to policy.xml (off).
# probe.py runs this script and measures how long the gateway takes to obey; you can also run
# it by hand. The last line is machine-readable for probe.py:
#   KILL-SWITCH <on|off> <mode> started=<epoch s> returned=<epoch s>
set -euo pipefail
# shellcheck source=tools/spikes/gateway/common.sh
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
load_settings

state="${1:-}"
mode="${2:-named-value}"
if [ "$state" != "on" ] && [ "$state" != "off" ]; then
  echo "usage: killswitch.sh on|off [named-value|policy]" >&2
  exit 2
fi

started=$(date +%s)
case "$mode" in
  named-value)
    az apim nv update --service-name "$APIM" -g "$RG" --named-value-id kill-switch \
      --value "$state" -o none
    ;;
  policy)
    if [ "$state" = "on" ]; then
      put_api_policy "$HERE/policy-deny-all.xml"
    else
      put_api_policy "$HERE/policy.xml"
    fi
    ;;
  *)
    echo "usage: killswitch.sh on|off [named-value|policy]" >&2
    exit 2
    ;;
esac
returned=$(date +%s)
echo "KILL-SWITCH $state $mode started=$started returned=$returned"
