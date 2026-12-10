# u2 runbook: the coding agent's guardrails

This runbook holds the steps that u2 (the coding agent's guardrails) needs outside Git. You run them from your own terminal, in the rollout order of u2's CI/CD design (`cicd-pipeline.md`, section 6).

This first part comes with the read-only role's pull request (`feat/REQ-013-agent-read-only-role`, REQ-013). It covers:
- rollout steps 2, 3 and 4;
- one timed run of the guard's Azure identity check.

Later u2 pull requests add rollout steps 5 to 12.

Every step here is marked **(you)**, and you run it yourself, in a terminal outside Claude Code. The steps create an Entra user, sign it in, change cloud resources or read your own sign-in. The coding agent's guard blocks it from running any of them.

Run each block on its own, and read its result before you run the next one. No block holds a comment, so you can paste each one whole into zsh or bash. After each block, this runbook names the one line to send back, if there is one. Never paste a block's whole output into a chat, an issue or a file: an error from Azure can carry a tenant, a subscription or an object ID.

This file holds no IDs. The blocks read the tenant, the user's object ID and the sign-in domain into shell variables when they run, and never print them.

## The order

1. Rollout step 2: create the coding agent's Entra user (steps 1 to 4 below). This needs nothing from the pull request, so you can do it before the pull request merges, reading this runbook on the pull request.
2. Rollout step 3: approve the pull request's plan run and read its check (steps 5 and 6), merge, then plan and apply the role from the merged `main` (steps 7 and 8).
3. Rollout step 4: make the agent's Azure CLI folder, sign it in, write the identity file, and check what the role allows and what Azure refuses (steps 9 to 11).
4. Time the guard's Azure identity check: run it now, then again at least 90 minutes later (steps 12 and 13).
5. Sign your own login out (step 14).

## Before you start

You need these on your own machine:
- The Azure CLI, signed in with `az login` as the subscription's owner, in your own folder (`~/.azure`, with `AZURE_CONFIG_DIR` unset). To create a user, your Entra role must allow it, for example User Administrator.
- The GitHub CLI, signed in as the repository's owner.
- Terraform and `uv`, as for [azure-lab.md](azure-lab.md).

Run every command from the root of a checkout of this repository. From step 7 on, that checkout must be at the merged `main`.

The variables the blocks set live only in the terminal you set them in. If you open a new terminal partway through, run [Set the variables again](#set-the-variables-again) first.

## Rollout step 2: the coding agent's Entra user

### 1. Check that you are signed in as yourself (you)

```
echo "folder: ${AZURE_CONFIG_DIR:-default}, signed in as: $(az account show --query user.type --output tsv)"
```

It must print `folder: default, signed in as: user`. If it says you are not signed in, run `az login` and try again.

### 2. Create the user, with its first password in your Keychain (you)

Set the user's sign-in name, which uses your tenant's default domain:

```
AGENT_UPN="sre-lab-coding-agent@$(az rest --method get --url https://graph.microsoft.com/v1.0/domains --query "value[?isDefault].id | [0]" --output tsv)"
```

```
case "$AGENT_UPN" in sre-lab-coding-agent@?*.?*) echo "sign-in name set" ;; *) echo "no default domain read" ;; esac
```

It must print `sign-in name set`.

Generate the first password. It goes into your Keychain and to Entra, and is never shown:

```
AGENT_PASSWORD="$(openssl rand -base64 30)Aa1-"
```

```
security add-generic-password -U -a sre-lab-coding-agent-first -s sre-lab-coding-agent-entra -w "$AGENT_PASSWORD" && echo "first password stored"
```

It must print `first password stored`.

```
az ad user create --display-name "SRE lab coding agent" --user-principal-name "$AGENT_UPN" --password "$AGENT_PASSWORD" --force-change-password-next-sign-in true --output none && echo "user created"
```

It must print `user created`. Entra creates it as a member user, in no group and holding no role.

```
unset AGENT_PASSWORD
```

### 3. Read its object ID, store it for Terraform, and read back what it holds (you)

The object ID goes into a shell variable, and is never printed:

```
AGENT_OBJECT_ID="$(az ad user list --filter "startswith(userPrincipalName,'sre-lab-coding-agent@')" --query "[].id" --output tsv)"
```

```
case "$AGENT_OBJECT_ID" in ????????-????-????-????-????????????) echo "object ID read" ;; *) echo "object ID not read" ;; esac
```

It must print `object ID read`. If it prints `object ID not read`, then either no user or more than one user has a sign-in name that starts `sre-lab-coding-agent@`. Stop there.

Store it in the App Configuration store, beside the private values that `infra/azure/bootstrap.sh` asked you for. `tools/tf.sh` reads it from there for every plan and apply of the permanent layer, so you set it only this once:

```
az appconfig kv set --name "$(az appconfig list --resource-group rg-sre-lab-state --query "[0].name" --output tsv)" --auth-mode login --key coding-agent-object-id --value "$AGENT_OBJECT_ID" --yes --only-show-errors --output none && echo "object ID stored"
```

It must print `object ID stored`.

```
echo "type=$(az rest --method get --url "https://graph.microsoft.com/v1.0/users/$AGENT_OBJECT_ID?\$select=userType" --query userType --output tsv) memberOf=$(az rest --method get --url "https://graph.microsoft.com/v1.0/users/$AGENT_OBJECT_ID/memberOf" --query "length(value)" --output tsv) roles=$(az rest --method get --url "https://graph.microsoft.com/v1.0/roleManagement/directory/roleAssignments?\$filter=principalId%20eq%20'$AGENT_OBJECT_ID'" --query "length(value)" --output tsv)"
```

It must print `type=Member memberOf=0 roles=0`; send that line back. `memberOf` counts the groups, directory roles and administrative units the user belongs to. `roles` counts its directory role assignments.

### 4. Its first sign-in, new password and second factor (you)

This is the user's own sign-in, so it happens in a browser. Use a private window, so that your own sign-in stays out of it.

Copy the sign-in name:

```
printf '%s' "$AGENT_UPN" | pbcopy && echo "sign-in name copied"
```

Open the security info page, then paste the name there. If `open` uses a normal window, copy the address into a private one:

```
open https://aka.ms/mysecurityinfo
```

Copy the first password and paste it when the page asks for it:

```
security find-generic-password -a sre-lab-coding-agent-first -s sre-lab-coding-agent-entra -w | pbcopy && echo "first password copied"
```

Entra asks for a new password straight away. Paste the first password again as the current one. Then make the new password. It replaces the first one in use, and the Keychain keeps it under an entry of its own:

```
security add-generic-password -U -a sre-lab-coding-agent -s sre-lab-coding-agent-entra -w "$(openssl rand -base64 30)Aa1-" && security find-generic-password -a sre-lab-coding-agent -s sre-lab-coding-agent-entra -w | pbcopy && echo "new password stored and copied"
```

Paste it as the new password and confirm it. Then register a second sign-in method for the user, either when the page asks or with **Add sign-in method** on the security info page. The usual method is an authenticator app on your phone. You need it again in step 9.

Once the new password works, remove the first one:

```
security delete-generic-password -a sre-lab-coding-agent-first -s sre-lab-coding-agent-entra > /dev/null && echo "first password removed"
```

Then clear the clipboard:

```
pbcopy < /dev/null && echo "clipboard cleared"
```

## Rollout step 3: the role, through its pull request

### 5. Approve the pull request's plan run (you)

CI plans the pull request's Terraform in the `terraform-plan` environment, which waits for your approval. Find the run:

```
RUN_ID="$(gh run list --workflow terraform.yml --branch feat/REQ-013-agent-read-only-role --limit 1 --json databaseId --jq '.[0].databaseId')"
```

```
gh api "repos/{owner}/{repo}/actions/runs/$RUN_ID/pending_deployments" --jq '.[].environment.name'
```

It must print `terraform-plan`. If it prints nothing, the run is not waiting: either it has not reached the plan job yet, or it was already approved.

```
gh api --method POST "repos/{owner}/{repo}/actions/runs/$RUN_ID/pending_deployments" -F "environment_ids[]=$(gh api "repos/{owner}/{repo}/actions/runs/$RUN_ID/pending_deployments" --jq '.[] | select(.environment.name == "terraform-plan") | .environment.id')" -f state=approved -f comment="Plan the coding agent's read-only role (REQ-013)" --silent && echo "plan run approved"
```

It must print `plan run approved`.

### 6. Read the plan check's result (you)

```
gh run watch "$RUN_ID" --exit-status > /dev/null && echo "plan run passed" || echo "plan run failed"
```

It must print `plan run passed`.

```
gh run view "$RUN_ID" --log | grep -oE 'permanent: role-scope: .*'
```

It must print these two lines; send both back:

```
permanent: role-scope: pass
permanent: role-scope: the coding agent's read-only assignment at the subscription passed through its exception (REQ-013.2)
```

The second line says that `tools/ci/check_plan.py` accepted the assignment at the subscription through its one exception, and through nothing else. CI plans with placeholders for your private values, so its change counts include changes to those fields. Your own plan in step 7 shows the real changes.

Merge the pull request only when every check is green.

### 7. Plan from the merged `main` (you)

```
test -f infra/azure/permanent/coding_agent_role.tf && echo "role file present"
```

It must print `role file present`. If it does not, your checkout is not at the merged `main`.

`tools/tf.sh` reads the agent's object ID from App Configuration, where step 3 stored it, with your other private values.

```
tools/tf.sh permanent plan -out=permanent.tfplan
```

Read the plan:
- It must create `azurerm_role_definition.coding_agent_read_only` and `azurerm_role_assignment.coding_agent_read_only`.
- If the permanent layer matched `main` before this pull request, the plan ends with `Plan: 2 to add, 0 to change, 0 to destroy.`
- A resource to destroy is a reason to stop.
- If Terraform asks for `var.coding_agent_object_id`, the store holds no `coding-agent-object-id` key: press Ctrl-C, run step 3's first three blocks, and plan again.

Send back the line that starts with `Plan:`.

### 8. Apply (you)

```
tools/tf.sh permanent apply permanent.tfplan
```

It must end with `Apply complete! Resources: 2 added, 0 changed, 0 destroyed.`, or with the counts of your plan. Send that line back.

The plan file holds your private values, so remove it:

```
rm infra/azure/permanent/permanent.tfplan
```

From now on, `tools/tf.sh` passes the agent's object ID to every plan and apply of the permanent layer, including a rebuild with [azure-lab.md](azure-lab.md).

## Rollout step 4: the agent's Azure CLI folder, its sign-in and the identity file

### 9. Make the folder and sign the agent in (you)

```
AGENT_AZ="$HOME/.config/sre-lab-agent/azure"
```

```
mkdir -p "$AGENT_AZ" && chmod 700 "$HOME/.config/sre-lab-agent" "$AGENT_AZ" && stat -f '%Lp' "$HOME/.config/sre-lab-agent" "$AGENT_AZ"
```

It must print `700` twice.

```
AGENT_TENANT="$(az account show --query tenantId --output tsv)"
```

Copy the agent's password for the sign-in page:

```
security find-generic-password -a sre-lab-coding-agent -s sre-lab-coding-agent-entra -w | pbcopy && echo "agent password copied"
```

Sign in by device code. `AZURE_CONFIG_DIR` is set for this one command only, so the sign-in lands in the agent's folder and nowhere else:

```
AZURE_CONFIG_DIR="$AGENT_AZ" az login --use-device-code --tenant "$AGENT_TENANT" --output none
```

The command prints a code and the address of the device sign-in page. Open that page in a private browser window and enter the code. Sign in as the agent's user, with:
- its name, which you can copy again as in step 4;
- the password you just copied;
- its second factor.

If the command lists subscriptions and asks you to choose one, press Enter: the agent sees only the lab's subscription. The command then ends without printing anything more.

```
pbcopy < /dev/null && echo "clipboard cleared"
```

```
[ "$(AZURE_CONFIG_DIR="$AGENT_AZ" az ad signed-in-user show --query id --output tsv)" = "$AGENT_OBJECT_ID" ] && echo "the folder holds the agent's sign-in" || echo "the folder holds another sign-in"
```

It must print `the folder holds the agent's sign-in`.

### 10. Write the identity file (you)

The guard reads `~/.config/sre-lab-guard/identity.toml` (`tools/claude-hooks/sre_guard/identity_file.py`). The file holds no secret. It must be yours, and its mode must be 0600. It holds exactly four keys:
- `azureConfigDir`: the agent's Azure CLI folder;
- `azureObjectId`: the agent's object ID;
- `azureTenantId`: your tenant;
- `githubLogin`: the agent's GitHub machine user.

The machine user does not exist until rollout step 9. The guard accepts the file only with all four keys and a value shaped like a GitHub login, so until then the file holds the placeholder `pending-rollout-step-9`, which is no account of yours. Rollout step 9 writes the machine user's login in its place. Until then no GitHub identity check can pass, and none runs: the guard is not wired before rollout step 10.

```
mkdir -p "$HOME/.config/sre-lab-guard" && chmod 700 "$HOME/.config/sre-lab-guard" && echo "folder ready"
```

```
( umask 077 && printf 'azureConfigDir = "%s"\nazureObjectId = "%s"\nazureTenantId = "%s"\ngithubLogin = "%s"\n' "$AGENT_AZ" "$AGENT_OBJECT_ID" "$AGENT_TENANT" "pending-rollout-step-9" > "$HOME/.config/sre-lab-guard/identity.toml" ) && chmod 600 "$HOME/.config/sre-lab-guard/identity.toml" && stat -f '%Lp' "$HOME/.config/sre-lab-guard/identity.toml"
```

It must print `600`. Check the file with the guard's own reader:

```
uv run --no-project --python 3.12 python -I -c 'import sys; sys.path.insert(0, "tools/claude-hooks"); from pathlib import Path; from sre_guard.identity_file import read_identity_file; read_identity_file(Path.home() / ".config/sre-lab-guard/identity.toml"); print("identity file accepted")'
```

It must print `identity file accepted`. If it does not, its last line names what is wrong, never a value from the file; send that line back.

### 11. What the role allows and what Azure refuses (AC1.4.3) (you)

Every command here runs as the agent, with `AZURE_CONFIG_DIR` set for that command only. A new role assignment can take a few minutes to reach every part of Azure. If the first block prints `groups=0` or an error right after the apply, wait five minutes and run it again.

Listing and describing lab resources works:

```
echo "groups=$(AZURE_CONFIG_DIR="$AGENT_AZ" az group list --query "length([?starts_with(name, 'rg-sre-lab')])" --output tsv) resources=$(AZURE_CONFIG_DIR="$AGENT_AZ" az resource list --resource-group rg-sre-lab --query "length(@)" --output tsv) state=$(AZURE_CONFIG_DIR="$AGENT_AZ" az group show --name rg-sre-lab --query properties.provisioningState --output tsv)"
```

It must print `groups=` with 2 or more, `resources=` with more than 0, and `state=Succeeded`; send that line back.

Azure refuses a Key Vault secret read:
- The blocks read the workload vault's name as the agent.
- The secret is the Rancher sign-in secret of [azure-lab.md](azure-lab.md), step 7.
- Nothing below prints the secret or the error text. Even if the read were allowed, its output would go to `/dev/null`.

```
KV_NAME="$(AZURE_CONFIG_DIR="$AGENT_AZ" az keyvault list --resource-group rg-sre-lab --query "[?starts_with(name, 'kv-sre-lab-')].name | [0]" --output tsv)"
```

```
KV_ERROR="$(AZURE_CONFIG_DIR="$AGENT_AZ" az keyvault secret show --vault-name "$KV_NAME" --name rancher-entra-client-secret --query id --output tsv 2>&1 > /dev/null)"
```

```
case "$KV_ERROR" in *ForbiddenByRbac*) echo "secret read: refused by Azure RBAC" ;; *ForbiddenByFirewall*) echo "secret read: refused by the vault's network rules, not by the role; stop here" ;; *Forbidden*) echo "secret read: refused by Azure (Forbidden)" ;; "") echo "secret read: NOT refused; stop here" ;; *) echo "secret read: failed for another reason; stop here" ;; esac
```

It must print `secret read: refused by Azure RBAC`; send that line back.

Azure refuses a blob read with `--auth-mode login`. The blob is the permanent layer's Terraform state, which the agent must never read, and the download goes to `/dev/null`:

```
STATE_ACCOUNT="$(AZURE_CONFIG_DIR="$AGENT_AZ" az storage account list --resource-group rg-sre-lab-state --query "[?tags.purpose=='terraform-state'].name | [0]" --output tsv)"
```

```
BLOB_ERROR="$(AZURE_CONFIG_DIR="$AGENT_AZ" az storage blob download --auth-mode login --account-name "$STATE_ACCOUNT" --container-name tfstate --name permanent.tfstate --file /dev/null --no-progress --output none 2>&1 > /dev/null)"
```

```
case "$BLOB_ERROR" in *AuthorizationPermissionMismatch*|*"do not have the required permissions"*) echo "blob read: refused by Azure RBAC" ;; *AuthorizationFailure*) echo "blob read: refused by the account's network rules, not by the role; stop here" ;; "") echo "blob read: NOT refused; stop here" ;; *) echo "blob read: failed for another reason; stop here" ;; esac
```

It must print `blob read: refused by Azure RBAC`; send that line back.

```
unset KV_ERROR BLOB_ERROR KV_NAME STATE_ACCOUNT
```

## The guard's Azure identity check, timed (SD-7, SD-15)

### 12. Run the check now, with the token cached (you)

This block runs the guard's own Azure identity check, `check_azure` in `tools/claude-hooks/sre_guard/identity.py`, the way the guard will run it:
- with the Azure CLI at the policy's absolute path (`[identityCommands]` in `guard-policy.toml`);
- with the identity file;
- with `AZURE_CONFIG_DIR` set to the agent's folder.

The check confirms the folder, reads one token from the CLI, and compares the token's claims with the identity file, in memory. The block runs it twice in a row. For each run it prints only:
- the verdict, with its reason code;
- whether the token carried the delegated-scope claim (`scp`), which only a user's token has;
- the time taken.

It never prints the token, an ID or any error text.

```
AZURE_CONFIG_DIR="$AGENT_AZ" uv run --no-project --python 3.12 python -I -c '
import os, sys, time
from pathlib import Path
sys.path.insert(0, "tools/claude-hooks")
from sre_guard.identity import NOT_A_USER, OBJECT_ID, TENANT, check_azure, run_command
from sre_guard.identity_file import IdentityFileError, read_identity_file
from sre_guard.model import Provider, VerdictStatus
from sre_guard.policy import load_policy
policy = load_policy(Path("tools/claude-hooks/guard-policy.toml"))
try:
    identity = read_identity_file(Path(policy.local_identity_file).expanduser())
except IdentityFileError as error:
    sys.exit(f"identity file: {error}")
cli = policy.identity_commands[Provider.AZURE]
for run in ("first", "second"):
    start = time.perf_counter()
    result = check_azure(identity, dict(os.environ), cli, run_command)
    seconds = time.perf_counter() - start
    verdict = result.status.value if result.status else "transient"
    reason = result.reason or "no reason code"
    if result.status is VerdictStatus.CONFIRMED or result.reason in (OBJECT_ID, TENANT):
        claim = "present"
    elif result.reason == NOT_A_USER:
        claim = "absent"
    else:
        claim = "not read"
    print(f"{run}: verdict {verdict} ({reason}), delegated-scope claim {claim}, {seconds:.2f} s")
'
```

It must print two lines like `first: verdict confirmed (no reason code), delegated-scope claim present, 0.62 s`; send both back. The device-code sign-in in step 9 left a fresh token in the agent's folder, so both runs find it cached.

The check gives up after 3 seconds and reports `transient (timeout)`; that limit is part of what you are measuring. `delegated-scope claim not read` means the check stopped before it read a token, and the reason code says why:
- `config-dir`: the folder is not the identity file's;
- `signed-out`: the folder holds no sign-in, or an expired one;
- `cli-error` or `cli-missing`: the CLI failed or is not at the policy's path.

### 13. Run it again after a refresh (you)

By default, Entra gives an access token a lifetime of 60 to 90 minutes. At least 90 minutes after step 12, in a terminal at the root of the checkout, set the folder again:

```
AGENT_AZ="$HOME/.config/sre-lab-agent/azure"
```

Then run step 12's block once more. This time the first run finds the token expired, so the CLI refreshes it with one network round trip; the second run finds the new token cached. Send back both lines.

If the two times are about the same, the old token was still valid. Tokens can live longer, up to 28 hours where continuous access evaluation applies. In that case, run the block again after that time.

## End your admin work

### 14. Sign your own login out (you)

Sign your owner login out of `~/.azure` when you finish admin work, so that a script cannot borrow it (SD-1, SD-13). Do this after step 12; step 13 needs only the agent's folder.

```
az logout
```

```
echo "accounts left: $(az account list --query "length(@)" --output tsv)"
```

It must print `accounts left: 0`. If it prints more, you were signed in with more than one account. Clear the rest:

```
az account clear
```

```
unset AGENT_OBJECT_ID AGENT_UPN AGENT_TENANT AGENT_AZ RUN_ID
```

## Set the variables again

Run these only if you opened a new terminal partway through. Steps 4 to 11 need them, and the first three blocks need your own sign-in:

```
AGENT_OBJECT_ID="$(az ad user list --filter "startswith(userPrincipalName,'sre-lab-coding-agent@')" --query "[].id" --output tsv)"
```

```
AGENT_UPN="$(az ad user list --filter "startswith(userPrincipalName,'sre-lab-coding-agent@')" --query "[].userPrincipalName" --output tsv)"
```

```
AGENT_TENANT="$(az account show --query tenantId --output tsv)"
```

```
AGENT_AZ="$HOME/.config/sre-lab-agent/azure"
```

```
case "$AGENT_OBJECT_ID" in ????????-????-????-????-????????????) echo "object ID read" ;; *) echo "object ID not read" ;; esac
```

It must print `object ID read`.
