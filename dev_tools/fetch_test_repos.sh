#!/usr/bin/env bash
# Fetch the two development repositories into .factory/repos (ignored by git).
#
# Each is checked out at a pinned commit so that every run of the engine against
# them starts from the same code. The commits were the heads of their main
# branches on 28 November 2026. See docs/DESIGN.md, "Development repositories".

set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
dest="$root/.factory/repos"
mkdir -p "$dest"

fetch() {
  local name="$1" url="$2" commit="$3"
  if [ ! -d "$dest/$name/.git" ]; then
    git clone --quiet "$url" "$dest/$name"
  fi
  git -C "$dest/$name" fetch --quiet origin
  git -C "$dest/$name" -c advice.detachedHead=false checkout --quiet --detach "$commit"
  echo "$name at $(git -C "$dest/$name" rev-parse --short HEAD) in $dest/$name"
}

fetch itsdangerous https://github.com/pallets/itsdangerous.git 672971d66a2ef9f85151e53283113f33d642dabd
fetch click        https://github.com/pallets/click.git        08b803cf32ceb2ae6a772c62d5da42757a897d44
