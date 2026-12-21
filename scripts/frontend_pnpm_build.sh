#!/usr/bin/env bash
# Installs frontend deps and builds into dist/. Runs as DEPLOY_USER (see lib/deploy_env.sh),
# directly or via `sudo -u $DEPLOY_USER` from frontend_build_deploy.sh, so
# node_modules/.pnpm-store never end up split between users. pnpm's shared store
# objects are immutable and owned by whoever wrote them first; a different user can
# read/link them via a shared group but cannot chmod them (EPERM).
#
# The current dist/ stays untouched until the new build has succeeded: the build goes
# to a staging dir and is swapped in with two renames. A failed build (missing pnpm,
# type errors, OOM) leaves the served site as it was.
#
# Usage: scripts/frontend_pnpm_build.sh   (no arguments: sudoers may allow it only bare)
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/deploy_env.sh
source "$PROJECT_DIR/scripts/lib/deploy_env.sh"

cd "$PROJECT_DIR"

if ! setup_toolchain; then
  echo "Error: pnpm not found for user $(id -un) (PATH, \$HOME, project owner's home)." >&2
  echo "Set DEPLOY_NVM_DIR / DEPLOY_PNPM_HOME in .env, or DEPLOY_USER to a user that has pnpm." >&2
  exit 1
fi

# Drop node_modules / project store if any file is not owned by this user.
# pnpm hardlinks from the store and chmod fails (EPERM) on another user's objects.
ensure_clean_tree() {
  local path="$1"
  if [ -e "$path" ] && find "$path" -xdev ! -user "$(id -u)" -print -quit 2>/dev/null | grep -q .; then
    echo "Removing $path (not fully owned by $(id -un); prevents pnpm EPERM on chmod)"
    rm -rf "$path"
  fi
}
ensure_clean_tree node_modules
ensure_clean_tree .pnpm-store

STAGING_DIR=".dist-build"
rm -rf "$STAGING_DIR" dist.old
trap 'rm -rf "$PROJECT_DIR/$STAGING_DIR"' EXIT

# Cap Node heap below typical free RAM on small VPSes (no swap).
# Run type-check and vite sequentially — `pnpm build` uses run-p and doubles peak RSS (OOM / exit 137).
export NODE_OPTIONS="--max-old-space-size=2048"

CI=true pnpm install --frozen-lockfile
pnpm type-check
BUILD_OUT_DIR="$STAGING_DIR" pnpm build-only

# Static files are public; make sure the web server can read them whatever the umask.
chmod -R a+rX "$STAGING_DIR"

if [ -d dist ]; then
  mv dist dist.old
fi
mv "$STAGING_DIR" dist
rm -rf dist.old
