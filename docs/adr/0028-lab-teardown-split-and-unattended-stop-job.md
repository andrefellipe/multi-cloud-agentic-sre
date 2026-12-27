# ADR-0028: Teardown is split in two, and an unattended job with stop-only rights stops the idle lab

- Status: Proposed
- Date: 2026-12-27
- Requirements: REQ-025, REQ-026, REQ-130, REQ-131, REQ-152

## Context

u1 built the lab on Azure in two Terraform layers, each with its own state:

- **The lab layer,** `infra/azure/lab`: the AKS cluster `aks-sre-lab`, the Rancher host `vm-sre-rancher`, Grafana, the read server on Container Apps, and the network. It bills by the hour, and teardown destroys it.
- **The permanent layer,** `infra/azure/permanent`: both Foundry resources, the API Management gateway, the Key Vaults, the incident ledger, the alert pipeline and the budget. It has no hourly charge and survives a teardown.

A bootstrap layer outside Terraform, in `rg-sre-lab-state`, holds the state storage and the App Configuration store. Today you rebuild the lab and tear it down by hand, with steps 8 to 14 of `docs/runbooks/azure-lab.md`. Four points shape how u3 automates that:

- **REQ-026** asks teardown to purge Foundry, "not only deleted, because Azure soft-deletes them". It was written when Foundry was torn down with the lab. Foundry now sits in the permanent layer.
- **REQ-131** asks that an idle lab be stopped or torn down, after an idle period or nightly. Today only the Rancher host is deallocated, at 03:00 UTC, by an Azure shutdown schedule in `infra/azure/lab/rancher.tf`. Nothing stops the cluster.
- **REQ-130's budget** lives in the permanent layer (`infra/azure/permanent/budget.tf`). Destroying that layer to pause the project would delete it.
- **Stopping the lab with nobody present** needs an identity that changes resources unattended, the project's first. CI's `role-scope` rule refuses every role assignment wider than one resource (REQ-102.1). Its one exception is the coding agent's read-only role (ADR-0025, point 2).

u3's design settles these. Its records are under `aidlc/spaces/default/intents/261110-agentic-sre-inception/`, and the paths below are relative to that folder:

- the functional design, in `construction/u3-lab-operations/functional-design/`: `functional-spec.md` (W4 to W6, W10), `rules.md` (BR2 to BR6) and `functional-design-questions.md`;
- the NFR requirements, in `construction/u3-lab-operations/nfr-requirements/`: `tech-stack-decisions.md`, the requirement files with the sub-IDs cited below, and `nfr-requirements-questions.md`;
- the NFR design, in `construction/u3-lab-operations/nfr-design/`: `security-design.md` (LSD), `reliability-design.md` (LRD), `observability-design.md` (LOD) and `scalability-design.md` (LSC);
- the infrastructure design, in `construction/u3-lab-operations/infrastructure-design/`: `infrastructure-specification.md`, `monitoring-design.md` and `cicd-pipeline.md`.

Q1 to Q7 below are the functional design's questions; NFR Q1 to NFR Q4 are the NFR requirements' questions. The design asks Code Generation for this record (`functional-spec.md`, open questions; `rules.md` BR4.6; `tech-stack-decisions.md`, "For Code Generation").

## Decision

1. **Teardown is split in two** (Q1, REQ-026).
   - **Teardown keeps the permanent layer,** both Foundry resources included (BR4.6). It destroys only what the lab root holds. It refuses a plan that would delete anything in `rg-sre-lab` or `rg-sre-lab-state`, or tagged `layer=permanent` (BR4.1). Your yes applies exactly the saved plan you saw (LSD-8, REQ-026.2). It works from any state of the lab, and clears the lease when it is done (BR4.3, BR4.7).
   - **It then scans the subscription** by tag, by group, by type and for soft-deleted resources. It ends with "Nothing left that bills by the hour." only when no leftover bills by the hour and no Foundry resource is soft-deleted. Otherwise it fails and lists each leftover (BR4.4, BR4.5).
   - **This departs from REQ-026's purge clause.** Foundry bills per token only, so a torn-down lab with no sessions adds no model charge. Teardown never deletes Foundry, so it never leaves it soft-deleted, and its scan checks that none is (BR4.6). REQ-026's check, "no soft-deleted Foundry resource", still holds. The purge moves to the full teardown.
   - **The full teardown pauses the project** (BR5.1 to BR5.8, W6). It lists what will be lost, the incident history among it, and goes on only when you type `sre-lab`. It runs teardown first, and stops if the lab layer could not be removed. It then lifts the ledger's delete lock, `cosmos-sre-lab-cannot-delete`, as a change of its own, so no delete of the database or its containers meets the lock part-way. Then it destroys the permanent layer. Each of these three steps has its own saved plan and its own yes (LSD-8).
   - **After the destroy, it purges both Foundry resources and the API Management gateway** from soft-delete. It lists what Azure keeps that nothing can purge, with end dates: the two Key Vaults, which purge protection holds for 7 days, the Log Analytics workspace, and the app registrations (BR5.4). It deletes the two stored settings that name what it destroyed (BR5.7). It leaves the bootstrap layer and the DNS delegation (BR5.6), and prints the one ordered way back (BR5.8, W10).
   - Both commands can run again after a failure and carry on from what is left (REQ-026.3).
2. **The budget moves to a root of its own** (BR6.1, LSC-5).
   - A third root, `infra/azure/budget/`, with its own state, takes over the US$200 budget unchanged. Only you plan or apply it, with `tools/tf.sh budget`. No command of the lab tool plans it, so no teardown can delete it, the full teardown included.
   - The permanent root forgets the budget through a `removed` block with `destroy = false`. The new root takes it over through an `import` block. You apply the permanent root first, then the budget root. In between, the budget is in Azure and in no state, so nothing can delete it (`infrastructure-specification.md`, "The budget's place").
   - The full teardown still refuses a permanent destroy plan that names the budget, as a backstop (BR5.3, LSD-8).
3. **An unattended job stops the idle lab** (Q2, Q3, NFR Q1, NFR Q2, NFR Q4, REQ-131).
   - **Where it runs.** A fifth function app from u1's module, `labstop` (`func-sre-labstop-<suffix>`): Flex Consumption, Python 3.12, one timer function at the top of every hour in UTC, at most one instance, and no HTTP trigger (`tech-stack-decisions.md`, `infrastructure-specification.md`, LSC-2). It must run while the lab is absent, so it sits in the permanent layer.
   - **The hourly check.** Each run stops a running lab whose lease has run out, unless a command is at work on it or an agent session is open (BR3.1, W4). It decides within 2 minutes and ends within 25 (REQ-131.3). The stop starts within 70 minutes of the lease's end (REQ-131.4).
   - **The lease.** Rebuild, start and keep set a keep-until time: 2 hours by default (NFR Q1), and from 15 minutes to 24 hours with keep (REQ-131.6, BR2.1 to BR2.3). The lease and the in-progress mark of a command at work are one document, in a new container, `lab-lease`, in the ledger's serverless Cosmos DB account (LSD-4, LSC-4).
   - **The open-session check.** An incident that is investigating, whose session started less than u1's stale-session limit ago (15 minutes by default), holds the lab up. The job reads only the count, never incident text or an ID. If it cannot read the ledger, it stops nothing and records a failed run (BR3.2).
   - **The nightly stop, at 03:00 UTC** (NFR Q2). The first run at or after that time stops a running lab, whatever its lease. If a command is at work or a session is open, the stop stays owed from run to run, a failed run included. It ends when the stop happens, when the lab is found stopped or absent, or when one of your commands sets the lease (BR3.3, LRD-1, LSC-2).
   - **Stop only.** The job stops the AKS cluster and deallocates the Rancher host, each only if it runs. It confirms both by reading their power states every 30 seconds (BR3.4, LRD-2). It never starts, deletes, creates or reconfigures anything (BR3.5). Your `start` command brings a stopped lab back (BR2.4).
   - **One record and one event per run.** Each run writes one record to a second new container, `lab-stop-runs`, which keeps records for 90 days (BR3.7, LOD-2, REQ-131.17). It sends one `lab-stop-run` event to `appi-sre-lab` (LOD-3, REQ-131.14).
   - **Notices.** Four log search alert rules notify `ag-ops` (LOD-4): a failed run, within 30 minutes (AR-1, REQ-131.15); no run for 2 hours (AR-2, REQ-131.16); and the workspace's daily cap holding notices back (AR-3). The fourth is **the reminder after 48 hours stopped** (AR-4, NFR Q4, REQ-130.5). It names the stopped lab's daily cost and the teardown command, and repeats once a day. The job itself holds no right to send anything (BR3.8).
4. **The job's rights are narrow, and most of them go with the lab** (Q2, BR3.6, LSD-2, REQ-152.3).
   - **Four custom definitions,** in the permanent root, each naming its actions one by one (`infrastructure-specification.md`, "Control-plane roles"):
     - `sre-lab-stop-group-list`: list the subscription's resource groups;
     - `sre-lab-stop-reader`: read a group, list its resources, read the cluster, and read the host and its instance view;
     - `sre-lab-stop-cluster`: read the cluster and stop it;
     - `sre-lab-stop-host`: read the host and deallocate it.

     The only actions that do more than read are the cluster's stop and the host's deallocation. None starts, restarts, writes, deletes, lists keys, assigns roles or sends messages.
   - **The group list at the subscription,** assigned in the permanent root, so that an absent lab reads as absent and not as a refused read.
   - **Five lab-scope assignments, made by the lab root, so they go with the lab:**
     - the reader on the lab's group `rg-sre-lab-env`, on the AKS node group `rg-sre-lab-aks-nodes`, and on the Container Apps environment's group, which gets a fixed name, `rg-sre-lab-cae`;
     - the cluster role on `aks-sre-lab`;
     - the host role on `vm-sre-rancher`.
   - **Data roles, each defined and assigned at one container** (`infrastructure-specification.md`, "Data roles"): `lab-lease-reader` on `lab-lease`; `lab-run-writer` on `lab-stop-runs`, which creates and reads records but cannot replace or delete one; and u1's `ledger-reader` on `incidents`, for the count. No data role sits at the account or database scope.
   - **You alone write the lease** (BR2.2, REQ-131.8, LSD-4). `lab-lease-writer` and `lab-run-reader` are assigned to your object ID, which `tools/tf.sh` reads from the App Configuration store. The coding agent holds no data role (REQ-152.4).
   - **No key or secret.** The job signs in as its own user-assigned managed identity, and every store it uses takes Entra ID tokens only (LSD-1, REQ-152.2).

   In all, the job's identity holds twelve assignments: the six control-plane ones above, its three data roles, Monitoring Metrics Publisher on `appi-sre-lab`, and the module's two roles on its own host storage.
5. **CI holds the job to those rights** (LSD-3, REQ-152.3, `cicd-pipeline.md`).
   - **`role-scope` gets a second named exception, for the stop job alone.** It accepts four rows and nothing else. Each row names the assignment, the references its principal, definition and scope must use, and the principal type `ServicePrincipal`.
     - In the permanent plan: the group list, at the subscription from `data.azurerm_subscription.current`.
     - In the lab plan: the three readers, through `azurerm_resource_group.lab.id`, through `azurerm_kubernetes_cluster.lab.node_resource_group_id`, and through a Container Apps group ID built from the plan's own subscription and the settings file's group name, judged by its value.

     A literal ID, a variable, and any other local or module output stay refused. The cluster and host assignments are on single resources and pass the rule as it stands.
   - **Its judgement of unknown scopes is tightened.** Today an unknown scope passes on the type of the resource it refers to, whatever the attribute, so `node_resource_group_id` would pass as if it were the cluster. From this change, an unknown scope passes only through a resource's `id`. The tightened rule is run over the current plans of both roots before it merges. Any existing assignment it would refuse is listed in that PR, and either rewritten or named there.
   - **A new rule, `lab-stop-roles`,** reads the permanent and lab plans together. It fails when:
     - one of the job's four definitions grants more than its list, or uses a wildcard, `not_actions` or a data action;
     - a u3 data definition grants more than its list, or reaches beyond its container;
     - the job's identity holds an assignment beyond its twelve;
     - a data-role assignment sits at the account or database scope;
     - a principal other than `var.operator_object_id` can write `lab-lease`;
     - one of the four `lab_stop_*` outputs the lab root reads refers to anything but its expression;
     - a lab plan with the job's assignments comes without the permanent plan beside it.

     It attributes every role assignment in both plans to its principal, and fails on one it cannot attribute. A role assignment made through `azapi_resource` fails it at once.
   - **The daily drift run gains a second part** (`tools/ci/check_read_only_role.py`, at 05:23 UTC). It reads the job's live control-plane roles and the live data-role assignments on the ledger account. The job must hold exactly its three data roles. Exactly one principal, neither the job nor the coding agent, may write `lab-lease`, through `lab-lease-writer`. No u3 data role may sit at the account or database scope. This catches a role granted by hand, which no plan shows. The role-check role gains two Cosmos DB read actions, through `infra/azure/bootstrap.sh`. With the job absent, after a full teardown, the part passes and says so.
   - These are protected paths, so the changes take the guardrail-change path (REQ-007).
6. **The guard lets the coding agent run status, and nothing else** (LSD-5, REQ-011.4, REQ-152.4).
   - u2's guard policy gains an allow-list rule for the lab tool. It covers the tool's script at any path, after `uv run`, as `python -m` with its module, or as `python` with its file. The first word after the tool must be `status` or a help flag; anything else is blocked. A command added to the tool later is blocked until the policy names it. The guard's shell analyser learns to unwrap `uv run` and `python -m` for this rule.
   - Two lines stand behind the guard. The coding agent's read-only identity (REQ-013) holds no data role, and every writing command begins by writing the lease or the mark, so a writing command that got past the guard stops at that write, before it changes anything. And every yes is read from the controlling terminal, so no pipe, script or tool call can supply it.
   - Run as the coding agent, status prints the lease and the run records as not readable with that sign-in, and the rest from the agent's own reads.
7. **The job replaces the Rancher host's 03:00 shutdown, and the notifier admits the job's notices.**
   - **The 03:00 schedule goes once the job is live** (BR3.9). The lab change that adds the job's five assignments also removes `azurerm_dev_test_global_vm_shutdown_schedule.rancher` and its two variables from the lab root. That schedule cannot see a lease or a session. It would cut Rancher off from a session that is still reading, and leave a kept lab partial. The lab change merges only after the permanent change is applied and its live tests have passed, so the schedule stays until the job is live (`cicd-pipeline.md`, promotion step 8).
   - **The notifier gains a second prefix.** The four rules notify `ag-ops`, whose secure webhook calls u1's notifier. Today the notifier admits only metric alert rules of `rg-sre-lab` (`ALERT_RULE_ID_PREFIXES`), so `agents/secure_webhook.py` would refuse the job's notices with HTTP 403. The permanent change adds the prefix of the log search rules (`scheduledQueryRules/`) of the same group. The notifier then admits each notice and drops it, posting nothing to Slack, since contract C7 allows only the dead-letter template in Phase 1. The action group's email reaches you (`monitoring-design.md`, "The notices' path").
8. **One Python tool runs the lab** (`tech-stack-decisions.md`).
   - The commands are one Python 3.12 command-line tool under `tools/lab/`, named `tools/lab/labctl.py` in u3's code generation plan. It has a subcommand each for rebuild and its resume mode, start, keep, status, teardown and full teardown, and runs with `uv run` from the project's environment.
   - It reaches Azure through the Azure SDK for Python, signed in with your Azure CLI login (`AzureCliCredential`). Its typed errors can be cut down to a code (REQ-103.5).
   - It runs Terraform through `tools/tf.sh` in JSON mode, checks each plan in its `terraform show -json` form, and applies only the saved plan you saw (REQ-025.4, REQ-026.2).
   - The rebuild registers the cluster with Rancher itself (Q4). `kubectl apply` reads the manifest from standard input, so the manifest never touches disk, and a second run is safe (REQ-025.5).
9. **The rebuild is timed to usable, a test budget proves the budget's alerts, and the Phase 1 gate is one Markdown record** (Q5, Q6, Q7, NFR Q3).
   - **The rebuild's clock** runs from the command's start until the lab is usable. Usable means four checks pass: Rancher answers its ping, Fleet reports every bundle Ready at the current `main` commit, the managed Prometheus add-on scrapes exactly one target, the Collector, and the gateway's copy of the Rancher token was refreshed after this run's Rancher configuration. The time you take to type yes counts. The rebuild then prints the elapsed time and the commit (BR1.6, REQ-025). The slower checks, span metrics, logs and the dashboard's panels, run after and are not timed (BR1.7).
   - **The target is 60 minutes to usable** (NFR Q3, REQ-025.1). Each wait limit is shorter than 60 minutes on its own, so a stuck step fails early. The target is soft: a slower rebuild still completes and counts at the gate, and its elapsed line says by how much it missed and names the slowest step.
   - **A US$1 test budget proves the alerts** (Q6, BR6.3, REQ-130). It has the US$200 budget's thresholds and recipient, and comes in its own PR. You confirm which emails arrived and on which dates. A second PR removes it once you confirm, or after 7 days. A read-only cost query for the month shows whether the Claude charges count in the subscription's spend. If they do not, the gap goes back to NFR Requirements (BR6.4).
   - **The Phase 1 gate is one Markdown file,** `docs/evidence/phase-1-gate.md` (Q7, BR7.1 to BR7.4, REQ-160). It holds only lines the commands printed: the date and the `main` commit, the rebuild's timed checks, elapsed time and commit, the slow checks, the verification's step lines, the teardown's last line, the newest stop-job record that stopped the lab, and the budget proof. It holds nothing private (BR7.2). It lands through a PR you merge, and you tag `phase-1` at the merge commit (BR7.4).

## Options considered

- **No full-teardown command** (Q1, option B). Rejected. REQ-026's purge clause would be recorded as not applying while Foundry is in the permanent layer, and a full teardown would stay a runbook section. You chose option A.
- **Foundry in the lab layer** (Q1, option C). Rejected. Every teardown would delete and purge it, and each rebuild would deploy the three Claude models again, with their Marketplace terms, and redeploy the hosted agent. You chose option A.
- **Other homes for the budget** (`infrastructure-specification.md`, "The budget's place"). Rejected:
  - `prevent_destroy` on the budget in the permanent root: it fails the whole permanent destroy, so the full teardown could never finish;
  - destroying the permanent root with `-target` for everything but the budget: Terraform 1.17.1 has no `-exclude`, so the targets would have to name every other resource, and would drift as the root grows;
  - the bootstrap script: it keeps no Terraform state and CI does not plan it, so a change to the budget's notifications would lose its review.
- **Destroying an idle lab,** after two idle days or every night (Q2, options B and C). Rejected. Both need delete rights on the lab's resource groups, and the nightly destroy makes every session begin with a rebuild. You chose option A, stop only.
- **Measured activity** (Q3, option B): Rancher sign-ins and Kubernetes API calls from the cluster's audit logs. Rejected. It needs the cluster's control-plane logs sent to Log Analytics, which adds ingestion cost. You chose option A, the lease.
- **The nightly stop alone** (Q3, option C). Rejected. REQ-131's idle clause would be recorded as not met in Phase 1.
- **Other numbers for the job** (NFR Q1, NFR Q2, NFR Q4). Rejected; you chose option A of each:
  - a 4-hour lease, up to about US$1 more for each session you forget; or a 1-hour lease, which stops the lab in any pause longer than an hour, after which a start takes a few minutes;
  - a nightly stop at 23:00 UTC, so a forgotten lab costs less each night, or at 06:00 UTC, so late work is cut off less often. You kept 03:00 UTC, the time the Rancher host stops today;
  - a reminder after 24 hours, which may come after an ordinary day off; or no reminder, leaving it to the budget emails and status.
- **Another platform for the job** (`tech-stack-decisions.md`). Rejected:
  - a Container Apps job: its environment is in the lab layer and goes with it, and a permanent environment would add hourly charges;
  - Azure Automation: its Python runtime is older than 3.12, and it is one more platform to secure;
  - a Logic App: the rules are code that needs unit tests.
- **App Configuration for the lease.** Rejected. Its data roles cover the whole store, so the job could read every setting.
- **A new role for the open-session count.** Rejected. u1's `ledger-reader` is the narrowest existing role, and no incident text leaves the store. Azure has no data action that permits a count but not a read, so a narrower role would narrow nothing that matters (`infrastructure-specification.md`, "Data roles"). The job's code asks only for the count (LSD-10).
- **The notices on Slack.** Rejected. New Slack templates in the notifier would change contract C7 in Phase 1, and the job posting to Slack itself would need the webhook secret.
- **Review alone for the job's roles.** Rejected. The job is the lab's first unattended identity that can change a resource, so a CI check holds its roles, as u2's check holds the coding agent's.
- **A shell script, or Make targets, for the commands.** Rejected. A shell script's plan checks and JSON handling are hard to test in bash 3.2. The design's reasons for one Python tool cover both: it follows team practice, it reuses u1's Python Rancher configuration in the same process, and its plan checks and state table need unit tests with fakes.
- **Calling `az` and parsing its text.** Rejected. Its errors can carry IDs (REQ-103.5).
- **The Kubernetes Python client for the cluster's registration.** Rejected. It has no apply, so a second run fails on objects that already exist.
- **Other ways to run and record the rebuild and the gate** (Q4, Q5, Q6, Q7, NFR Q3). Rejected; you chose option A of each:
  - the cluster's registration left as three commands you run in a second terminal, as now, with the clock running while it waits for you (Q4, option B); or two commands, with your apply between them, so the elapsed time covers both and the gap (Q4, option C);
  - the clock stopped only when every check of the runbook's "Check the lab" section passes, span metrics and logs included, which adds about 10 minutes on a fresh lab (Q5, option B); or when the Rancher script prints `Rancher is configured`, before Fleet and the Collector are proven (Q5, option C);
  - a 45-minute target, tighter and more likely to need a second look on the first runs (NFR Q3, option B); or no target, with each wait limit set on its own (NFR Q3, option C);
  - the budget proven by its Terraform plan and the first real alert, which comes only when the month's spend passes US$100 (Q6, option B); or by Azure's action-group test, which tests delivery, not the thresholds (Q6, option C);
  - a screen recording of the gate's demo beside the Markdown record, kept outside Git and linked from it (Q7, option B), or committed to the repository (Q7, option C). The record holds only lines the commands printed, which can be checked for private values line by line (BR7.2).

## Consequences

- **How you work changes.**
  - Teardown is the everyday command. The full teardown is for pausing the project, and the way back from it is one ordered runbook section (W10, BR5.8).
  - The lab stops itself at the first hourly check after its lease runs out, and every night at 03:00 UTC, unless a command is at work or an agent session is open. Rebuild and start give it a 2-hour lease. You run `keep` to hold it longer, and `start` to bring it back.
  - A stopped lab still bills about US$0.17 to US$0.23 an hour, for Grafana, load balancers, public addresses and disks (`functional-spec.md`, residual risks). The reminder after 48 hours says so. Tear the lab down when you are done with it.
  - In Phase 1, the job's notices reach you by the `ag-ops` email, not on Slack.
  - The coding agent may run the tool's status, and nothing else of it.
- **The rollout has a fixed order** (`cicd-pipeline.md`, "Promotion").
  - The CI rules merge before the permanent change, whose plan would otherwise fail `role-scope`.
  - The lab change can be planned only after the permanent change is applied, since it reads the job's outputs from the permanent state. It also waits for the live tests that show the job running, because it removes the 03:00 schedule.
  - The first rebuild is the tool's (promotion step 10). It proves the Container Apps group's assignment and the job's first stop of a running lab.
- **Cost.** About US$2.10 a month at list prices, and at most about US$3.60 if the Flex Consumption free grant were used up. That is under REQ-130.4's US$5 (`infrastructure-specification.md`). The four alert rules are most of it. Each idle hour the job stops saves about US$0.26 to US$0.32.
- **Security implications.**
  - The job is the project's first identity that changes resources with nobody present. At worst it stops the lab while you use it, which `start` undoes. It holds no start, write or delete right.
  - Two disclosures are accepted (LSD-2). The group list shows every resource group's name, location and tags. `ledger-reader` would let the job read incident items; its code asks only for the count (LSD-10).
  - `role-scope` is looser in one named place, the second exception, and tighter for every other unknown scope.
  - A forged keep-until far in the future can come only from your sign-in, and the nightly stop ignores the lease. So it costs at most a day's running (LSD-4).
  - The full teardown deletes the incident history, the lease and the run records with the ledger. It lists them before you type the name (BR5.1). The account's 30-day continuous backup allows a restore by hand; no command does it.
- **Residual risks.**
  - **The Container Apps group's assignment is unproven until the first rebuild.** The AKS node group accepts the reader assignment, because `aks-sre-lab` does not lock its node group down. Whether the Container Apps environment's group does is not documented. The first rebuild after the lab change either creates `lab_stop_reads_cae` or fails on it with an authorization error. The fallback is a follow-up lab PR that drops the assignment and takes the group out of the job's scan. The job then reports the environment as still billing for its managed load balancer and public IP, whenever it exists. Status, with your sign-in, still lists the group (`infrastructure-specification.md`).
  - **The live tests' setting changes drift from Terraform until put back.** Three live tests change one of the job's app settings by hand: a subscription that does not exist and a ledger endpoint that does not answer, each for one run, and the timer turned off for at least 7 hours. Terraform sees no drift, because Azure leaves app settings out when it returns the app. So applying the permanent root again would not put a setting back. You put each back by hand after its run, with the runbook's commands (`monitoring-design.md`, "The live tests").
  - **No manual rebuild between the job going live and the first rebuild with the tool** (`cicd-pipeline.md`, promotion steps 6 to 10). Before the lab change is applied, the job could not read a lab rebuilt by the runbook's steps, and would fail every hour (LRD-1). After it, no fresh lease would hold such a lab up, and the next run would stop it, during the rebuild if it came then.
- **To watch.**
  - Once the 03:00 schedule is gone, a broken job leaves the Rancher host running until you act on the alert (`functional-spec.md`, residual risks).
  - While the workspace's 0.5 GB daily cap holds, a job that stops running raises no missing-run notice for up to about a day (LOD-4). The live test with the timer off for more than 6 hours shows whether a metric rule on the job's executions can close that gap.
  - The first month's cost view checks the free grant and the alert rules' meter.
- **Rollback.** Each change is a revert PR through the same path (`cicd-pipeline.md`, "Rollback").
  - Reverting the lab change brings back the 03:00 schedule. It must come before a revert of the permanent change, which removes the job, its rights, its rules and its outputs, and keeps the two containers and your data roles.
  - Reverting the CI exception makes the job's plans fail `role-scope`, the safe direction.
  - The budget moves back with a `removed` block in the budget root and an `import` block in the permanent root, applied in that order.
  - Reverting the tool leaves the runbook's manual steps. While the job is live, a lab rebuilt that way needs a lease written by hand first, or the permanent change rolled back.

## AI involvement

Claude wrote u3's design and proposed the options behind it: Q1 to Q7 of the functional design and NFR Q1 to NFR Q4, each with a recommendation. You chose the recommended option every time, on 2026-12-27. The design reviews then raised points, which Claude fixed before moving on. One changed what you had chosen: the job lost the start right that Q2's option A gave it (functional design review R-02). Another added the retirement of the Rancher host's 03:00 shutdown once the job is live (R-05). The NFR design review (R-04) had the second `role-scope` exception name exactly what it accepts before you are asked to approve it, and the infrastructure design review (R-03) had `lab-stop-roles` attribute every assignment that can reach the job. Infrastructure Design asked you no questions. Claude chose the budget's own root, the drift run's second part with its bootstrap change, the notifier's second prefix, and the Container Apps group's fixed name with its fallback; that stage's diary names them as choices you may overrule. You approved the code generation plan, whose first step is this record. Claude drafted this record from the design files. Whether it is accepted is your call at review.
