#!/usr/bin/env bash
# G-guard (clean-flow reorg): every `-m netra.MODULE` command shown in the docs must
# actually import. Catches stale module paths after a move/rename/delete — the exact
# class of bug the §9.6 adversary found (CLAUDE.md pointed at moved netra.scorecard etc.).
#
# Run: ops/lint-doc-commands.sh   (exit 1 on any doc command that won't import)
# Wire into pre-commit / CI to keep docs honest after future reorgs.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"

# Docs that carry runnable commands. Skip docs/archive/ (historical, allowed to be stale).
DOCS=(CLAUDE.md README.md)
fail=0

for doc in "${DOCS[@]}"; do
  [ -f "$doc" ] || continue
  # Extract every `-m netra.<dotted.module>` token, dedupe.
  while read -r mod; do
    [ -z "$mod" ] && continue
    if ! "$PY" -c "import importlib,sys; importlib.import_module('$mod')" 2>/dev/null; then
      echo "STALE: $doc references '-m $mod' but it does not import (moved/renamed/deleted?)"
      fail=1
    fi
  done < <(grep -rhoE "\-m netra\.[a-z_.]+" "$doc" | sed 's/-m //' | sort -u)
done

if [ "$fail" -eq 0 ]; then
  echo "OK: all -m netra.* commands in ${DOCS[*]} import cleanly."
fi
exit "$fail"
