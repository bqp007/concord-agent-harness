#!/usr/bin/env bash
# Copy the dispatcher's files into DEST for a suite: concord.py, wt.py, every *.md and *.conf and repo-notes/, then
# the package folder concordlib/ when it exists, then each NAME given (a file name or a glob within the concord
# folder, such as govern.py or '*.sb'), last, so a missing NAME leaves the rest of the copy whole. With --only, just
# the package and the NAMEs. Modes are kept; a failed copy fails the script. Each suite calls it before it sources
# lib.sh, whose last line acts on the copied executors.conf.
# Usage: bash concord/tests/copy_concord.sh DEST [--only] [NAME...]
set -eu
SRC=$(cd "$(dirname "$0")/.." && pwd)
DEST=${1:?usage: copy_concord.sh DEST [--only] [NAME...]}
shift
ONLY=0
if [ "${1:-}" = --only ]; then ONLY=1; shift; fi
mkdir -p "$DEST"
if [ "$ONLY" = 0 ]; then
  cp -p "$SRC"/concord.py "$SRC"/wt.py "$SRC"/*.md "$SRC"/*.conf "$DEST/"
  cp -Rp "$SRC/repo-notes" "$DEST/"
fi
if [ -d "$SRC/concordlib" ]; then cp -Rp "$SRC/concordlib" "$DEST/"; fi
for name in "$@"; do cp -p "$SRC"/$name "$DEST/"; done   # unquoted: a NAME may be a glob
