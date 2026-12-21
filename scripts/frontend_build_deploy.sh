#!/usr/bin/env bash
# Build the Vue frontend and publish it to DEPLOY_DIR (see lib/deploy_env.sh).
# Called by deploy.sh — can also be run standalone from the project root.
#
# - The pnpm build always runs as DEPLOY_USER (sudo -u only when that is another user),
#   so node_modules/.pnpm-store ownership never splits between CI and manual deploys.
# - If DEPLOY_DIR is $PROJECT_DIR/dist, the web server serves the build in place:
#   nothing is copied and no sudo is needed.
# - Otherwise dist/ is copied to DEPLOY_DIR and owned by DEPLOY_WEB_USER:DEPLOY_USER.
set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPTS_DIR="$PROJECT_DIR/scripts"
# shellcheck source=scripts/lib/deploy_env.sh
source "$SCRIPTS_DIR/lib/deploy_env.sh"

cd "$PROJECT_DIR"

echo -e "${YELLOW}Installing dependencies and building (as $DEPLOY_USER)...${NC}"
if build_as_other_user; then
  sudo -u "$DEPLOY_USER" "$SCRIPTS_DIR/frontend_pnpm_build.sh"
else
  "$SCRIPTS_DIR/frontend_pnpm_build.sh"
fi

if [ ! -f dist/index.html ]; then
  echo -e "${RED}Error: build produced no dist/index.html${NC}" >&2
  exit 1
fi

if deploy_in_place; then
  echo -e "${GREEN}Frontend served in place from $PROJECT_DIR/dist${NC}"
  exit 0
fi

echo -e "${YELLOW}Deploying to $DEPLOY_DIR...${NC}"

# Keep these commands literal: setup-ci-server.sh whitelists them in sudoers.
if [ -w "$(dirname "$DEPLOY_DIR")" ] || [ -w "$DEPLOY_DIR" ]; then
  mkdir -p "$DEPLOY_DIR"
  rm -rf "${DEPLOY_DIR:?}"/*
  cp -r dist/* "$DEPLOY_DIR/"
else
  sudo mkdir -p "$DEPLOY_DIR"
  sudo rm -rf "${DEPLOY_DIR:?}"/*
  sudo cp -r dist/* "$DEPLOY_DIR/"
fi

sudo chown -R "$DEPLOY_WEB_USER:$DEPLOY_USER" "$DEPLOY_DIR"

echo -e "${GREEN}Frontend deployed to $DEPLOY_DIR${NC}"
