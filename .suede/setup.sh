#!/bin/sh
# Prepares a clean runner for suede-ci, ubuntu-latest on GitHub or almalinux10 on
# Tangled: Node 22, the oldest major version this package supports, the pnpm that
# package.json#packageManager names, and the locked dependencies.
set -eu

# The Python tests make keys, and almalinux10 comes without ssh-keygen and openssl.
command -v ssh-keygen || sudo -n dnf install -y -q openssh-clients
command -v openssl || sudo -n dnf install -y -q openssl

# tsdown needs 22.18 or later.
NODE_VERSION=22.24.0
PNPM_VERSION=10.6.0

node="node-v${NODE_VERSION}-linux-x64"
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/${node}.tar.xz" | tar -xJ -C "$RUNNER_TEMP"
echo "$RUNNER_TEMP/$node/bin" >> "$GITHUB_PATH"
PATH="$RUNNER_TEMP/$node/bin:$PATH"

prefix="$RUNNER_TEMP/pnpm"
npm install --global --prefix "$prefix" "pnpm@${PNPM_VERSION}"
echo "$prefix/bin" >> "$GITHUB_PATH"
PATH="$prefix/bin:$PATH"

pnpm install --frozen-lockfile

node --version
pnpm --version
