# GitHub setup files

Copy these into `.github/` before the first commit (see `docs/runbooks/phase-0.md`, step 3):

- `pull_request_template.md` goes to `.github/pull_request_template.md`
- `methodology-checks.yml` goes to `.github/workflows/methodology-checks.yml`

These are the Phase 0 starting copies. The live files under `.github/` have changed since and are the ones to read; this folder is kept only so that `docs/runbooks/phase-0.md` can still be followed from the first commit.

The workflow copy runs `tools/claude-hooks/test-guard.sh`, the tests of the Phase 0 shell guard. u2 retired that guard and its tests in #95, so the copy works only at a commit before that one. Today's guard is `tools/claude-hooks/guard.py`, and its tests are the `guard-tests` job of `.github/workflows/methodology-checks.yml`.
