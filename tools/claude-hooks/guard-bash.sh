#!/usr/bin/env bash
# Claude Code PreToolUse hook for the Bash tool.
# Blocks commands that only a human may run in this project (applies, cloud
# and cluster writes, deletes, merges, force-pushes).
# Contract: exit 2 blocks the tool call and shows stderr to Claude; exit 0 lets it run.
# Each block is appended to docs/evidence/hook-audit.jsonl with the rule name only.
# The rule name is made of words fixed in this file (the tool and, where the
# verb comes from a closed list, the verb), so no argument or secret reaches
# the log.
# Written for macOS bash 3.2 and BSD grep as well as Linux.
#
# What this is: a seatbelt. It reads the command's text, so it stops the
# ordinary forms of a forbidden command, and a determined caller can still get
# past it (a variable, a script, an encoded string). The control that matters is
# that Claude works with read-only credentials. See README.md in this folder.
#
# How it reads a command:
#   1. The text is lower-cased and its quotes and backslashes are dropped, so
#      "kubectl" delete and --method PUT read like their plain forms.
#   2. It is cut into segments at ; | && || $( ` a trailing & , line ends and
#      where a comment starts, so one segment is roughly one simple command. A
#      line that ends in a backslash continues on the next.
#   3. A segment is blocked when it holds a guarded tool as a word and, later in
#      the same segment, one of that tool's write verbs as a whole word. Flags
#      between the two do not hide the verb ("terraform -chdir=x apply",
#      "kubectl -n demo delete").
#   4. A kubectl or helm dry run is let through only when --dry-run is in the
#      same segment as the verb.
# It fails closed: text that merely mentions a forbidden command (a commit
# message, a heredoc) is blocked too, and so is any command when the hook's own
# text handling fails. Put such text in a file and pass the file.
set -u
export LC_ALL=C

input="$(cat)"
root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
log="$root/docs/evidence/hook-audit.jsonl"

block() { # rule
  mkdir -p "$(dirname "$log")"
  printf '{"ts":"%s","event":"blocked","rule":"%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" >> "$log"
  echo "Blocked by project guardrail: '$1' must be run by a human, not by Claude. See CLAUDE.md, Safety rules." >&2
  exit 2
}

# Check only the command field of the hook input, so a description that merely
# mentions "terraform apply" doesn't block a plan. Fall back to the whole input.
command_field="$(printf '%s' "$input" | grep -Eo '"command"[[:space:]]*:[[:space:]]*"([^"\\]|\\.)*"' | head -n 1)"
[ -n "$command_field" ] || command_field="$input"

# Lines: JSON escapes undone (a backslash before a line end joins the lines),
# lower case, no quotes or backslashes.
lines="$(printf '%s' "$command_field" |
  sed -e 's/\\\\\\[nr]/ /g' -e 's/\\\\//g' -e 's/\\[nr]/;;/g' -e 's/\\t/ /g')" || block "guard error"
lines="$(printf '%s' "$lines" | sed -e 's/;;/\
/g' | tr '[:upper:]' '[:lower:]' | tr -d "\"'\\\\")" || block "guard error"

# Segments: the lines cut again at the shell's separators.
# shellcheck disable=SC2016  # the sed scripts match a literal "$(" and backtick
segments="$(printf '%s' "$lines" |
  sed -e 's/&&/;/g' -e 's/||/;/g' -e 's/|/;/g' -e 's/`/;/g' -e 's/\$(/;/g' \
      -e 's/&[[:space:]]/;/g' -e 's/&$/;/g' -e 's/[[:space:]]#/;/g')" || block "guard error"
segments="$(printf '%s' "$segments" | tr ';' '\n')" || block "guard error"

# A tool counts when it stands as a word: at the start, or after anything that
# is not part of a name (so "/usr/bin/terraform" and "tools/tf.sh" count, and
# "terraform.yml" does not, because a space must follow).
B='(^|[^[:alnum:]_.-])'
# Any number of whole tokens between the tool and its verb.
G='[[:space:]]+([^[:space:]]+[[:space:]]+)*'
# The same, but no flags: az puts its command words before any flag, so a
# flag's value ("--query reset-x", "-n create-lab") is never read as a verb.
N='[[:space:]]+([^-[:space:]][^[:space:]]*[[:space:]]+)*'
# The verb is a whole token: it ends at a space, a closing bracket, a
# redirection or the end. "apply.tfplan" and "patch.yaml" are not verbs.
E='([[:space:])}<>]|$)'

scopes=()
names=()
rules=()
add() { scopes+=("$1"); names+=("$2"); rules+=("$3"); }

tf_verbs='(apply|destroy|import|refresh|taint|untaint|test|force-unlock|state[[:space:]]+(rm|mv|push|replace-provider)|workspace[[:space:]]+(new|delete))'
add seg "terraform" "${B}terraform${G}${tf_verbs}${E}"
add seg "tofu" "${B}tofu${G}${tf_verbs}${E}"
add seg "tf.sh" "${B}tf\\.sh${G}${tf_verbs}${E}"
add seg "kubectl" "${B}kubectl${G}(apply|create|delete|replace|patch|edit|scale|autoscale|drain|cordon|uncordon|taint|label|annotate|set|expose|run|exec|cp|debug|certificate[[:space:]]+(approve|deny)|rollout[[:space:]]+(restart|undo|pause|resume))${E}"
add seg "helm" "${B}helm${G}(install|upgrade|uninstall|delete|rollback|test|push)${E}"
add seg "git push --force" "${B}git${G}push${G}(--force[^[:space:]]*|--mirror|-[[:alnum:]]*f[[:alnum:]]*|\\+[^[:space:]]+)${E}"
add seg "git push --delete" "${B}git${G}push${G}(--delete|-[[:alnum:]]*d[[:alnum:]]*|:[^[:space:]]+)${E}"
add seg "git push main" "${B}git${G}push${G}([^[:space:]]*:)?(refs/heads/)?main${E}"
add seg "git reset --hard" "${B}git${G}reset${G}--hard${E}"
add seg "rm" "${B}rm${G}(/|/\\*|~|~/|\\\$home/?|\\\$\\{home\\}/?)${E}"
add seg "aws" "${B}aws${G}((create|update|put|delete|remove|terminate|stop|start|reboot|modify|attach|detach|associate|disassociate|run|publish|send|tag|untag)-[[:alnum:]-]+|invoke|rb|rm|mv)${E}"
add seg "az" "${B}az${N}((create|update|set|delete|purge|add|remove|enable|disable)(-[[:alnum:]-]+)?|start|stop|restart|deallocate|redeploy|reimage|resize|invoke|invoke-action|login|logout|register|unregister|upgrade|scale|import|restore|recover|assign|approve|reject|grant|revoke|failover|move|tag|cancel|attach|detach|renew|deploy|build|up|upload|upload-batch|copy|sync|get-credentials|(rotate|reset|regenerate)[[:alnum:]-]*)${E}"
add seg "gh pr merge" "${B}gh${G}pr${G}merge${E}"
add seg "gh" "${B}gh${G}(repo[[:space:]]+(delete|archive|rename|edit)|ruleset[[:space:]]+delete|release[[:space:]]+delete|secret[[:space:]]+(set|delete)|variable[[:space:]]+(set|delete)|workflow[[:space:]]+(run|enable|disable)|--delete-branch|--approve)${E}"
# These two are read against the whole line: a URL in the command may hold a
# separator ("?a=1&b=2") in front of the method.
method='(put|patch|delete)'
add line "az rest" "${B}az${G}rest${G}(--method|-m)[[:space:]=]+${method}${E}"
add line "gh api" "${B}gh${G}api${G}(-x|--method)[[:space:]=]*${method}${E}"

rule=""
scan() { # scope text
  local scope="$1" text="$2" all="" i hits rc segment match name
  i=0
  while [ "$i" -lt "${#rules[@]}" ]; do
    if [ "${scopes[$i]}" = "$scope" ]; then
      if [ -z "$all" ]; then all="${rules[$i]}"; else all="$all|${rules[$i]}"; fi
    fi
    i=$((i + 1))
  done
  # One pass over the text; the usual command matches nothing and ends here.
  hits="$(printf '%s\n' "$text" | grep -E -- "$all")"
  rc=$?
  [ "$rc" -le 1 ] || block "guard error"
  [ -n "$hits" ] || return 0
  while IFS= read -r segment; do
    [ -n "$segment" ] || continue
    i=0
    while [ "$i" -lt "${#rules[@]}" ]; do
      if [ "${scopes[$i]}" = "$scope" ]; then
        match="$(printf '%s' "$segment" | grep -Eo -- "${rules[$i]}" | head -n 1)"
        if [ -n "$match" ]; then
          name="${names[$i]}"
          case "$name" in
            kubectl|helm)
              # Dry runs change nothing, but only when the flag is on this command.
              if printf '%s' "$segment" | grep -Eq -- "[[:space:]]--dry-run(=client|=server)?${E}"; then
                i=$((i + 1))
                continue
              fi
              ;;
          esac
          case "$name" in
            kubectl)
              # "kubectl auth can-i delete pods" asks a question and changes nothing.
              if printf '%s' "$segment" | grep -Eq -- "${B}kubectl${G}auth[[:space:]]+can-i${E}"; then
                i=$((i + 1))
                continue
              fi
              ;;
          esac
          case "$name" in
            terraform|tofu|tf.sh|kubectl|helm)
              # These rules end in a word from a closed list, so the last word
              # of the match is that verb and never an argument. The az and
              # aws rules accept open-ended verbs, so they log the tool only.
              rule="$name $(printf '%s' "$match" | sed -E 's/[^[:alnum:]-]+$//' | awk '{print $NF}' | tr -cd 'a-z-')"
              ;;
            *)
              rule="$name"
              ;;
          esac
          return 0
        fi
      fi
      i=$((i + 1))
    done
  done <<EOF
$hits
EOF
  return 0
}

scan seg "$segments"
[ -n "$rule" ] || scan line "$lines"
[ -n "$rule" ] || exit 0
block "$rule"
