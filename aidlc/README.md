# The AI-DLC records

This folder is the written record of how the project was specified, designed and built. It is produced by the AI-Driven Development Lifecycle (AI-DLC), run with [awslabs/aidlc-workflows](https://github.com/awslabs/aidlc-workflows) in Claude Code ([ADR-0001](../docs/adr/0001-adopt-ai-dlc-and-project-plan.md)).

AI-DLC walks each piece of work through ordered stages: requirements, user stories, design, units of work, then for each unit its functional design, non-functional requirements and design, infrastructure design and code. At each stage the AI drafts, a reviewer agent challenges the draft, and the human owner approves before the next stage starts. Everything it writes, and every approval, lands here.

## These files are evidence

The records are not edited by hand, by the owner or by Claude. The framework writes them, and the audit trail records each change with the turn that caused it. A correction goes through the workflow, as a new decision or a new revision, never as an edit to an old file. They are committed in their own pull requests, copied byte for byte from the working checkout. Since u2, such a pull request comes from the coding agent's machine user and needs the owner's approval as code owner. When it also carries the guard's log, `docs/evidence/hook-audit.jsonl`, it needs the owner's `guardrail-change` label too, because that log is a protected path. After the merge, the owner brings the working checkout to `main` with a mixed reset, `git reset origin/main`, which leaves the live record files as they are.

This page is the one file in the folder written by hand. The framework does not read it.

## What is where

| Path | What it holds |
| --- | --- |
| `spaces/default/` | The project's only space. A space groups the work of one team. |
| `spaces/default/memory/` | The rules every stage reads: `org.md` (framework defaults), `team.md` (the practices the owner affirmed), `project.md` (rules specific to this project, including what the AI must never do), and `phases/` (rules for each phase). |
| `spaces/default/codekb/` | A description of the code as it stood when the work began, from the reverse-engineering stage. |
| `spaces/default/intents/` | One folder for each piece of work (an intent), and `intents.json`, which lists them. |

`active-memory`, `active-space` and the dot-folders are local to each machine and are not committed.

## How to read one intent's record

There is one intent so far: `spaces/default/intents/261110-agentic-sre-inception/`, started on 2026-11-10. Read it in this order:

1. **`aidlc-state.md`**: where the work stands. It lists the stages to run and to skip, which are done, which runs now, and the units of work.
2. **`project-description.json`**: the owner's request that started it, word for word.
3. **`inception/`**: one folder per stage, in the order they ran:
   - `requirements-analysis/requirements.md`: the requirements, in EARS form, with their IDs (`REQ-NNN`), which commits, pull requests and tests cite;
   - `user-stories/`, `domain-design/`, `contract-design/`;
   - `units-generation/`: how the work is cut into units, such as `u1-walking-skeleton`;
   - `delivery-planning/`: the order the units are built in.
4. **`construction/<unit>/`**: for each unit (`u1-walking-skeleton`, `u2-coding-agent-guardrails`), its design stages (`functional-design/`, `nfr-requirements/`, `nfr-design/`, `infrastructure-design/`) and `code-generation/`. In `code-generation/`, `code-generation-plan.md` is the step-by-step build plan, with each step ticked as its pull request merges.
5. **`audit/`**: the audit trail, one file per clone of the repository. Each line is a timestamped event: a stage started, a question asked, the owner's answer, an approval, a command the AI ran.

Inside a stage's folder:

- the stage's documents, named for what they hold;
- `*-questions.md`: the questions the AI asked the owner, with the answers;
- `reviews/review-NN.md`: each pass of the reviewer agent, with its verdict, `READY` or `NOT-READY`;
- `memory.md`: the stage's diary of observations and departures from the design, written as the stage runs;
- `traceability.json`: which requirements each part of the stage's output covers.

## Where the records and the rest of the repository meet

- Decisions big enough to outlive a stage are also written as ADRs in [docs/adr/](../docs/adr/README.md).
- The README's [status table](../README.md#status) gives the current state in one page. Where it and an older record differ, the README and the ADRs are current: the records keep what was decided at the time.
- Some records describe the first, AWS design. The move to Azure ([ADR-0013](../docs/adr/0013-move-to-azure-with-claude-on-foundry.md)) revised them through the workflow, so an older revision may survive next to the current one in the audit trail.
