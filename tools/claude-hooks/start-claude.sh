#!/bin/bash
#
# Start Claude Code as the coding agent (SD-8; REQ-007.2, REQ-012.2, REQ-012.3).
#
# Run it from your own terminal, never from inside Claude Code, with any of
# claude's own arguments:
#
#     tools/claude-hooks/start-claude.sh [claude's arguments]
#
# In order, it:
#   1. clears every UV_, AWS_, AZURE_ and ARM_ variable, and GH_TOKEN,
#      GITHUB_TOKEN and GH_CONFIG_DIR. It also clears the two GitHub Enterprise
#      token variables the guard lists, and VIRTUAL_ENV and CONDA_PREFIX, which
#      would point uv, and so the guard's hook, at another Python. It clears
#      SSH_AUTH_SOCK and SSH_AGENT_PID and sets GIT_SSH_COMMAND to /usr/bin/false,
#      so git in the session cannot reach GitHub over SSH with your key, even
#      through a command the guard lets pass;
#   2. reads the agent's Azure CLI folder from ~/.config/sre-lab-guard/identity.toml,
#      making the checks of sre_guard/identity_file.py on it: a regular file, yours,
#      mode 0600, at most 4 KiB, exactly the four keys, each value in its shape.
#      It stops if the file or the folder is missing, not yours, or open to others,
#      or if the file still holds the placeholder login. It exports the folder as
#      AZURE_CONFIG_DIR;
#   3. reads the machine user's token from your Keychain (service
#      sre-lab-coding-agent-github, account sre-lab-coding-agent) straight into
#      GH_TOKEN, and stops unless it is a personal access token (classic), which
#      starts "ghp_". The token is never printed, traced or written to a file;
#   4. moves to this checkout's root, checks that its settings start the guard and
#      switch no hook off, and replaces itself with claude.
#
# Each stop prints one line that starts "start-claude:" and names the fault, never
# a value from the identity file or the Keychain.
#
# bash 3.2 and macOS's own tools. The tests source this file and run its functions
# with stub commands; GNU stat also works, for the tests on Linux.

set +x
set -u

SC_KEYCHAIN_SERVICE="sre-lab-coding-agent-github"
SC_KEYCHAIN_ACCOUNT="sre-lab-coding-agent"
SC_PLACEHOLDER_LOGIN="pending-rollout-step-9"
SC_SECURITY="/usr/bin/security"
SC_MAX_IDENTITY_BYTES=4096
SC_MAX_PATH_LENGTH=4096
SC_GUARD_PATH="tools/claude-hooks/guard.py"

# Set by the functions below.
SC_AZURE_DIR=""
SC_TOKEN=""
SC_CLAUDE=""
SC_UID=""
SC_MODE=""

sc_stop() {
  printf 'start-claude: %s\n' "$1" >&2
  return 1
}

# Step 1. Clear the variables that pick a credential, a CLI folder or a Python, and
# give git no way to use your SSH key.
sc_clear_environment() {
  local name
  while IFS= read -r name; do
    case "$name" in
      UV_* | AWS_* | AZURE_* | ARM_* | GH_TOKEN | GITHUB_TOKEN | GH_CONFIG_DIR | \
        GH_ENTERPRISE_TOKEN | GITHUB_ENTERPRISE_TOKEN | VIRTUAL_ENV | CONDA_PREFIX | \
        SSH_AUTH_SOCK | SSH_AGENT_PID)
        unset "$name" 2> /dev/null || {
          sc_stop "cannot clear $name"
          return 1
        }
        ;;
    esac
  done < <(compgen -e)
  export GIT_SSH_COMMAND=/usr/bin/false 2> /dev/null || {
    sc_stop "cannot set GIT_SSH_COMMAND"
    return 1
  }
}

# Print "<owner uid> <mode>" of a path, not following a link. GNU stat first; on
# macOS it refuses -c, and BSD stat answers.
sc_file_facts() {
  stat -c '%u %a' -- "$1" 2> /dev/null || stat -f '%u %Mp%Lp' -- "$1" 2> /dev/null
}

# Set SC_UID and SC_MODE (four octal digits) for a path.
sc_owner_and_mode() {
  local facts
  facts="$(sc_file_facts "$1")" || return 1
  SC_UID="${facts%% *}"
  SC_MODE="${facts#* }"
  while [ "${#SC_MODE}" -lt 4 ]; do
    SC_MODE="0$SC_MODE"
  done
}

# Step 2a. Read and check the identity file; set SC_AZURE_DIR.
sc_read_identity_file() {
  local file="$1"
  local line key value size seen=" "
  local folder="" object="" tenant="" login=""
  local line_shape='^[[:space:]]*([A-Za-z]+)[[:space:]]*=[[:space:]]*"([^"\\]*)"[[:space:]]*(#.*)?$'
  local guid_shape='^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$'
  local login_shape='^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$'

  if [ -L "$file" ]; then
    sc_stop "the identity file is a symbolic link"
    return 1
  fi
  if [ ! -e "$file" ]; then
    sc_stop "the identity file is missing: write it as in the runbook's step 10"
    return 1
  fi
  if [ ! -f "$file" ]; then
    sc_stop "the identity file is not a regular file"
    return 1
  fi
  if ! sc_owner_and_mode "$file"; then
    sc_stop "the identity file cannot be read"
    return 1
  fi
  if [ "$SC_UID" != "$(id -u)" ]; then
    sc_stop "the identity file belongs to another user"
    return 1
  fi
  if [ "$SC_MODE" != "0600" ]; then
    sc_stop "the identity file's mode is not 0600"
    return 1
  fi
  if ! size="$(wc -c < "$file" 2> /dev/null)"; then
    sc_stop "the identity file cannot be read"
    return 1
  fi
  size="${size//[[:space:]]/}"
  if [ "$size" -gt "$SC_MAX_IDENTITY_BYTES" ]; then
    sc_stop "the identity file is larger than 4 KiB"
    return 1
  fi

  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      *[![:space:]]*) ;;
      *) continue ;;
    esac
    case "${line#"${line%%[![:space:]]*}"}" in
      '#'*) continue ;;
    esac
    if ! [[ $line =~ $line_shape ]]; then
      sc_stop 'the identity file holds a line that is not key = "value"'
      return 1
    fi
    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    case "$seen" in
      *" $key "*)
        sc_stop "the identity file gives $key twice"
        return 1
        ;;
    esac
    seen="$seen$key "
    case "$value" in
      *[[:cntrl:]]*)
        sc_stop "the identity file's $key holds a control character"
        return 1
        ;;
    esac
    case "$key" in
      azureConfigDir) folder="$value" ;;
      azureObjectId) object="$value" ;;
      azureTenantId) tenant="$value" ;;
      githubLogin) login="$value" ;;
      *)
        sc_stop "the identity file holds a key other than the four"
        return 1
        ;;
    esac
  done < "$file"

  for key in azureConfigDir azureObjectId azureTenantId githubLogin; do
    case "$seen" in
      *" $key "*) ;;
      *)
        sc_stop "the identity file does not hold exactly the four keys"
        return 1
        ;;
    esac
  done

  if [ "${folder#/}" = "$folder" ] || [ -z "${folder//\//}" ] ||
    [ "${#folder}" -gt "$SC_MAX_PATH_LENGTH" ]; then
    sc_stop "azureConfigDir is not an absolute folder path"
    return 1
  fi
  if ! [[ $object =~ $guid_shape ]]; then
    sc_stop "azureObjectId is not a GUID"
    return 1
  fi
  if ! [[ $tenant =~ $guid_shape ]]; then
    sc_stop "azureTenantId is not a GUID"
    return 1
  fi
  if [ "${#login}" -gt 39 ] || ! [[ $login =~ $login_shape ]]; then
    sc_stop "githubLogin is not a GitHub login"
    return 1
  fi
  if [ "$login" = "$SC_PLACEHOLDER_LOGIN" ]; then
    sc_stop "the identity file still holds the placeholder login: write the machine user's login first (runbook step 40)"
    return 1
  fi
  SC_AZURE_DIR="$folder"
}

# Step 2b. The agent's Azure CLI folder: a folder, yours, with nothing for others.
sc_check_agent_folder() {
  local folder="$1"
  if [ -L "$folder" ]; then
    sc_stop "the agent's Azure CLI folder is a symbolic link"
    return 1
  fi
  if [ ! -e "$folder" ]; then
    sc_stop "the agent's Azure CLI folder is missing: make it as in the runbook's step 9"
    return 1
  fi
  if [ ! -d "$folder" ]; then
    sc_stop "the agent's Azure CLI folder is not a folder"
    return 1
  fi
  if ! sc_owner_and_mode "$folder"; then
    sc_stop "the agent's Azure CLI folder cannot be read"
    return 1
  fi
  if [ "$SC_UID" != "$(id -u)" ]; then
    sc_stop "the agent's Azure CLI folder belongs to another user"
    return 1
  fi
  case "$SC_MODE" in
    ??00) ;;
    *)
      sc_stop "the agent's Azure CLI folder is open to others: chmod 700 it"
      return 1
      ;;
  esac
}

# Step 3. Read the machine user's token from the Keychain into SC_TOKEN. Nothing is
# printed: the command's output goes into the variable, its errors nowhere.
sc_read_token() {
  if ! SC_TOKEN="$("$SC_SECURITY" find-generic-password -a "$SC_KEYCHAIN_ACCOUNT" -s "$SC_KEYCHAIN_SERVICE" -w 2> /dev/null)"; then
    SC_TOKEN=""
    sc_stop "the Keychain holds no token under $SC_KEYCHAIN_SERVICE, or refused to give it: store it as in the runbook's step 39"
    return 1
  fi
  # A personal access token (classic), the one kind the design gives the machine user
  # (ADR-0025): "ghp_", then letters and digits. The length is not checked, since
  # GitHub does not fix it.
  case "$SC_TOKEN" in
    ghp_*[!A-Za-z0-9]* | ghp_) ;;
    ghp_*) return 0 ;;
  esac
  SC_TOKEN=""
  sc_stop "the Keychain entry $SC_KEYCHAIN_SERVICE does not hold a classic personal access token (ghp_...): store one as in the runbook's step 39"
  return 1
}

# Step 4a. Find claude on PATH, as a program, never a function or an alias.
sc_find_claude() {
  SC_CLAUDE="$(type -P claude)" || SC_CLAUDE=""
  if [ -z "$SC_CLAUDE" ]; then
    sc_stop "claude is not on PATH"
    return 1
  fi
}

# Step 4b. The checkout's settings start the guard, and no settings file turns hooks off.
sc_check_settings() {
  local root="$1"
  if [ ! -f "$root/.claude/settings.json" ] ||
    ! grep -F -q -- "$SC_GUARD_PATH" "$root/.claude/settings.json"; then
    sc_stop "this checkout's .claude/settings.json does not start the guard: install the settings first (runbook step 43)"
    return 1
  fi
  # Each file is named as you know it, never by its full path.
  sc_hooks_on "$root/.claude/settings.json" "this checkout's .claude/settings.json" &&
    sc_hooks_on "$root/.claude/settings.local.json" "this checkout's .claude/settings.local.json" &&
    sc_hooks_on "$HOME/.claude/settings.json" "your ~/.claude/settings.json"
}

# A settings file, if there is one, must not turn hooks off.
sc_hooks_on() {
  local file="$1" name="$2"
  if [ -f "$file" ] && grep -E -q 'disableAllHooks|allowManagedHooksOnly' "$file"; then
    sc_stop "a settings file turns hooks off: $name"
    return 1
  fi
}

# The checkout this script belongs to: two folders above it.
sc_checkout_root() {
  local here
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || return 1
  (cd "$here/../.." && pwd -P)
}

sc_main() {
  local root
  if [ -n "${CLAUDECODE:-}" ]; then
    sc_stop "this runs from your own terminal, not inside Claude Code"
    return 1
  fi
  sc_clear_environment || return 1
  sc_read_identity_file "$HOME/.config/sre-lab-guard/identity.toml" || return 1
  sc_check_agent_folder "$SC_AZURE_DIR" || return 1
  sc_find_claude || return 1
  root="$(sc_checkout_root)" || {
    sc_stop "cannot find this checkout's root"
    return 1
  }
  sc_check_settings "$root" || return 1
  cd "$root" || {
    sc_stop "cannot move to this checkout's root"
    return 1
  }
  sc_read_token || return 1
  export AZURE_CONFIG_DIR="$SC_AZURE_DIR"
  export GH_TOKEN="$SC_TOKEN"
  SC_TOKEN=""
  exec "$SC_CLAUDE" "$@"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  sc_main "$@" || exit 1
fi
