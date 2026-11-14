# NFR Requirements questions: u1-walking-skeleton

Most non-functional targets for the skeleton are already set, so they are not asked again:
- the latency targets of 60 seconds and 2 minutes (REQ-120);
- the timestamps (REQ-121);
- no lost alert (REQ-140) and idempotency (REQ-141);
- the quality bars (REQ-150) and pinning (REQ-112);
- no static keys (REQ-152);
- the US$150 monthly budget (REQ-130).

They come from `inception/requirements-analysis/requirements.md`, the contracts in `inception/contract-design/contract-summary.md`, and the u1 design in `construction/u1-walking-skeleton/functional-design/` (`functional-spec.md`, `rules.md`). These two questions cover what is still open.

## Q1. [Development] Which Python type checker should the project use?

The requirements left this to the first Python unit, and u1 is it (open question in `requirements.md`). The checker runs in CI and blocks a PR on failure (REQ-150), and every later unit uses the same one.

A. mypy in strict mode, with the Pydantic plugin for the shared contract models. It is pure Python, so `uv.lock` pins it together with everything else. (Recommended)
B. pyright in strict mode. Faster, and strict checks are its default, but it runs on Node.js and its PyPI wrapper fetches the pyright package from npm, outside `uv.lock`.
X. Other (please specify)

[Answer]: A

## Q2. [Operations] Should the incident history survive the nightly teardown?

The lab is torn down at night and rebuilt from zero (REQ-025, REQ-026, REQ-131, built in u3). The incident table holds the Phase 1 gate evidence: the alert, the incident and its timestamps (REQ-160). It also holds the 14-day memory of already-seen alerts (Q4 of the u1 functional design). Where these live decides how u1 splits its Terraform.

A. Keep them. The incident table, the dead-letter queue and their alarms live in a small permanent part of the Terraform, which teardown never touches. Idle, they cost almost nothing, and the evidence and the duplicate memory survive every rebuild. (Recommended)
B. Tear them down with the lab every night. Before each teardown, you export the gate evidence; the duplicate memory starts empty after every rebuild.
C. Keep only the incident table; the dead-letter queue is rebuilt with the lab.
X. Other (please specify)

[Answer]: A
