# shellcheck shell=bash
# shellcheck disable=SC2034 # globals are outputs read by the sourcing scripts
# Agent-agnostic helpers shared by sbx-<agent>-new scripts: source it, do not run it.
#
# Expects SCRIPT_DIR to be set by the caller (directory of this repo).

# Resolve SBX_KITS_DIR (absolute, since env files may live in different directories)
sbx_resolve_kits_dir() {
  if [ -z "${SBX_KITS_DIR:-}" ]; then
    if [ -d "./sbx-kits-contrib" ]; then
      SBX_KITS_DIR=./sbx-kits-contrib
    else
      SBX_KITS_DIR="$SCRIPT_DIR"/sbx-kits-contrib
    fi
  fi
  SBX_KITS_DIR=$(readlink -f "$SBX_KITS_DIR")
}

# Fill the ENV_FILES array: shared './sbxenv.yaml' (copied in current dir if
# missing) then the agent overlay ('./sbxenv.<agent>.yaml' if any, else the template one)
sbx_resolve_env_files() {
  local agent=$1

  if ! [ -f "./sbxenv.yaml" ]; then
    echo "Copying 'sbxenv.yaml' template in $PWD" >&2
    cp "$SCRIPT_DIR"/sbxenv.yaml .
  fi

  # Legacy single-file layout (agent declared in shared file)
  if grep -qE '^agent:' ./sbxenv.yaml; then
    if [ "$agent" = opencode ]; then
      echo "<!> legacy single-file '$PWD/sbxenv.yaml' (declares 'agent:'), using it alone;" \
        "replace it with '$SCRIPT_DIR/sbxenv.yaml' to share it between agents" >&2
      ENV_FILES=(./sbxenv.yaml)
      return 0
    fi
    echo "legacy single-file '$PWD/sbxenv.yaml' declares 'agent:', replace it with '$SCRIPT_DIR/sbxenv.yaml'" >&2
    return 1
  fi

  local overlay="./sbxenv.$agent.yaml"
  [ -f "$overlay" ] || overlay="$SCRIPT_DIR/sbxenv.$agent.yaml"
  ENV_FILES=(./sbxenv.yaml "$overlay")
}

sbx_run_quietly() {
  local output
  if output=$("$@" 2>&1); then
    return 0
  else
    local status=$?
    echo "$output" >&2
    return "$status"
  fi
}

# From the push remote, resolve forge identity and the SSH keys to forward.
# Sets: gh_user, glab_host, glab_ssh_server_key, glab_ssh_host,
# glab_container_registry_domains, git_name, git_email, git_signing_key,
# needed_keys_full, forge_user
sbx_resolve_forge_identity() {
  local remote
  remote=$(git remote get-url --push "${REMOTE_NAME:-origin}" || true)

  if [[ "$remote" =~ ^(ssh://)?git@github.com: ]]; then
    # GitHub config
    if [ -z "${GH_AGENT+x}" ]; then
      echo "GH_AGENT undefined whereas $PWD remote is '$remote'" >&2
      return 1
    fi
    # <!> no need of 'user:email' scope on token
    local gh_token gh_user_info
    gh_token=$(gh auth token -u "$GH_AGENT")
    gh_user_info=$(GH_TOKEN="$gh_token" gh api user --jq '{id, login, name, email}')
    gh_user=$(jq -r .login <<<"$gh_user_info")
    git_name=$(jq -r '.name // .login' <<<"$gh_user_info")
    git_email=$(jq -r '.email // "\(.id)+\(.login)@users.noreply.github.com"' <<<"$gh_user_info")

    needed_keys_full=$(GH_TOKEN="$gh_token" "$SCRIPT_DIR"/get_ssh_keys.sh github)
    forge_user="$gh_user@github.com"

  elif [[ "$remote" =~ ^(ssh://)?git@([^:]+): ]]; then
    # Gitlab config
    glab_host=${BASH_REMATCH[2]}
    sbx_run_quietly glab auth status --hostname "$glab_host"

    local glab_user_info glab_user
    glab_user_info=$(GITLAB_HOST="$glab_host" glab api user | jq '{username, name, commit_email}')
    glab_user=$(jq -r .username <<<"$glab_user_info")
    git_name=$(jq -r '.name // .username' <<<"$glab_user_info")
    git_email=$(jq -r .commit_email <<<"$glab_user_info")

    glab_ssh_server_key=$(glab config get --host "$glab_host" ssh_server_key) # custom field
    glab_ssh_host=$(glab config get --host "$glab_host" ssh_host)
    glab_container_registry_domains=$(glab config get --host "$glab_host" container_registry_domains)

    needed_keys_full=$(GITLAB_HOST="$glab_host" "$SCRIPT_DIR"/get_ssh_keys.sh gitlab)
    forge_user="$glab_user@$glab_host"

  else
    echo "unsupported remote '$remote' for $PWD" >&2
    return 1
  fi

  git_signing_key=$(cat <<<"$needed_keys_full" | { grep -F 'signing+' || echo ''; } | cut -d' ' -f-2)
  if [ -z "$git_signing_key" ]; then
    echo "<!> no matching signing key found for $forge_user" >&2
  fi
}

# Fill the ENV_ARGS array with agent-agnostic args (call after sbx_resolve_forge_identity)
sbx_common_env_args() {
  ENV_ARGS=(
    --env-arg kitsDir="$SBX_KITS_DIR"
    --env-arg ghUser="${gh_user:-}"
    --env-arg glabHost="${glab_host:-gitlab.com}"
    --env-arg glabHostKey="${glab_ssh_server_key:-}"
    --env-arg glabSshHost="${glab_ssh_host:-}"
    --env-arg glabContainerRegistryDomains="${glab_container_registry_domains:-}"
    --env-arg gitName="$git_name"
    --env-arg gitEmail="$git_email"
    --env-arg gitSshSigningKey="$git_signing_key"
  )
}

# Find a live filtered SSH agent socket in <ssh_dir>, print it (empty if none)
sbx_find_ssh_agent_socket() {
  local ssh_dir=$1 sock rc
  sock=$(find "$ssh_dir/" -name 'agent.*' -type s -print -quit 2>/dev/null || true) # at most 1
  [ -n "$sock" ] || return 0
  # ssh-add -l: 0 = keys, 1 = no keys, 2 = cannot connect
  SSH_AUTH_SOCK="$sock" ssh-add -l >/dev/null 2>&1 && rc=0 || rc=$?
  if [ "$rc" -le 1 ]; then echo "$sock"; fi
}

# Start a filtered SSH agent (only keys from needed_keys_full) with its socket
# in <ssh_dir> (recreated), print the socket path
sbx_start_ssh_agent_filter() {
  local ssh_dir=$1 key sock
  local -a needed_keys ssh_agent_filter_args=()
  mapfile -t needed_keys < <(echo "$needed_keys_full" | awk 'NF{print $2}')
  for key in "${needed_keys[@]}"; do ssh_agent_filter_args+=(-k "$key"); done

  # no way to control output socket, so we have to change working directory
  rm -rf "$ssh_dir" && mkdir -m 0700 "$ssh_dir"
  sock=$(cd "$ssh_dir" && ssh-agent-filter "${ssh_agent_filter_args[@]}" | sed -nE "s/^SSH_AUTH_SOCK='([^']+)';.+/\1/p")
  echo "$sock"
}

# Print argument names declared under top-level 'args:' in the ENV_FILES
# (expects the 2-space indentation of the templates)
sbx_declared_args() {
  awk '
    /^[^[:space:]#]/ { in_args = ($0 ~ /^args:/); next }
    in_args && match($0, /^  [A-Za-z0-9_]+:/) { print substr($0, 3, RLENGTH - 3) }
  ' "${ENV_FILES[@]}" | sort -u
}

# Filter "--env-arg name=value" pairs of the given args down to the ones the
# ENV_FILES declare (sbx rejects undeclared ones, e.g. GitLab args when GitLab
# kits are commented out); result in the FILTERED_ENV_ARGS array
sbx_filter_declared_env_args() {
  local declared name
  declared=$(sbx_declared_args)
  FILTERED_ENV_ARGS=()
  while [ $# -gt 0 ]; do
    if [ "$1" = --env-arg ] && [ $# -ge 2 ]; then
      name=${2%%=*}
      if grep -qxF "$name" <<<"$declared"; then
        FILTERED_ENV_ARGS+=("$1" "$2")
      fi
      shift 2
    else
      FILTERED_ENV_ARGS+=("$1")
      shift
    fi
  done
}
