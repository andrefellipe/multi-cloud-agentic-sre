# ADR-0027: The coding agent's guard is hardened before it is wired in

- Status: Proposed; a false positive fixed on 2026-12-20 (To watch)
- Date: 2026-12-15
- Requirements: REQ-001, REQ-002, REQ-003, REQ-005, REQ-011, REQ-012, REQ-014

## Context

The guard u2 builds, `tools/claude-hooks/guard.py` with its `sre_guard` package and `guard-policy.toml`, runs before each of Claude Code's tool calls. It reads the text of the call and blocks the ordinary forms of what the agent must not do. It is a seatbelt, not a lock:

- It sees the words of a call, not what a script, a `make` target or an interpreter's code does once it runs.
- The primary control is what the agent's own identities may do (ADR-0025, SD-1): a read-only Entra user, and a machine user whose token can push branches and open PRs but cannot merge, approve in a way that counts, or change workflows.

The guard core and its command rules merged as u2's PR 1 and PR 2 (#82, #83), not yet wired. Building PR 9, which wires the guard into Claude Code, a live check on the owner's Mac found ways round it that an agent could take by slip, without looking for one:

- **A protected program run by another path:** a relative, `./`, absolute or linked path, or a program run through an interpreter.
- **Claude Code started from the shell,** with settings and hooks its own command line picks.
- **SSH and the Keychain,** which sign in with the owner's key, not the agent's token.
- **uv's folders,** where the guard's own interpreter lives, and the uv commands that write them without naming them.
- **Built-in tools Claude Code added since the design,** and the MCP resource tools, which passed by their type.

Reviewing the fix found three more classes:

- **Code planted to run later, outside the session:** git hooks and configuration, Claude Code's and AI-DLC's extension points, programs installed on `PATH`, and macOS jobs. Your terminal, a hook or another session would run them with your sign-ins and no guard.
- **Commands that rewrite the project checkout without naming a path:** a branch switch, a reset, a pull, a stash pop, a patch or an unpacked archive. Any of these can replace `.claude/settings.json`, the guard or `.github/` with another copy. The project checkout is the guard's own: Claude Code loads its settings and hooks from it.
- **False positives on everyday work.** These include the pre-push privacy scan given a transcript path under `~/.claude/`, `jq` on the settings file, and a commit message shaped like `host:path`. A guard that blocks ordinary work gets switched off.

## Decision

1. **Three new rules.**
   - **`nested-agent`:** Claude Code started from the shell is blocked. That covers the program `claude`, bare, by path or behind a wrapper, and the package through `npx`, `bunx`, `pnpx`, `npm exec`, `pnpm dlx`, `yarn dlx`, `bun x` or `node`. A subagent goes through the Agent tool, which the guard judges.
   - **`persistence`:** commands that leave code to run later outside the session without naming where are blocked:
     - every `git config` but a read, in any scope, `git maintenance`, `git lfs install` and git's template settings;
     - installs into a folder on `PATH` (`brew`, global `npm` and its kin, `pip --user`, `pipx`, `cargo`, `go` and `gem` installs);
     - macOS jobs: `launchctl`, `crontab` but `crontab -l`, `at`, `batch` and `osascript`.

     `uv sync`, `uv add`, `uv run` and a project's own `npm install` still pass.
   - **`live-checkout`:** commands that switch the project checkout's branch or rewrite its files without naming a path are blocked.
     - The git commands: `checkout`, `switch`, `reset`, `merge`, `pull`, `rebase`, `cherry-pick`, `revert`, `am`, `restore`, `read-tree`, `checkout-index`, `clean`, `bisect` and `sparse-checkout`. Also `apply` but its read-only forms, `stash` but `list` and `show`, `submodule update`, and `worktree add`/`move` into the project outside `build/`.
     - They are blocked in the project checkout, in a folder the guard cannot know, or when `--git-dir`, `--work-tree`, `-c core.worktree` or a `GIT_DIR`-like variable points git elsewhere. A `-c` that defines an alias blocks any git command.
     - `patch` and archive extraction are blocked when their destination is the project outside `build/`, a protected path, or unknown.
     - The same commands pass in a worktree under `build/`.
2. **Wider protected paths.**
   - **In the project:** all of `.git/` and all of `.claude/`.
   - **In your home:**
     - what Claude Code loads or runs at user level under `~/.claude/` (its settings, `CLAUDE.md`, rules, skills, commands, agents, plugins, hooks and the rest); `~/.claude/projects/` and `~/.claude/plans/` stay writable for the session's own memory and plans;
     - git's `~/.gitconfig` and `~/.config/git/`;
     - all of `~/.local/bin/` and `/opt/homebrew/`;
     - `~/Library/LaunchAgents/`;
     - uv's Python, tool and cache folders.
   - **Programs the agent may still run:** a folder marked `runnable` lets its programs run while staying unwritable. The deepest marked entry decides, so uv, `az`, `gh` and `aws` run from `/opt/homebrew/`, and nothing else there does.
   - **More credential stores:** `~/.ssh/`, uv's index credentials and `~/.claude/.credentials.json`. The agent may not name them, reads included.
   - **More under `credential-switch`:** the SSH programs, `rsync` and git to an SSH remote, and the Keychain's `security`.
3. **Tools stay refused unless listed.** A tool the policy's `knownTools` does not name is denied, so a tool Claude Code adds later waits for a reviewed PR. These were reviewed against Claude Code 2.1.347 and left off:
   - `SendMessage`, which reaches other sessions the guard does not judge;
   - `EnterWorktree` and `ExitWorktree`, which move the session to an unprotected copy of the project or delete one;
   - `Workflow`, whose agents' options are hidden in a script;
   - the cron, wake-up and remote-trigger tools, which schedule prompts outside the call;
   - `REPL` and `PowerShell`, which run code the shell rules never see;
   - the tools that reach claude.ai or a phone.

   The MCP resource tools are judged as calls of the server they name, against the same allowlist, which lists none of them.
4. **A path is judged by where it lands.**
   - A word that is one path is resolved exactly, links followed and also as written: an absolute or `~` path from the root, a relative one from the folder the command runs in. So `~/.claude/projects/x` or another repository's `.git` is not the project's `.claude/` or `.git/`.
   - The protected paths' bare names are searched for only in text the guard cannot resolve: inline code, heredocs, lists, a flag with its value stuck on, and a relative path after a `cd` it cannot follow.
   - A credential store's name blocks in any text.
   - `jq` is a read, and so is `yq` without `-i`.
5. **SSH remotes are judged where git takes a repository.** That means:
   - the repository operand of `push`, `pull`, `fetch`, `clone`, `ls-remote`, `fetch-pack`, `send-pack` and `request-pull`;
   - the URLs of `remote add`, `remote set-url` and `submodule add`;
   - `push --repo` and `archive --remote`;
   - the `-c`, `--config-env` and variable settings the credential rule already reads.

   A word that starts with `ssh://`, `git+ssh://` or `ext::` blocks in any git command. A message, a `rev:path` or a refspec shaped like `host:path` passes.
6. **Branch work happens only in worktrees under `build/`.** The agent works with `git worktree add build/wt-<name>` and `git -C build/wt-<name> …`. You bring merged changes into the project checkout from your own terminal, as the u2 runbook's step 43 does.

All of this is one pull request, #94. It sits outside the twelve pull requests of u2's code-generation plan and ticks none of its boxes.

## Options considered

- **Six pull requests, one per gap.** Rejected.
  - The rules share `paths.py`, `rules_paths.py` and the policy file, so six PRs would each rework the same three files and be reviewed against a moving base.
  - None of the rules is live until PR 9 wires the guard in, so landing them one by one protects nothing sooner.
  - They are reviewed as one change, with one set of tests and one fault-injection run.
- **Leaving the gaps until after PR 9.** Rejected. The guard would go live with known ways round it, and the README's account of what it blocks would be wrong from the first day.
- **A stronger layer now, under the guard.** Deferred to a later decision, not rejected. Three candidates:
  - managed settings, which only an administrator can write and which can allow managed hooks only, so no project, local or user setting turns the guard off (option B of u2's decision Q5);
  - the guard and its policy installed where the agent's user cannot write, rather than in the project checkout;
  - Claude Code's sandbox for the Bash tool, which confines what a command can write and reach at the operating-system level, whatever its text.

  Each changes how you set up the Mac and start Claude Code, outside this repository, and needs your decision. The sandbox's effect on the agent's ordinary work (uv, git, `az`, `gh`) has not been tried. This record keeps the guard as the seatbelt it was designed to be; a later ADR takes up the lock.

## Consequences

- **How you work changes.**
  - Branch work, PR checks included, happens in worktrees under `build/`. The agent cannot switch, reset, pull, merge or pop a stash in the project checkout; you sync it from your own terminal.
  - Installing a tool (`brew`, a global `npm`, `uv tool install`, `uv python install`) and changing git's configuration are yours to do, from your own terminal.
  - A few everyday spellings change for the agent. `cd build/wt-x && git switch y` blocks, since the analyser keeps the folder before a `cd`, so it writes `git -C build/wt-x switch y` instead. A `tar`, `unzip` or `cpio` with a word the guard cannot know blocks as `unparsed-command`.
- **Design records.** `functional-design/rules.md` gains the three rule names, `nested-agent`, `persistence` and `live-checkout`, at the code generation review. This PR leaves the AI-DLC records untouched.
- **Tests.** Every judged rule keeps an allow and a block case in `tests/u2/fixtures/rule-cases.json`. Each new rule and each part of one has its own tests, and an injected fault in each part was caught by them.
- **Security implications.**
  - **Stricter for the agent, unchanged for you.** Every new block applies to the agent's session only; your own terminal runs as before.
  - **Looser in two places, on purpose.** A path outside the project no longer matches a project path by its bare name, and an SSH shape counts only where git takes a repository. In both, what can still reach a protected path or an SSH remote is judged exactly: the resolved path, the repository operand, the scheme URL.
  - **The audit log still holds the rule name only,** never an argument, a path or a message (REQ-006.1).
  - **The identities bound what any gap can reach.** A command the guard misses still runs as the read-only Entra user and the machine user's narrow token.
- **Residual risks.** They are listed in the guard's README under "What it does not see". The ones this change leaves:
  - code a script, a build or an interpreter runs once started;
  - a git alias already in your own configuration (`git co`), which the agent cannot add but the rule does not expand;
  - names inside a patch or an archive unpacked under `build/` that climb out with `..`, are absolute, or pass through a link the archive carries;
  - code the agent leaves in a checkout, which runs with your sign-ins when you run `make check` or open the folder in a tool that runs its files. So read `git status` before you run anything from a checkout the agent has changed.
- **To watch.**
  - Claude Code's tool list and its user-level folders at each upgrade. A new tool is denied until listed, but a new extension point under `~/.claude/` is writable until it is protected.
  - False positives in daily use. A guard that blocks ordinary work invites switching it off, so each one goes back to a test case and a fix.
    - **2026-12-20, the first since the guard went live:** `git status --short | cut -d/ -f1-3` was refused as `credential-store`. The guard took a flag's stuck value for a path, as it must for `tar -C/`, so `cut`'s separator became the root folder, which holds the credential stores. The fix: for nine text tools, the field separator's value (`cut -d`, `paste -d`, `sort -t`, `join -t`, `column -s`, `awk -F` and its variants) is still searched as text but no longer resolved as a path. It counts only for the bare program name with PATH unchanged, and only before `--`. Tests keep the file operands, `./cut`, a changed PATH, the words after `--` and `tar -C/` blocked.
  - The deferred decision on managed settings, a guard outside the agent's reach, and the Bash sandbox.

## AI involvement

Claude's live check while building PR 9 found the first gaps. Claude fixed them on `fix/REQ-002-guard-gaps`. The coordinating Claude session then ran its own everyday commands through the hook, which found the planted-code class, the live-checkout class and the false positives, and Claude fixed those in three further rounds. Claude's review of #94 found that SSH shapes were judged in every git word and asked for this record. Claude proposed the rule names, the `build/` worktree convention and the deferral of the stronger layer. Claude drafted this record. Whether it is accepted, and what the stronger layer should be, is your call at review.
