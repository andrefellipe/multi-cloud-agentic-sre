# ADR-0015: The lab's machines use Standard_D2as_v4

- Status: Accepted
- Date: 2026-12-03
- Requirements: REQ-020, REQ-130

## Context

The infrastructure design sized the lab's three machines (two AKS nodes and the Rancher host) as `Standard_D2as_v5`: 2 vCPUs, 8 GiB, AMD, x86-64. It named fallbacks in order: `Standard_D2as_v6`, `Standard_D2s_v5`, then an Arm size.

Before the first apply of the lab layer, the quota check showed that the subscription has a limit of 0 vCPUs in East US for every v5 family, the planned one included. The lab needs 6. A request for 6 vCPUs of the DASv5 family through `az quota update` was refused on 2026-12-03 with `QuotaNotAvailableForResource`, and the limit stayed 0.

Sizes of the v4 and v6 generations have a limit of 10 vCPUs each and no restriction in the region.

## Decision

The lab uses `Standard_D2as_v4` for the AKS nodes and the Rancher host.

## Options considered

- **`Standard_D2as_v4` (chosen).** The same shape as the planned size, quota already present, and it accepts the SCSI disk controller the Rancher host's Terraform uses. The change is the default of two variables. Retail price US$0.096 an hour each in East US, against US$0.086 for the planned size: about US$0.03 an hour more for the three machines, or about US$7 a month if the lab ran all month. It is an older hardware generation and was not on the design's fallback list.
- **`Standard_D2as_v6`.** The design's first fallback, quota present, US$0.091 an hour. Its disk controller is NVMe only, so the Rancher host's disk and image settings would change, and that change could not be proven before the machine first boots. It lost on risk, not on price.
- **`Standard_D2s_v5`.** The design's second fallback. Its family has a limit of 0, like every v5 family.
- **A support ticket for the v5 quota.** No code change, but it could take days and be refused again. The lab apply would wait meanwhile.

## Consequences

- The lab can be applied now, with no quota request pending.
- The lab's hourly cost rises by about US$0.03 while it runs. The cost table in the infrastructure specification still shows the v5 price until the records are next revised.
- v4 is an older generation. If Azure retires it in the region, or if the v5 quota is later granted, the size is one variable to change.
- The quota check stays a step before the first apply of the lab layer, now against the DASv4 family.

## AI involvement

Claude ran the read-only quota and size checks, found the limit of 0, and first recommended requesting the v5 quota, which I chose and Azure refused. Claude then offered three options and recommended `Standard_D2as_v4`; I chose it. I rejected `Standard_D2as_v6` and the support ticket.
