#!/usr/bin/env bash
# SYNDICATE gates: tests and lint. Green before and after every change (AGENTS.md §3).
set -u
PY=".venv/bin/python"; [ -x "$PY" ] || PY="python3"
RUFF=".venv/bin/ruff"; [ -x "$RUFF" ] || RUFF="ruff"
fail=0
step() { local name="$1"; shift; if "$@"; then echo "PASS  $name"; else echo "FAIL  $name"; fail=1; fi; }
step "pytest" "$PY" -m pytest tests -q
step "ruff F,E9,B" "$RUFF" check --select F,E9,B --ignore E501 eva/bridge.py tests
step "ruff C901" "$RUFF" check --select C901 eva/bridge.py tests
step "no utcnow" bash -c '! grep -rn "utcnow()" eva/bridge.py tests --include=*.py | grep -v "grep -rn"'
step "no secrets in git" bash -c '! git grep -nE "(sk-ant-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|[0-9]{8,10}:AA[A-Za-z0-9_-]{30,})" -- eva tests docs tools AGENTS.md README.md docker-compose.yml'
if [ "$fail" -eq 0 ]; then echo "ALL GATES GREEN"; else echo "GATES RED"; fi
exit "$fail"
