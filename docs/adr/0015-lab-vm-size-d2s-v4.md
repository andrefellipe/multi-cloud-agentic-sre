# ADR-0015: The lab's machines use Standard_D2s_v4

- Status: Accepted
- Date: 2026-12-03
- Requirements: REQ-020, REQ-130

## Context

The infrastructure design sized the lab's three machines (two AKS nodes and the Rancher host) as `Standard_D2as_v5`: 2 vCPUs, 8 GiB, AMD, x86-64. It named fallbacks in order: `Standard_D2as_v6`, `Standard_D2s_v5`, then an Arm size.

The lab runs in East US 2. In that region the subscription has:

- a limit of 0 vCPUs for every v5 family, the planned one included. The lab needs 6. A request for 6 vCPUs of the DASv5 family through `az quota update` was refused on 2026-12-03 with `QuotaNotAvailableForResource`;
- a restriction, `NotAvailableForSubscription`, on the AMD sizes `Standard_D2as_v4` and `Standard_D2as_v5` for the whole region;
- a limit of 10 vCPUs for the v3, v4 and v6 families, and 10 vCPUs for the region in total.

This ADR first chose `Standard_D2as_v4` (merged with #44). That choice rested on quota and restriction checks that Claude ran against East US, the wrong region. The first apply of the lab layer failed on it: AKS answered that the size is not allowed for the subscription in East US 2, and the Rancher VM failed with `SkuNotAvailable`. The checks were repeated against East US 2 and this ADR was corrected.

## Decision

The lab uses `Standard_D2s_v4` for the AKS nodes and the Rancher host.

## Options considered

- **`Standard_D2s_v4` (chosen).** 2 vCPUs, 8 GiB, Intel, x86-64. Quota is present (10), the region has no restriction on it beyond availability zones, which the lab does not use, AKS lists it as allowed, and it accepts the SCSI disk controller the Rancher host's Terraform uses. The change is the default of two variables. Retail price US$0.096 an hour each in East US 2, against US$0.086 for the planned size: about US$0.03 an hour more for the three machines.
- **`Standard_D2as_v4`.** The first choice of this ADR. Not available to the subscription in East US 2.
- **`Standard_D2as_v6`.** The design's first fallback, quota present, allowed outside zone 1, US$0.091 an hour. Its disk controller is NVMe only, so the Rancher host's disk and image settings would change, and that change could not be proven before the machine first boots. It lost on risk, not on price.
- **`Standard_D2s_v5`.** The design's second fallback. Its family has a limit of 0, like every v5 family.
- **A support ticket for the v5 quota.** No code change, but it could take days and be refused again. The lab apply would wait meanwhile.

## Consequences

- The lab's hourly cost rises by about US$0.03 while it runs. The cost table in the infrastructure specification still shows the v5 price until the records are next revised.
- The machines are Intel, not AMD. Nothing in the lab depends on the processor vendor; every image is x86-64.
- v4 is an older generation. If Azure retires it in the region, or if the v5 quota is later granted, the size is one variable to change.
- The quota and restriction check before the first apply of the lab layer names the lab's region explicitly, East US 2, and the DSv4 family.
- Whether a size can really be created is known only when Azure creates it: a size can pass every check and still fail for capacity.

## AI involvement

Claude ran the read-only quota and size checks and recommended requesting the v5 quota, which I chose and Azure refused. Claude then offered three options and recommended `Standard_D2as_v4`; I chose it, and rejected `Standard_D2as_v6` and the support ticket. Claude had run those checks against East US, not East US 2, and the apply failed. Claude repeated them against the right region and proposed `Standard_D2s_v4`, the same kind of change I had already chosen.
