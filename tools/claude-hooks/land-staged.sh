#!/bin/bash
#
# Land the coding agent's staged copies of protected files (SD-13, W12; REQ-007.4).
#
# The agent cannot write a protected path, so it writes each new file under
# guardrail-staging/, at the path the file will have, and opens the pull request.
# You run this from your own terminal, in a checkout of that pull request's
# branch, with no other change in it:
#
#     tools/claude-hooks/land-staged.sh
#
# It copies each file under guardrail-staging/ to the same path from the
# repository's root, removes the staging folder, adds the result to Git's index
# and shows what changed. It does not commit or push: you read the change, then
# commit and push it yourself.
#
# It is your tool, never the agent's: it refuses to run inside Claude Code (when
# CLAUDECODE is set), since run from a session it would let the agent write the
# protected paths, guard-policy.toml among them.
#
# Before it copies anything, it checks every staged file, and refuses all of them
# when one fails:
#   - the branch is not main, and HEAD is a branch;
#   - nothing else in the checkout has changed;
#   - the staging folder is a folder, and holds at least one file;
#   - it holds only files and folders: no symbolic link or other kind of file;
#   - no path leaves the repository: no "..", no absolute path, and no symbolic
#     link or file on the way to the target;
#   - no file lands in a .git folder or in the staging folder itself, and none
#     replaces a folder.
#
# Run main's copy of this script, from your checkout of main, never the copy on
# the pull request's branch, which the pull request may have changed.
#
# Each stop prints one line that starts "land-staged:".
# bash 3.2 and macOS's own tools; GNU tools also work, for the tests on Linux.

set +x
set -u

LS_STAGING="guardrail-staging"

ls_stop() {
  printf 'land-staged: %s\n' "$1" >&2
  return 1
}

ls_lower() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

# A staged file's path, relative to the staging folder, must stay in the repository.
ls_check_relative() {
  local relative="$1"
  local first
  case "$relative" in
    '')
      ls_stop "a staged file has an empty path"
      return 1
      ;;
    /*)
      ls_stop "a staged path is absolute: $relative"
      return 1
      ;;
  esac
  case "/$relative/" in
    */../* | */./* | *//*)
      ls_stop "a staged path leaves its folder: $relative"
      return 1
      ;;
  esac
  case "/$(ls_lower "$relative")/" in
    */.git/*)
      ls_stop "a staged file would land in a .git folder: $relative"
      return 1
      ;;
  esac
  first="$(ls_lower "${relative%%/*}")"
  if [ "$first" = "$LS_STAGING" ]; then
    ls_stop "a staged file would land in the staging folder: $relative"
    return 1
  fi
}

# No folder on the way to the target may be a link or a file, and the target may
# be neither a link nor a folder.
ls_check_target() {
  local relative="$1"
  local walked="" part rest="$relative"
  while [ "${rest#*/}" != "$rest" ]; do
    part="${rest%%/*}"
    rest="${rest#*/}"
    walked="${walked:+$walked/}$part"
    if [ -L "$walked" ]; then
      ls_stop "a symbolic link stands on the way to $relative"
      return 1
    fi
    if [ -e "$walked" ] && [ ! -d "$walked" ]; then
      ls_stop "a file stands where a folder must be for $relative"
      return 1
    fi
  done
  if [ -L "$relative" ]; then
    ls_stop "the target is a symbolic link: $relative"
    return 1
  fi
  if [ -d "$relative" ]; then
    ls_stop "the target is a folder: $relative"
    return 1
  fi
}

ls_check_repository() {
  local branch
  if ! branch="$(git symbolic-ref --quiet --short HEAD)"; then
    ls_stop "HEAD is not on a branch: check out the pull request's branch"
    return 1
  fi
  if [ "$branch" = "main" ]; then
    ls_stop "this is main: check out the pull request's branch"
    return 1
  fi
  if [ -n "$(git status --porcelain --untracked-files=all)" ]; then
    ls_stop "the checkout has changes of its own: commit or remove them first"
    return 1
  fi
  if [ -L "$LS_STAGING" ]; then
    ls_stop "$LS_STAGING is a symbolic link"
    return 1
  fi
  if [ ! -e "$LS_STAGING" ]; then
    ls_stop "nothing staged: there is no $LS_STAGING/ folder"
    return 1
  fi
  if [ ! -d "$LS_STAGING" ]; then
    ls_stop "$LS_STAGING is not a folder"
    return 1
  fi
}

# Fill LS_FILES with every staged file's path relative to the staging folder,
# after checking each one.
ls_collect() {
  local path relative odd
  LS_FILES=()
  odd="$(find "$LS_STAGING" ! -type f ! -type d -print -quit)"
  if [ -n "$odd" ]; then
    ls_stop "the staging folder holds something other than files and folders: $odd"
    return 1
  fi
  while IFS= read -r -d '' path; do
    relative="${path#"$LS_STAGING"/}"
    ls_check_relative "$relative" || return 1
    ls_check_target "$relative" || return 1
    LS_FILES+=("$relative")
  done < <(find "$LS_STAGING" -type f -print0)
  if [ "${#LS_FILES[@]}" -eq 0 ]; then
    ls_stop "nothing staged: $LS_STAGING/ holds no file"
    return 1
  fi
}

ls_land() {
  local relative
  for relative in "${LS_FILES[@]}"; do
    case "$relative" in
      */*) mkdir -p -- "${relative%/*}" || return 1 ;;
    esac
    cp -- "$LS_STAGING/$relative" "$relative" || return 1
  done
  rm -rf -- "$LS_STAGING" || return 1
  git add -A -- . || return 1
}

ls_main() {
  local root
  if [ -n "${CLAUDECODE:-}" ]; then
    ls_stop "this runs from your own terminal, not inside Claude Code"
    return 1
  fi
  if [ "$#" -ne 0 ]; then
    ls_stop "it takes no arguments"
    return 1
  fi
  if ! root="$(git rev-parse --show-toplevel 2> /dev/null)"; then
    ls_stop "this is not inside a Git checkout"
    return 1
  fi
  cd "$root" || return 1
  ls_check_repository || return 1
  ls_collect || return 1
  if ! ls_land; then
    ls_stop "copying failed part way: git status shows what changed"
    return 1
  fi
  printf 'land-staged: landed %s file(s); nothing is committed. The change, as Git has it:\n' "${#LS_FILES[@]}"
  git status --short
  printf 'land-staged: read it with git diff --cached, then commit and push it yourself.\n'
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  ls_main "$@" || exit 1
fi
