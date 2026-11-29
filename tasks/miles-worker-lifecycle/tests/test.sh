#!/bin/sh
set -u
workspace="${BENCH_WORKSPACE:-/workspace}"
logs="${BENCH_LOG_DIR:-/logs/verifier}"
mkdir -p "$logs"
printf '0\n' > "$logs/reward.txt"
export PYTHONPATH="$workspace${PYTHONPATH:+:$PYTHONPATH}"
export RAY_USAGE_STATS_ENABLED=0
cd "$workspace" || exit 2
python -m pytest -q -o cache_dir=/tmp/miles-pytest-cache --timeout=65 --junitxml="$logs/junit.xml" /tests/test_lifecycle.py
status=$?
if [ "$status" -eq 0 ]; then printf '1\n' > "$logs/reward.txt"; fi
exit "$status"
