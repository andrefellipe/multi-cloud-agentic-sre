# ADR-0021: Pipeline infrastructure: where the build departs from the design

- Status: Accepted
- Date: 2026-12-07
- Requirements: REQ-102.1, REQ-130.3, REQ-140.3, REQ-152.1

## Context

PR 4 of the Azure rebuild adds the alert pipeline to `infra/azure/permanent`: Service Bus, the Cosmos DB ledger and four function apps. The infrastructure design left several points open "until Code Generation", and reading Microsoft's documentation and the pinned providers' source on 2026-12-07 showed that some rows of its tables cannot be built as written. None of this has been applied yet.

## Decision

1. **The function apps are declared with `azapi`, not `azurerm`.** With identity sign-in, `azurerm` 5.15.0 still writes a host storage connection string with an empty key, and the host then logs storage errors (provider issue 29149). An `azapi_resource` of `Microsoft.Web/sites@2025-03-01` gives each app exactly the settings in the code, and `azapi` checks every property name at `validate`.
2. **Cosmos DB consistency is Strong, not Session.** The starter reads an incident the pipeline wrote a moment before, with another client and so without that write's session token; under Session it could miss the incident and drop the session start. With one region, Strong costs no write latency and doubles the request units of a read.
3. **The ledger's two data roles also carry `readChangeFeed`.** Microsoft: SDK queries need both `executeQuery` and `readChangeFeed`.
4. **The Service Bus receivers keep Data Receiver only, as designed.** Microsoft asks for Data Owner or a custom read role for accurate scaling; without it the scale controller estimates by peeking. With one instance at most, only the wake-up time is affected, and the first deployment measures it against REQ-120.1's 60 seconds.
5. **Each app identity gets two roles the design's table lacks:** Storage Table Data Contributor on its own storage account, for the host's diagnostic events, and Monitoring Metrics Publisher on `appi-sre-lab`, which takes telemetry from Entra identities only.
6. **My own account gets data roles on the pipeline:** receive and send on each of the two queues, and read on the ledger. Neither service answers a key, and owning the subscription opens no data, so without them the replay tool cannot run. The coding agent's read-only identity gets none of them.
7. **The CI plan identity may list the Cosmos DB account's keys** (`listKeys`, `readonlykeys`, `listConnectionStrings`). `azurerm` 5.15.0 calls all three on every read of the account and fails the plan on a refusal. The account has key sign-in and key-based metadata writes off, so a key opens nothing.
8. **Globally named resources carry the subscription's suffix**, as the Key Vaults already do: the namespace, the Cosmos DB account, the apps and their storage accounts.
9. **The apps are in the permanent layer and deployed by me**, with the Azure CLI and a remote build, from zips that `tools/build/package.py` builds (`tools/deploy/functions.md`). Terraform creates them empty.

## Options considered

- **Function apps with `azurerm_function_app_flex_consumption`, removing the stray setting by hand.** The setting comes back with the next apply that touches the app.
- **Session consistency, with the starter retrying an incident it does not find.** Works, and is the fallback if a serverless account refuses Strong. It turns a store property into a rule every future reader of the ledger has to remember.
- **Built-in Cosmos DB data roles.** Wider than needed: they add stored procedures and conflict management.
- **Data Owner on the queues for the two receivers.** Fixes the scaling estimate but also lets a receiver send and manage, against SD-1. If the wake-up is too slow, the fallback is a custom role with the queue read action only.
- **Declaring the Cosmos DB account with `azapi` so the plan identity needs no key actions.** Keeps the plan role free of `listKeys`, at the price of hand-written request bodies for the account and no provider support for its lock and backup arguments. Worth revisiting if the account's key sign-in were ever turned on.
- **No data roles for me, and a break-glass role when a replay is needed.** Narrower day to day, but the dead-letter notice asks for a replay, and a replay that first needs a role assignment and five minutes of waiting is not a working runbook.

## Consequences

- The first apply has to prove what no document states: Strong consistency and the 30-day continuous backup on a serverless account, the publishing-policy update on a Flex Consumption app, and that roles scoped to one container let the SDK start. Each has its fallback in a comment beside the resource.
- `azapi` resources are not covered by the plan guard's role checks, and neither are Cosmos DB data-role assignments: `tools/ci/check_plan.py` judges `azurerm_role_assignment` only. The scopes are container-level in the code; the guard should learn the data-role resource before another one is added.
- The bootstrap must be run again before the first plan: three more resource providers and the plan role's new actions.
- The design's resource names, identity table and consistency row no longer match the build. This is recorded as a deviation at the Code Generation review.
- A strong read costs twice the request units. At the lab's volume that is cents a month.

## AI involvement

Claude researched each point, chose these options while building PR 4 and recommended them. Points 6 and 7 widen what an identity may do, and Claude pointed them out as the ones to look at hardest. I accepted all nine as recommended on 2026-12-07 and rejected nothing.
