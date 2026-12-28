# Deploy the five function apps

Terraform creates the pipeline's four function apps, and the lab stop job's app of u3, empty (`infra/azure/permanent/functions.tf`). This page puts their code in them. You run it from the repository root, in your own terminal, signed in with `az login`, after the permanent layer was applied. The coding agent never runs these commands: its sign-in is read-only.

Each command is alone in its block, so that it can be pasted as it is. Send back only the line each step names, never the whole output.

## What is deployed

`tools/build/package.py` builds one zip per app in `build/packages/`: `intake`, `pipeline`, `starter`, `notifier` and `labstop`. Each holds the `agents` package, and at its root the app's `function_app.py`, its `host.json` and a `requirements.txt` exported from `uv.lock` with hashes. The `labstop` export adds the dependency group of the same name, the Azure Resource Manager clients, which only the stop job uses. Azure installs the requirements when it takes the package (a remote build), so the zip carries no dependency.

A build removes the older packages of the same kind, so each `build/packages/<app>-*.zip` below matches exactly one file.

## 1. Set the Slack webhook, once

The notifier reads the Slack webhook's address from the workload vault. Terraform never holds it. Skip this step when the secret is already there.

This reads the address without showing it or keeping it in the shell's history. Paste the address at the empty prompt and press Enter:

```
read -rs SLACK_WEBHOOK_URL
```

```
az keyvault secret set --vault-name "$(tools/tf.sh permanent output -raw key_vault_uri | sed -E 's|https://([^.]*)\..*|\1|')" --name slack-webhook-url --value "$SLACK_WEBHOOK_URL" --only-show-errors --output none && echo "slack webhook stored"
```

It must print `slack webhook stored`.

```
unset SLACK_WEBHOOK_URL
```

## 2. Build the packages

```
make package
```

It prints seven lines that end with `(compare this line with CI's)`: one per app and one per image (`session` and `read-server`). Send back the five of the apps.

## 3. Deploy each app

```
az functionapp deployment source config-zip --resource-group rg-sre-lab --name "func-sre-intake-$(tools/tf.sh permanent output -raw name_suffix)" --src build/packages/intake-*.zip --build-remote true --only-show-errors --output none && echo "intake deployed"
```

```
az functionapp deployment source config-zip --resource-group rg-sre-lab --name "func-sre-pipeline-$(tools/tf.sh permanent output -raw name_suffix)" --src build/packages/pipeline-*.zip --build-remote true --only-show-errors --output none && echo "pipeline deployed"
```

```
az functionapp deployment source config-zip --resource-group rg-sre-lab --name "func-sre-starter-$(tools/tf.sh permanent output -raw name_suffix)" --src build/packages/starter-*.zip --build-remote true --only-show-errors --output none && echo "starter deployed"
```

```
az functionapp deployment source config-zip --resource-group rg-sre-lab --name "func-sre-notifier-$(tools/tf.sh permanent output -raw name_suffix)" --src build/packages/notifier-*.zip --build-remote true --only-show-errors --output none && echo "notifier deployed"
```

The lab stop job runs on the hour and ends within 25 minutes, and a deployment restarts its app, which would end a run in the middle. So deploy it between 5 and 50 minutes past the hour:

```
date -u +%M
```

It prints the minutes past the hour. Run the next block only if they are from 05 to 50; otherwise wait and run this one again.

```
az functionapp deployment source config-zip --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --src build/packages/labstop-*.zip --build-remote true --only-show-errors --output none && echo "labstop deployed"
```

Each takes a few minutes and must end with its `<app> deployed` line. If one ends with an error instead, send back the error's last line and stop: the apps deployed before it keep working, and deploying an app again is safe.

## 4. Check the apps, read-only

The functions each app found in its package. Give an app a minute after its deployment.

```
for app in intake pipeline starter notifier labstop; do az functionapp function list --resource-group rg-sre-lab --name "func-sre-$app-$(tools/tf.sh permanent output -raw name_suffix)" --query "[].name" --output tsv --only-show-errors | sed -E 's|.*/||' | sort | tr '\n' ' '; echo; done
```

It must print these five lines:

```
alerts
consume_alert recovery_sweep
start_session
notify
lab_stop
```

The lab stop job has the settings it reads. This prints the names of its own settings, never a value:

```
az functionapp config appsettings list --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --query "sort([?starts_with(name, 'LAB_') || starts_with(name, 'COSMOS_') || name == 'AZURE_SUBSCRIPTION_ID'].name)" --output tsv --only-show-errors | tr '\n' ' '; echo
```

It must print this line; send it back:

```
AZURE_SUBSCRIPTION_ID COSMOS_CONTAINER COSMOS_DATABASE COSMOS_ENDPOINT LAB_LEASE_CONTAINER LAB_RUNS_CONTAINER LAB_SETTINGS LAB_STOP_SCHEDULE
```

A name that is missing means the permanent layer was not applied with the stop job's change: apply it, as the u3 runbook's rollout step 6 says, and run this block again.

The two webhooks answer, and refuse a caller that is not Azure Monitor:

```
tools/tf.sh permanent output -json alert_webhook_urls | uv run python -c 'import json, sys, urllib.error, urllib.request
for name, url in sorted(json.load(sys.stdin).items()):
    try:
        status = urllib.request.urlopen(urllib.request.Request(url, data=b"{}", method="POST"), timeout=60).status
    except urllib.error.HTTPError as refused:
        status = refused.code
    except OSError as failed:
        status = type(failed).__name__
    print(name, status)'
```

It must print `intake 401` and `notifier 401`. The first call to an app that was idle can take some seconds. The request carries no token and an empty body, so nothing is recorded.

The queues exist and hold no dead letter, read with your own sign-in:

```
SERVICE_BUS_NAMESPACE="$(tools/tf.sh permanent output -raw service_bus_host_name)" COSMOS_ENDPOINT="$(tools/tf.sh permanent output -raw ledger_endpoint)" uv run python -m tools.lab.replay_dead_letters
```

It must print `0 dead letter(s) listed; nothing was changed. Run again with --apply to replay.` A line that ends with an error's class, such as `ServiceBusAuthorizationError`, means your account's data roles have not spread yet: wait five minutes and run it again.

## Replaying dead letters later

The same command lists what waits in the two dead-letter sub-queues. Once the cause is fixed, add `--apply`:

```
SERVICE_BUS_NAMESPACE="$(tools/tf.sh permanent output -raw service_bus_host_name)" COSMOS_ENDPOINT="$(tools/tf.sh permanent output -raw ledger_endpoint)" uv run python -m tools.lab.replay_dead_letters --apply
```

Its last line counts what was replayed and what was left. The header of `tools/lab/replay_dead_letters.py` says what each line means.

## Not proven yet

No deployment has run against the real apps when this page was written. The first one must show three things, and this page is corrected in the same pull request if one fails:

- the remote build accepts a `requirements.txt` with hashes;
- the deployment works with basic-authentication publishing off, as your Entra sign-in;
- `az functionapp function list` lists the functions of a Flex Consumption app.

The lab stop job's first deployment (u3) must show two more, corrected the same way:

- the remote build installs the `labstop` package's Resource Manager clients from its `requirements.txt`;
- `az functionapp config appsettings list` returns a Flex Consumption app's settings, whose names the check above prints.
