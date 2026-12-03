# ADR-0016: The Collector's connection string reaches the cluster through the Rancher script

- Status: Accepted
- Date: 2026-12-03
- Requirements: REQ-022, REQ-023, REQ-103

## Context

The OpenTelemetry Collector on AKS sends the demo's traces and logs to the Application Insights resource `appi-sre-demo`. Its `azure_monitor` exporter needs that resource's connection string, which works as a credential while local authentication is on.

Two project rules pull against each other here:

- Changes reach clusters only through Git (Fleet).
- No secret, and no tenant, subscription or client ID, is written to Git. The repository is public.

The monitoring design said to try workload identity first, and named Key Vault with the AKS secrets add-on as the fallback. The first build of PR 3 did neither: it asked me to create a Kubernetes Secret by hand after every lab rebuild. An independent review flagged that, and also showed that the build's reason ("the exporter has no Entra option") was wrong: the exporter's documentation at contrib v0.163.0 describes sign-in through the `azureauth` extension, which supports workload identity.

## Decision

The Rancher configuration script, `tools/lab/configure_rancher_azure.py`, creates and updates the Secret `otel-collector-azure` in the `observability` namespace. It reads the connection string from Azure with my own sign-in at run time and writes it through Rancher's API for the cluster. I already run this script after every lab rebuild.

This is a second, deliberate exception to "clusters change only through Git", beside the cluster registration that the same script prepares. The exception is one Secret, named here, and nothing else.

`appi-sre-demo` keeps local authentication on, with a daily data cap on it and on the Log Analytics workspace, so a leaked string cannot run up an open-ended bill.

The connection string is not a Terraform output. It is still in the permanent layer's state as an attribute of the resource, which the design already accepts.

## Options considered

- **The Rancher script creates the Secret (chosen).** No extra manual step, no value in Git, and the exception sits in the one script that already holds the lab's post-apply steps. It costs a change to that script and its tests. The Collector's pod waits, unready, between Fleet's deploy and the script's run.
- **I create the Secret by hand.** What the first build did. One more step to remember after each rebuild, an undocumented cluster object, and a command that could create an empty Secret if the lookup failed.
- **Key Vault with the secrets add-on (the design's fallback).** Everything in Git, but the `SecretProviderClass` manifest must name the tenant and an identity's client ID, which the project keeps out of this public repository. Choosing it would mean relaxing that rule.
- **Keyless sign-in with workload identity and the `azureauth` extension.** The best end state: no secret anywhere and local authentication off. Not chosen now because it is unproven here: the extension is beta, the exporter's own document is inconsistent about Entra sign-in, and the pod would still need the client and tenant IDs delivered from outside Git. It needs a trial on the live lab.

## Consequences

- One Secret on the cluster is not described by Git. The script's documentation and this ADR are where it is described.
- After a lab rebuild the Collector reports nothing until the script has run. Writing the Secret is the script's last step; it waits up to 10 minutes for the namespace and says to run it again if Fleet has not deployed yet. It never creates the namespace, which Fleet owns.
- A changed connection string does not reach a running Collector, which reads it at start. On an update the script prints the restart command for me; it restarts nothing itself.
- A connection string that works as a credential exists while local authentication is on. The daily caps bound the cost of a leak; they do not prevent false data.
- Follow-up: try the keyless path on the live lab. If it works, turn local authentication off and remove the Secret step, and supersede this ADR.

## AI involvement

Claude's build agent first wrote the hand-made Secret and the wrong reason for it. A second agent's review caught both. Claude put three options to me and recommended the script; I chose it. I rejected creating the Secret by hand, and rejected the Key Vault add-on because of the IDs it puts in Git. Claude raised the keyless path after I had chosen, on the reviewer's evidence, and recommended keeping my choice with the caps and a follow-up.
