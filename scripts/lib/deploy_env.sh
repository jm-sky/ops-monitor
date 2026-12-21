#!/usr/bin/env bash
# Shared deploy configuration for deploy.sh, frontend_build_deploy.sh, frontend_pnpm_build.sh.
# Requires PROJECT_DIR to be set before sourcing.
#
# Every value comes from the environment, then .env, then a default that works without
# configuration. Nothing here is specific to one server:
#   DEPLOY_USER       OS user that runs the pnpm build (owns node_modules/ and dist/).
#                     Default: `deploy` if that user exists, else the current user.
#   DEPLOY_WEB_USER   Web server user that owns DEPLOY_DIR when it is a separate copy.
#                     Default: caddy. Unused when dist/ is served in place.
#   DEPLOY_DIR        Directory the web server serves. Default: /var/www/ops-monitor/dist.
#                     When it resolves to $PROJECT_DIR/dist, the build is served in place
#                     and no copy (or sudo) is needed.
#   DEPLOY_BRANCH     Branch deploy.sh fast-forwards to. Default: main.
#   DEPLOY_NVM_DIR    nvm install to load when pnpm is not on PATH.
#   DEPLOY_PNPM_HOME  pnpm install to add to PATH when pnpm is not on PATH.
#                     Both default to the build user's home, then to the home of the
#                     project directory's owner.

: "${PROJECT_DIR:?PROJECT_DIR must be set before sourcing deploy_env.sh}"

# Read a single key from .env without sourcing it (values may contain shell chars).
env_value() {
  local line
  line="$(grep -E "^$1=" "$PROJECT_DIR/.env" 2>/dev/null | tail -n1 || true)"
  line="${line#*=}"
  line="${line%\"}"; line="${line#\"}"
  line="${line%\'}"; line="${line#\'}"
  printf '%s' "$line"
}

# Environment first, then .env, then the given default.
config_value() {
  local key="$1" default="${2:-}" value
  value="${!key:-}"
  [ -n "$value" ] || value="$(env_value "$key")"
  printf '%s' "${value:-$default}"
}

default_deploy_user() {
  if id -u deploy >/dev/null 2>&1; then
    echo deploy
  else
    id -un
  fi
}

DEPLOY_USER="$(config_value DEPLOY_USER "$(default_deploy_user)")"
DEPLOY_WEB_USER="$(config_value DEPLOY_WEB_USER caddy)"
DEPLOY_DIR="$(config_value DEPLOY_DIR /var/www/ops-monitor/dist)"
DEPLOY_BRANCH="$(config_value DEPLOY_BRANCH main)"

# True when the web server serves $PROJECT_DIR/dist itself (no copy step).
deploy_in_place() {
  local served built
  served="$(realpath -m "$DEPLOY_DIR")"
  built="$(realpath -m "$PROJECT_DIR/dist")"
  [ "$served" = "$built" ]
}

# True when the build runs as another user (needs sudo -u).
build_as_other_user() {
  [ "$(id -un)" != "$DEPLOY_USER" ]
}

# Put pnpm (and node) on PATH. Returns non-zero if pnpm is still missing.
setup_toolchain() {
  command -v pnpm >/dev/null 2>&1 && return 0

  local homes=("$HOME") owner owner_home home
  owner="$(stat -c %U "$PROJECT_DIR" 2>/dev/null || true)"
  owner_home="$(getent passwd "$owner" 2>/dev/null | cut -d: -f6 || true)"
  [ -n "$owner_home" ] && [ "$owner_home" != "$HOME" ] && homes+=("$owner_home")

  local nvm_dir pnpm_home
  nvm_dir="$(config_value DEPLOY_NVM_DIR)"
  pnpm_home="$(config_value DEPLOY_PNPM_HOME)"
  for home in "${homes[@]}"; do
    [ -z "$nvm_dir" ] && [ -s "$home/.nvm/nvm.sh" ] && nvm_dir="$home/.nvm"
    [ -z "$pnpm_home" ] && [ -d "$home/.local/share/pnpm" ] && pnpm_home="$home/.local/share/pnpm"
  done

  if [ -n "$nvm_dir" ] && [ -s "$nvm_dir/nvm.sh" ]; then
    export NVM_DIR="$nvm_dir"
    # shellcheck source=/dev/null
    . "$NVM_DIR/nvm.sh"
  fi
  if [ -n "$pnpm_home" ]; then
    export PNPM_HOME="$pnpm_home"
    export PATH="$PNPM_HOME/bin:$PNPM_HOME:$PATH"
  fi

  command -v pnpm >/dev/null 2>&1
}
